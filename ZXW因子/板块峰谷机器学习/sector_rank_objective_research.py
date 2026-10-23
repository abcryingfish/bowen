"""方向五：组合层排名标签与排序目标；固定底层预测，独立研究。"""
from __future__ import annotations

import argparse

from concurrent.futures import ProcessPoolExecutor, as_completed

from datetime import datetime

import hashlib

import importlib.metadata

import json

import os

from pathlib import Path

import shutil

import subprocess

import time

import joblib

import lightgbm as lgb

import numpy as np

import pandas as pd

import optuna

from sklearn.linear_model import LogisticRegression, Ridge

from sklearn.pipeline import Pipeline

from sklearn.preprocessing import PolynomialFeatures

from threadpoolctl import threadpool_limits

ROOT = Path(__file__).resolve().parents[2]

DATA = Path("D:/database/sector_peak_valley_ml")

KEYS = ["htsc_code", "time"]

FAMILY = "sector_family"

TARGETS = {
    "delta_peak_ultra_short": 43, "delta_valley_ultra_short": 43,
    "delta_peak_5d": 45, "delta_valley_5d": 45,
    "delta_peak_20d": 60, "delta_valley_20d": 60,
}

CORE = ("sideways_volatility", "relative_strength", "constituent_breadth", "leader_diffusion")

GROUPS = ("technical", *CORE, "market_state_conditioned")

POLICY = {t: GROUPS if t in ("delta_valley_ultra_short", "delta_peak_20d", "delta_valley_20d")
          else GROUPS[:-1] for t in TARGETS}

HORIZONS = ("ultra_short", "5d", "20d")

STATES = ("波谷看涨", "波峰看跌", "双向高波", "横盘看涨", "横盘看跌")

TEST_START = pd.Timestamp("2023-01-01")

TRAIN_START = pd.Timestamp("2016-01-01")

EXPERIMENT = "sector_rank_objective_stage5_v1"

TRACKING = "sqlite:///D:/database/sector_peak_valley_ml/models/mlflow.db"

SOURCE_RUN = DATA / "retraining/20260917_155739"

TUNED_GROUPS = ("constituent_breadth", "leader_diffusion", "market_state_conditioned")

OPTUNA_RUN = DATA / "optuna_research/20260917_163302"

ROLLING_RUN = DATA / "candidate20_research/20260917_173858"

def sha(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()

def write_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, default=str, allow_nan=False), encoding="utf-8")

def normalise(frame):
    frame = frame.copy()
    if frame[KEYS].isna().any().any():
        raise ValueError("输入主键为空")
    frame["htsc_code"] = frame.htsc_code.astype(str).str.strip().str.upper()
    frame["time"] = pd.to_datetime(frame.time, errors="raise").dt.floor("D")
    if frame.time.isna().any() or frame.htsc_code.eq("").any() or frame.duplicated(KEYS).any():
        raise ValueError("输入主键重复、空日期或空代码")
    if FAMILY in frame:
        frame[FAMILY] = frame[FAMILY].astype(str).str.strip()
        if not frame[FAMILY].eq(frame.htsc_code.str[:3]).all():
            raise ValueError("板块类别与代码不一致")
    return frame.sort_values(["time", "htsc_code"]).reset_index(drop=True)

def align(base, other):
    """完整集合校验再按主键重排，不能依赖行顺序或静默丢行。"""
    if base[KEYS].isna().any().any() or other[KEYS].isna().any().any():
        raise ValueError("主键为空")
    left = pd.MultiIndex.from_frame(base[KEYS])
    right = pd.MultiIndex.from_frame(other[KEYS])
    if not left.is_unique or not right.is_unique or left.has_duplicates or len(left) != len(right):
        raise ValueError("主键集合不一致或重复")
    positions = right.get_indexer(left)
    if (positions < 0).any():
        raise ValueError("主键集合不一致")
    aligned = other.iloc[positions].reset_index(drop=True)
    if FAMILY in base and FAMILY in aligned:
        if not np.array_equal(base[FAMILY].astype(str).to_numpy(), aligned[FAMILY].astype(str).to_numpy()):
            raise ValueError("相同代码日期的板块类别不一致")
    return aligned

def purge_end(dates, boundary, bars):
    prior = dates[dates < pd.Timestamp(boundary)]
    if len(prior) <= bars:
        raise ValueError("purge 历史不足")
    return pd.Timestamp(prior[-bars - 1])

def regression_metrics(frame, actual, prediction, mask=None):
    values = frame.loc[mask if mask is not None else slice(None), ["time", actual, prediction]].copy()
    values = values.replace([np.inf, -np.inf], np.nan).dropna()
    if values.empty:
        return {"rows": 0}
    error = values[prediction] - values[actual]
    ranks = values.groupby("time")[[actual, prediction]].rank(method="average")
    # 向量化 Pearson(rank)，与逐日 Spearman 等价，常数截面不计 IC。
    ranks -= ranks.groupby(values.time).transform("mean")
    sums = pd.DataFrame({"xy": ranks[actual] * ranks[prediction],
                         "xx": ranks[actual] ** 2, "yy": ranks[prediction] ** 2,
                         "time": values.time}).groupby("time").sum()
    ic = sums.xy / np.sqrt(sums.xx * sums.yy)
    ic = ic[values.groupby("time").size().ge(20)].replace([np.inf, -np.inf], np.nan).dropna()
    result = {"rows": len(values), "mae": float(error.abs().mean()),
              "rmse": float(np.sqrt(np.mean(error ** 2))), "ic_days": len(ic)}
    if len(ic):
        result["rank_ic"] = float(ic.mean())
    return result

def daily_ics(frame, t):
    pred = f"pred_{t}"
    values = frame[["time", t, pred]].replace([np.inf, -np.inf], np.nan).dropna()
    ranks = values.groupby("time")[[t, pred]].rank(method="average")
    ranks -= ranks.groupby(values.time).transform("mean")
    sums = pd.DataFrame({"xy": ranks[t] * ranks[pred], "xx": ranks[t] ** 2,
                         "yy": ranks[pred] ** 2, "time": values.time}).groupby("time").sum()
    ic = sums.xy / np.sqrt(sums.xx * sums.yy)
    return ic[values.groupby("time").size().ge(20)].replace([np.inf, -np.inf], np.nan).dropna()

def block_bootstrap(values, block=60, repeats=2000):
    """按连续交易日块抽样 IC 差，保留相邻重叠标签的相关性。"""
    values = np.asarray(values, dtype=float)
    if len(values) < block * 2 or not np.isfinite(values).all():
        raise ValueError("区块 bootstrap 样本不足或有空值")
    rng = np.random.default_rng(20260917)
    starts = rng.integers(0, len(values), size=(repeats, int(np.ceil(len(values) / block))))
    positions = (starts[:, :, None] + np.arange(block)[None, None, :]) % len(values)
    estimates = values[positions.reshape(repeats, -1)[:, :len(values)]].mean(axis=1)
    return {"mean_delta_ic": float(values.mean()), "ci95_lower": float(np.quantile(estimates, .025)),
            "ci95_upper": float(np.quantile(estimates, .975)), "days": len(values), "block_days": block,
            "bootstrap_repeats": repeats}

def load_union(root, group):
    return normalise(pd.concat([pd.read_parquet(root / "predictions" / f"{group}_{s}.parquet") for s in ("oof", "test")], ignore_index=True))

class Panels:
    def __init__(self):
        self.frame = load_union(SOURCE_RUN, "core_blend")
        self.times = self.frame.time
        self.years = self.times.dt.year.to_numpy()
        self.dates = pd.DatetimeIndex(self.times.unique()).sort_values()
        self.cache = {}
        self.technical_cache = {}

    def predictions(self, group, tuned=False):
        key = (group, tuned)
        if key not in self.cache:
            values = align(self.frame, load_union(OPTUNA_RUN if tuned else SOURCE_RUN, group))
            self.cache[key] = values[[f"pred_{t}" for t in TARGETS]].to_numpy()
        return self.cache[key]

    def rank(self, values):
        return pd.Series(values).groupby(self.times, sort=False).rank(method="average", pct=True).to_numpy()

    def technical(self, target):
        if target not in self.technical_cache:
            ti = list(TARGETS).index(target)
            indicators = sorted(p.stem for p in (SOURCE_RUN / "inputs/technical_subgroups_v1").glob("*.parquet"))
            matrix = np.column_stack([self.rank(self.predictions(g)[:, ti]) for g in indicators])
            self.technical_cache[target] = (matrix, [f"score_{g}_{target}" for g in indicators])
        return self.technical_cache[target]

    def groups(self, target, tuned_groups=(), technical_tuned=False, replacements=None):
        ti = list(TARGETS).index(target)
        values = []
        for g in POLICY[target]:
            source = replacements[g] if replacements and g in replacements else self.predictions(g, g in tuned_groups or g == "technical" and technical_tuned)[:, ti]
            values.append(self.rank(source))
        return np.column_stack(values), [f"score_{g}_{target}" for g in POLICY[target]]

def score_variant(panels, prediction, name, outdir, years=None, selection_boundary=None):
    """全六目标指标，固定成熟尾部；不用于回头选择 20 个候选。"""
    rows, daily = [], []
    for ti, (target, bars) in enumerate(TARGETS.items()):
        cutoff = purge_end(panels.dates, panels.dates[-1] + pd.Timedelta(days=1), bars)
        eval_frame = panels.frame[[*KEYS, FAMILY, target]].copy()
        eval_frame[f"pred_{target}"] = prediction[:, ti]
        eligible = panels.times.le(cutoff).to_numpy() & np.isfinite(prediction[:, ti])
        if years is not None:
            eligible &= np.isin(panels.years, years)
        for sample, start, stop in (("oof", 2021, 2022), ("test", 2023, 2026)):
            mask = eligible & (panels.years >= start) & (panels.years <= stop)
            if sample == "oof":
                mask &= panels.times.le(purge_end(panels.dates, TEST_START, bars)).to_numpy()
            for period in ("all", *sorted(set(panels.years[mask]))):
                current = mask if period == "all" else mask & (panels.years == period)
                if not current.any():
                    continue
                metrics = regression_metrics(eval_frame, target, f"pred_{target}", current)
                rows.append({"variant": name, "sample": sample, "period": str(period), "target": target, **metrics})
            ic = daily_ics(eval_frame.loc[mask], target)
            daily.extend({"variant": name, "sample": sample, "time": str(date.date()), "target": target, "ic": float(value)} for date, value in ic.items())
    if outdir:
        outdir = Path(outdir)
        outdir.mkdir(parents=True, exist_ok=True)
        pd.DataFrame(rows).to_csv(outdir / "metrics.csv", index=False, encoding="utf-8-sig")
        pd.DataFrame(daily).to_parquet(outdir / "daily_ic.parquet", index=False, compression="zstd")
        result = panels.frame[[*KEYS, FAMILY]].copy()
        for ti, target in enumerate(TARGETS):
            result[f"pred_{target}"] = prediction[:, ti]
        result.to_parquet(outdir / "predictions.parquet", index=False, compression="zstd")
    return rows

def quintile_metrics(panels, prediction, name):
    rows = []
    for ti, (target, bars) in enumerate(TARGETS.items()):
        end = purge_end(panels.dates, panels.dates[-1]+pd.Timedelta(days=1), bars)
        mask = panels.times.le(end).to_numpy() & np.isin(panels.years, (2024, 2025, 2026))
        frame = panels.frame.loc[mask, ['time', target]].copy()
        frame['prediction'] = prediction[mask, ti]
        frame = frame.replace([np.inf, -np.inf], np.nan).dropna()
        rank = frame.groupby('time').prediction.rank(method='average', pct=True)
        frame['bucket'] = np.ceil(rank*5).clip(1, 5).astype(int)
        daily = frame.groupby(['time', 'bucket'])[target].mean().unstack().dropna()
        for year in ('all', 2024, 2025, 2026):
            part = daily if year == 'all' else daily[daily.index.year == year]
            means = part.mean()
            rows.append({'variant': name, 'target': target, 'period': str(year),
                         **{f'q{q}_label': float(means[q]) for q in range(1, 6)},
                         'q5_minus_q1_label': float(means[5]-means[1]),
                         'ascending_adjacent_pairs': int((np.diff(means)>0).sum())})
    return rows


VARIANTS = {
    'baseline': ('raw', 'ridge', 'raw'),
    'technical_rank': ('rank', 'ridge', 'raw'),
    'core_rank': ('raw', 'ridge', 'rank'),
    'both_rank': ('rank', 'ridge', 'rank'),
    'core_zscore': ('raw', 'ridge', 'zscore'),
    'lgbm_raw': ('raw', 'lgbm', 'raw'),
    'lgbm_rank': ('raw', 'lgbm', 'rank'),
    'lambdarank': ('raw', 'ranker', 'relevance'),
}
BLENDS = {'both_rank_shrunk50': 'both_rank', 'lambdarank_shrunk50': 'lambdarank'}
NAMES = [*VARIANTS, *BLENDS]
COMPARISONS = [(n, 'baseline') for n in NAMES if n != 'baseline'] + [
    ('lgbm_rank', 'lgbm_raw'), ('lambdarank', 'lgbm_raw')]


def training_labels(times, actual, kind):
    """仅接收本折合法训练行；变换只发生在相同交易日内。"""
    y = np.asarray(actual, dtype=float)
    dates = pd.Series(pd.to_datetime(np.asarray(times)))
    if len(dates) != len(y) or dates.isna().any() or not np.isfinite(y).all():
        raise ValueError('标签变换输入有空值或长度不符')
    s = pd.Series(y)
    counts = s.groupby(dates).transform('size')
    if len(s) == 0:
        raise ValueError('训练截面为空')
    if kind == 'raw':
        return y.copy()
    if kind == 'relevance':
        ranks = s.groupby(dates).rank(method='average')
        return np.floor((ranks-.5)/counts*20).clip(0, 19).to_numpy(dtype=np.int32)
    if kind == 'rank':
        s = s.groupby(dates).rank(method='average')
    elif kind != 'zscore':
        raise ValueError('未知标签变换')
    centered = s-s.groupby(dates).transform('mean')
    scale = s.groupby(dates).transform(lambda v: v.std(ddof=0))
    return (centered/scale.replace(0, np.nan)).fillna(0).to_numpy()


def query_sizes(times):
    dates = pd.DatetimeIndex(times)
    if not len(dates) or dates.hasnans or not dates.is_monotonic_increasing:
        raise ValueError('排序query必须按交易日连续排列')
    sizes = pd.Series(dates).groupby(dates, sort=False).size().to_numpy(dtype=int)
    if sizes.sum() != len(dates) or sizes.min() < 1 or sizes.max() > 512:
        raise ValueError('query样本数不合法或超过固定排序截断范围')
    return sizes


def make_tree(algorithm, seed, threads):
    params = dict(n_estimators=180, learning_rate=.04, num_leaves=15, max_depth=4,
                  min_child_samples=200, subsample=.85, subsample_freq=1,
                  colsample_bytree=.85, reg_alpha=.1, reg_lambda=10., max_bin=127,
                  random_state=seed, n_jobs=threads, verbosity=-1,
                  deterministic=True, force_col_wise=True)
    if algorithm == 'ranker':
        return lgb.LGBMRanker(objective='lambdarank', label_gain=list(range(20)),
                              lambdarank_truncation_level=512, lambdarank_norm=True, **params)
    if algorithm != 'lgbm':
        raise ValueError('未知树模型类型')
    return lgb.LGBMRegressor(objective='regression', **params)


def train_mask(p, x, target, stage, year):
    end = purge_end(p.dates, f'{year}-01-01', TARGETS[target])
    mask = p.times.le(end).to_numpy() & np.isfinite(p.frame[target].to_numpy()) & np.isfinite(x).all(axis=1)
    if stage == 'core':
        mask &= p.years >= 2021
    return mask, end


def fit_chain(p, x, features, target, stage, mode, algorithm, run, name, threads):
    output = np.full(len(p.frame), np.nan)
    records = []
    years = range(2021, 2027) if stage == 'technical' else range(2024, 2027)
    seed = 20260918 + list(TARGETS).index(target)
    for year in years:
        train, end = train_mask(p, x, target, stage, year)
        valid = (p.years == year) & np.isfinite(x).all(axis=1)
        if train.sum() < 1000 or not valid.any():
            raise ValueError('合法样本不足')
        times = p.times[train]
        actual = p.frame.loc[train, target].to_numpy()
        labels = training_labels(times, actual, mode)
        sizes = query_sizes(times)
        if algorithm == 'ridge':
            model = Ridge(alpha=1000.).fit(x[train], labels)
        else:
            model = make_tree(algorithm, seed, threads)
            kwargs = {'group': sizes} if algorithm == 'ranker' else {}
            model.fit(pd.DataFrame(x[train], columns=features), labels, **kwargs)
        output[valid] = model.predict(x[valid] if algorithm == 'ridge' else pd.DataFrame(x[valid], columns=features))
        directory = run/'models'/stage/name
        directory.mkdir(parents=True, exist_ok=True)
        path = directory/f'{target}_{year}.joblib'
        joblib.dump({'model': model, 'features': features, 'label_mode': mode}, path)
        if algorithm != 'ridge':
            model.booster_.save_model(str(path.with_suffix('.txt')))
        sample = np.flatnonzero(valid)
        sample = sample[np.linspace(0, len(sample)-1, min(32, len(sample)), dtype=int)]
        example = pd.DataFrame(x[sample], columns=features)
        example.to_parquet(path.with_suffix('.example.parquet'), index=False)
        restored = joblib.load(path)['model']
        error = float(np.max(abs(restored.predict(example.to_numpy() if algorithm == 'ridge' else example)-output[sample])))
        if error > 1e-10:
            raise ValueError('模型重载不一致')
        if algorithm == 'ridge':
            effects = pd.DataFrame({'feature': features, 'coef': model.coef_})
        else:
            effects = pd.DataFrame({'feature': features, 'gain': model.booster_.feature_importance('gain'),
                                    'split': model.booster_.feature_importance('split')})
        effects.to_csv(path.with_suffix('.effects.csv'), index=False, encoding='utf-8-sig')
        record = dict(stage=stage, name=name, target=target, year=year, algorithm=algorithm, label_mode=mode,
                      train_start=str(times.min().date()), train_end=str(end.date()), train_rows=int(train.sum()),
                      train_days=len(sizes), query_min=int(sizes.min()), query_max=int(sizes.max()),
                      query_sizes_sha256=hashlib.sha256(sizes.astype('<i8').tobytes()).hexdigest(),
                      label_sha256=hashlib.sha256(labels.astype('<f8').tobytes()).hexdigest(),
                      label_min=float(labels.min()), label_max=float(labels.max()), label_mean=float(labels.mean()),
                      label_std=float(labels.std()), constant_label_days=int(pd.DataFrame({'date': times.to_numpy(), 'y': labels}).groupby('date').y.nunique().eq(1).sum()),
                      features=features, params=model.get_params(), seed=seed if algorithm != 'ridge' else None,
                      purge_bars=TARGETS[target], model_file=str(path), model_sha256=sha(path),
                      reload_max_abs_error=error, sample_keys=p.frame.loc[sample, KEYS].to_dict('records'))
        write_json(path.with_suffix('.json'), record)
        records.append(record)
    return output, records


def rank_blend(times, a, b):
    if not np.isfinite(a).all() or not np.isfinite(b).all() or len(a) != len(b) or len(a) != len(times):
        raise ValueError('混合预测不完整')
    return .5*(pd.Series(np.asarray(a)).groupby(np.asarray(times)).rank(pct=True).to_numpy()+
               pd.Series(np.asarray(b)).groupby(np.asarray(times)).rank(pct=True).to_numpy())


def run_target(task):
    path, target, threads = task
    run = Path(path)
    p = Panels()
    technical, records, layer_metrics = {}, [], []
    with threadpool_limits(limits=threads):
        x, features = p.technical(target)
        for mode in ('raw', 'rank'):
            technical[mode], recs = fit_chain(p, x, features, target, 'technical', mode, 'ridge', run, mode, threads)
            records.extend(recs)
            f = p.frame[['time', target]].copy()
            f['prediction'] = technical[mode]
            cutoff = purge_end(p.dates, p.dates[-1]+pd.Timedelta(days=1), TARGETS[target])
            for period in ('all', 2024, 2025, 2026):
                mask = p.times.le(cutoff).to_numpy() & ((p.years >= 2024) if period == 'all' else p.years == period)
                metrics = regression_metrics(f, target, 'prediction', mask)
                if mode == 'rank':
                    metrics.pop('mae', None); metrics.pop('rmse', None)
                layer_metrics.append(dict(target=target, mode=mode, period=str(period), **metrics))
        tech_frame = p.frame[KEYS].copy()
        for mode, values in technical.items():
            tech_frame[mode] = values
        folder = run/'technical_predictions'; folder.mkdir(exist_ok=True)
        tech_frame.to_parquet(folder/f'{target}.parquet', index=False, compression='zstd')
        output = p.frame[KEYS].copy()
        for name, (technical_mode, algorithm, label_mode) in VARIANTS.items():
            x, features = p.groups(target, replacements={'technical': technical[technical_mode]})
            output[name], recs = fit_chain(p, x, features, target, 'core', label_mode, algorithm, run, name, threads)
            records.extend(recs)
            print(f'[排序目标] {target}/{name} 完成', flush=True)
        mask = p.years >= 2024
        for name, candidate in BLENDS.items():
            output[name] = np.nan
            output.loc[mask, name] = rank_blend(p.times[mask], output.loc[mask, 'baseline'], output.loc[mask, candidate])
        folder = run/'target_predictions'; folder.mkdir(exist_ok=True)
        output.to_parquet(folder/f'{target}.parquet', index=False, compression='zstd')
        write_json(run/'training_records'/f'{target}.json', records)
        write_json(run/'technical_metrics'/f'{target}.json', layer_metrics)
    return target


def comparison_statistics(daily_tables):
    differences = pd.DataFrame({f'{a}__vs__{b}': (daily_tables[a]-daily_tables[b]).dropna().mean(axis=1)
                                for a, b in COMPARISONS}).dropna()
    values = differences.to_numpy()
    n = len(values)
    if n < 120:
        raise ValueError('配对日期不足')
    rng = np.random.default_rng(20260917)
    starts = rng.integers(0, n, size=(2000, int(np.ceil(n/60))))
    idx = ((starts[:, :, None]+np.arange(60)[None, None, :]) % n).reshape(2000, -1)[:, :n]
    boot = values[idx].mean(axis=1)
    means = values.mean(axis=0); se = boot.std(axis=0, ddof=1)
    if not (se > 0).all():
        raise ValueError('配对差异方差为零，需标明等价方案')
    critical = float(np.quantile(np.max(abs((boot-means)/se), axis=1), .95))
    rows = []
    for i, (a, b) in enumerate(COMPARISONS):
        rows.append(dict(candidate=a, reference=b, mean_delta_ic=float(means[i]), days=n, block_days=60,
                         ci95_lower=float(np.quantile(boot[:, i], .025)), ci95_upper=float(np.quantile(boot[:, i], .975)),
                         simultaneous95_lower=float(means[i]-critical*se[i]),
                         simultaneous95_upper=float(means[i]+critical*se[i])))
    return {'comparisons': rows, 'repeats': 2000, 'critical_value': critical,
            'family_size': len(COMPARISONS), 'limitation': 'eleven prespecified comparisons only, not prior research'}


def main(args):
    import mlflow
    from mlflow.tracking import MlflowClient
    run = DATA/'rank_objective_research'/datetime.now().strftime('%Y%m%d_%H%M%S')
    run.mkdir(parents=True)
    plan = dict(direction=5, variants=VARIANTS, blends=BLENDS, comparisons=COMPARISONS,
                bottom_models='original frozen 138 LGBM and genuine forward scores',
                label_transformation='after legal training mask, within date only; average ties; population std',
                ranker_query='date; 20 relevance levels from midpoint rank; linear gain; truncation512',
                tree_params=make_tree('lgbm', 20260918, args.threads).get_params(),
                ranker_params=make_tree('ranker', 20260918, args.threads).get_params(),
                ridge_alpha=1000, technical_years=list(range(2021, 2027)), core_years=[2024, 2025, 2026],
                core_train_start=2021, ridge_fits=162, tree_fits=54, model_count=216,
                no_tuning=True, probability_retrained=False, production_replaced=False,
                historical_research_not_blind_test=True, point_in_time_membership=False)
    write_json(run/'locked_plan.json', plan)
    reference = ROLLING_RUN/'supplement/results/only_technical_refresh/predictions.parquet'
    files = list((SOURCE_RUN/'predictions').glob('*.parquet')) + list((SOURCE_RUN/'inputs').rglob('*.parquet')) + [reference]
    hashes = {str(p): sha(p) for p in files}
    production = {p: sha(p) for p in json.loads((SOURCE_RUN/'production_before.json').read_text(encoding='utf-8'))}
    write_json(run/'source_hashes.json', hashes); write_json(run/'production_before.json', production)
    (run/'source').mkdir()
    for name in (Path(__file__).name, 'test_sector_rank_objective_research.py'):
        shutil.copy2(Path(__file__).with_name(name), run/'source'/name)
    write_json(run/'environment.json', {'python': os.sys.version, 'packages': {n: importlib.metadata.version(n)
        for n in ('mlflow', 'lightgbm', 'numpy', 'pandas', 'scipy', 'scikit-learn')},
        'git_head': subprocess.check_output(['git', 'rev-parse', 'HEAD'], text=True).strip(),
        'git_dirty': bool(subprocess.check_output(['git', 'status', '--porcelain']))})
    mlflow.set_tracking_uri(TRACKING); client = MlflowClient()
    exp = client.get_experiment_by_name(EXPERIMENT)
    eid = exp.experiment_id if exp else client.create_experiment(EXPERIMENT,
        artifact_location=(DATA/'models/mlflow_artifacts/rank_objective_stage5_v1').as_uri())
    mlflow.set_experiment(experiment_id=eid)
    with mlflow.start_run(run_name=f'direction5_rank_objective_{run.name}') as parent:
        manifest = dict(status='running', run_dir=str(run), experiment_id=eid, parent_run_id=parent.info.run_id,
                        direction=5, production_replaced=False)
        write_json(run/'run_manifest.json', manifest); print(json.dumps(manifest, ensure_ascii=False), flush=True)
        mlflow.set_tags({'experiment_kind': 'custom_model_development', 'direction': '5_rank_objective',
                        'historical_research_not_blind_test': 'true', 'point_in_time_eligible': 'false',
                        'probability_retrained': 'false'})
        mlflow.log_params({'plan_sha256': sha(run/'locked_plan.json'), 'workers': args.workers,
                           'threads': args.threads, 'local_output': str(run)})
        mlflow.log_artifact(str(run/'locked_plan.json'))
        try:
            with ProcessPoolExecutor(max_workers=args.workers) as pool:
                for future in as_completed([pool.submit(run_target, (str(run), t, args.threads)) for t in TARGETS]):
                    future.result()
            p = Panels()
            frames = {t: align(p.frame, pd.read_parquet(run/'target_predictions'/f'{t}.parquet')) for t in TARGETS}
            all_rows, quintiles, daily_tables = [], [], {}
            original_scale = ('baseline', 'technical_rank', 'lgbm_raw')
            for name in NAMES:
                prediction = np.column_stack([frames[t][name] for t in TARGETS])
                if name == 'baseline':
                    expected = align(p.frame, pd.read_parquet(reference)); mask = p.years >= 2024
                    np.testing.assert_allclose(prediction[mask], expected.loc[mask, [f'pred_{t}' for t in TARGETS]], rtol=0, atol=1e-10)
                rows = score_variant(p, prediction, name, run/'results'/name, years=(2024, 2025, 2026))
                if name not in original_scale:
                    for row in rows:
                        row.pop('mae', None); row.pop('rmse', None)
                    pd.DataFrame(rows).to_csv(run/'results'/name/'metrics.csv', index=False, encoding='utf-8-sig')
                all_rows.extend(rows); quintiles.extend(quintile_metrics(p, prediction, name))
                daily = pd.read_parquet(run/'results'/name/'daily_ic.parquet')
                daily_tables[name] = daily.pivot(index='time', columns='target', values='ic')
                with mlflow.start_run(run_name=f'rank_objective/{name}', nested=True):
                    if name in VARIANTS:
                        mlflow.log_params(dict(zip(('technical_label', 'algorithm', 'core_label'), VARIANTS[name])))
                    else:
                        mlflow.log_param('blend', BLENDS[name]+' half daily rank with baseline')
                    mlflow.set_tag('score_scale', 'original_label' if name in original_scale else 'ranking_score')
                    for period in ('all', '2024', '2025', '2026'):
                        mlflow.log_metric(f'ic_{period}', float(np.mean([r['rank_ic'] for r in rows if r['period'] == period])))
                    mlflow.log_artifacts(str(run/'results'/name), 'results')
            table = pd.DataFrame(all_rows); table.to_csv(run/'metrics.csv', index=False, encoding='utf-8-sig')
            summary = table.groupby(['variant', 'period']).rank_ic.mean().unstack('period')
            summary['delta'] = summary['all']-summary.loc['baseline', 'all']
            summary.to_csv(run/'summary.csv', encoding='utf-8-sig')
            table[table.period.eq('all')].pivot(index='target', columns='variant', values='rank_ic').to_csv(run/'target_summary.csv', encoding='utf-8-sig')
            pd.DataFrame(quintiles).to_csv(run/'quintile_labels.csv', index=False, encoding='utf-8-sig')
            write_json(run/'paired_statistics.json', comparison_statistics(daily_tables))
            records = [r for f in (run/'training_records').glob('*.json') for r in json.loads(f.read_text(encoding='utf-8'))]
            pd.DataFrame([{k: v for k, v in r.items() if k not in ('features', 'params', 'sample_keys')} for r in records]).to_csv(run/'training_records.csv', index=False, encoding='utf-8-sig')
            layers = [r for f in (run/'technical_metrics').glob('*.json') for r in json.loads(f.read_text(encoding='utf-8'))]
            pd.DataFrame(layers).to_csv(run/'technical_metrics.csv', index=False, encoding='utf-8-sig')
            if len(records) != 216 or sum(r['algorithm'] == 'ridge' for r in records) != 162:
                raise ValueError('模型数量与方案不符')
            if any(sha(path) != value for path, value in {**hashes, **production}.items()):
                raise ValueError('输入或生产文件改变')
            children = client.search_runs([eid], filter_string=f"tags.`mlflow.parentRunId` = '{parent.info.run_id}'", max_results=100)
            if len(children) != 10 or any(c.info.status != 'FINISHED' for c in children):
                raise ValueError('子run不完整')
            write_json(run/'prediction_hashes.json', {str(f): sha(f) for folder in ('technical_predictions', 'target_predictions') for f in (run/folder).glob('*.parquet')})
            manifest.update(status='complete', model_count=216, ridge_fits=162, tree_fits=54, result_variants=10,
                            baseline_reproduced=True, production_hashes_unchanged=True, source_hashes_unchanged=True)
            write_json(run/'run_manifest.json', manifest)
            for folder in ('models', 'source', 'training_records'):
                mlflow.log_artifacts(str(run/folder), folder)
            for f in run.iterdir():
                if f.is_file(): mlflow.log_artifact(str(f))
            for name in NAMES:
                mlflow.log_metric(f'{name}_mean_ic', float(summary.loc[name, 'all']))
            print(summary.to_string(), flush=True); print('COMPLETE '+json.dumps(manifest, ensure_ascii=False), flush=True)
        except BaseException as exc:
            manifest.update(status='failed', error=str(exc)); write_json(run/'run_manifest.json', manifest)
            mlflow.log_artifact(str(run/'run_manifest.json')); raise


if __name__ == '__main__':
    parser = argparse.ArgumentParser(); parser.add_argument('--workers', type=int, default=3); parser.add_argument('--threads', type=int, default=3)
    args = parser.parse_args()
    if args.workers < 1 or args.threads < 1: parser.error('workers和threads必须为正')
    main(args)

