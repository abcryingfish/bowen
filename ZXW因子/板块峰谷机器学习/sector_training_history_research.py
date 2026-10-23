"""方向一：训练窗口与时间衰减。独立复制既有研究工具，不改生产。"""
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

EXPERIMENT = "sector_training_history_stage1_v1"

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


HISTORY_OPTIONS = {
    "full": {"window": None, "half_life": None},
    "window3": {"window": 756, "half_life": None},
    "window5": {"window": 1260, "half_life": None},
    "decay1": {"window": None, "half_life": 252},
    "decay2": {"window": None, "half_life": 504},
}
VARIANTS = {"baseline": {"technical": "full", "core": "full", "scale_alpha": True}}
for _option in list(HISTORY_OPTIONS)[1:]:
    for _layer in ("technical", "core", "both"):
        VARIANTS[f"{_layer}_{_option}"] = {
            "technical": _option if _layer in ("technical", "both") else "full",
            "core": _option if _layer in ("core", "both") else "full", "scale_alpha": True}
PRIMARY = list(VARIANTS)
for _option in ("window3", "window5"):
    VARIANTS[f"both_{_option}_fixed_alpha"] = {
        "technical": _option, "core": _option, "scale_alpha": False}


def history_design(dates, times, eligible, end, option, scale_alpha=True):
    """按成熟截止日截取历史，权重归一；窗口正则按平均损失口径保持。"""
    if option not in HISTORY_OPTIONS:
        raise ValueError("未知历史策略")
    end = pd.Timestamp(end)
    pos = dates.get_indexer([end])[0]
    if pos < 0:
        raise ValueError("训练截止不在交易日历")
    eligible = np.asarray(eligible, bool) & times.le(end).to_numpy()
    full_rows = int(eligible.sum())
    if full_rows == 0:
        raise ValueError("没有合格训练样本")
    config = HISTORY_OPTIONS[option]
    mask = eligible.copy()
    if config['window']:
        begin = dates[max(0, pos - config['window'] + 1)]
        mask &= times.ge(begin).to_numpy()
    rows = int(mask.sum())
    if rows == 0:
        raise ValueError("窗口内没有合格训练样本")
    age = pos - dates.get_indexer(pd.DatetimeIndex(times[mask]))
    if (age < 0).any() or not pd.DatetimeIndex(times[mask]).isin(dates).all():
        raise ValueError("训练日期非法")
    weights = np.ones(rows) if config['half_life'] is None else np.exp2(-age / config['half_life'])
    weights /= weights.mean()
    alpha = 1000. * rows / full_rows if scale_alpha else 1000.
    return mask, weights, alpha, {
        "option": option, "window_trading_days": config['window'], "half_life_trading_days": config['half_life'],
        "scale_alpha": scale_alpha, "alpha": alpha, "full_history_rows": full_rows, "train_rows": rows,
        "train_start": str(times[mask].min().date()), "train_end": str(times[mask].max().date()),
        "maturity_cutoff": str(end.date()), "train_days": int(times[mask].nunique()),
        "weight_mean": float(weights.mean()), "weight_min": float(weights.min()), "weight_max": float(weights.max()),
        "kish_effective_rows": float(weights.sum() ** 2 / (weights @ weights)),
        "available_calendar_span": int(pos - dates.get_indexer([times[mask].min()])[0] + 1),
    }


def train_chain(panels, x, features, target, option, scale_alpha, years, directory, stage):
    y = panels.frame[target].to_numpy()
    prediction = np.full(len(y), np.nan)
    records = []
    for year in years:
        end = purge_end(panels.dates, f'{year}-01-01', TARGETS[target])
        eligible = np.isfinite(y) & np.isfinite(x).all(axis=1)
        if stage == 'core':
            eligible &= panels.years >= 2021
        mask, weights, alpha, record = history_design(panels.dates, panels.times, eligible, end, option, scale_alpha)
        if mask.sum() < 1000:
            raise ValueError('训练样本不足')
        valid = (panels.years == year) & np.isfinite(x).all(axis=1)
        # 无衰减时省略 sample_weight，以完整复现原年度 Ridge 基线。
        model = Ridge(alpha=alpha).fit(x[mask], y[mask], sample_weight=weights if HISTORY_OPTIONS[option]['half_life'] else None)
        prediction[valid] = model.predict(x[valid])
        path = directory / f'{target}_{year}.joblib'
        path.parent.mkdir(parents=True, exist_ok=True)
        joblib.dump({'model': model, 'features': features}, path)
        positions = np.flatnonzero(valid)
        positions = positions[np.linspace(0, len(positions)-1, min(32, len(positions)), dtype=int)]
        example = pd.DataFrame(x[positions], columns=features)
        example.to_parquet(path.with_suffix('.example.parquet'), index=False)
        restored = joblib.load(path)['model']
        err = float(np.max(np.abs(restored.predict(example.to_numpy()) - prediction[positions])))
        if err > 1e-10:
            raise ValueError('模型重载不一致')
        record.update(target=target, year=year, stage=stage, features=features, purge_bars=TARGETS[target],
                      model_sha256=sha(path), model_file=str(path), reload_max_abs_error=err,
                      feature_dtype=str(x.dtype), params=model.get_params(),
                      sample_keys=panels.frame.iloc[positions][KEYS].to_dict('records'))
        write_json(path.with_suffix('.json'), record)
        records.append(record)
    return prediction, records


def select_history(scores):
    """固定前一年双半段门槛；外层 IC 不进入此函数。"""
    baseline = scores['baseline']
    eligible = [(n, s) for n, s in scores.items() if n in PRIMARY and
                s['objective'] > baseline['objective'] + .001 and
                min(np.asarray(s['half_ics']) - np.asarray(baseline['half_ics'])) >= -.003]
    return max(eligible, key=lambda item: (item[1]['objective'], item[0]))[0] if eligible else 'baseline'


def run_target(task):
    run, target, threads = task
    run = Path(run)
    panels = Panels()
    records, tech_cache, predictions = [], {}, {}
    with threadpool_limits(limits=threads):
        tx, tf = panels.technical(target)
        for name, config in VARIANTS.items():
            tech_key = (config['technical'], config['scale_alpha'])
            # full/decay 两种 alpha 规则完全等价，只为截断窗口另存对照。
            if config['technical'] == 'full':
                tech_key = ('full', True)
            if tech_key not in tech_cache:
                tech_id = f'{tech_key[0]}_{"normalized" if tech_key[1] else "fixed"}'
                values, recs = train_chain(panels, tx, tf, target, *tech_key, range(2021, 2027),
                                           run/'models/technical'/tech_id, 'technical')
                tech_cache[tech_key] = values
                records.extend(recs)
            x, features = panels.groups(target, replacements={'technical': tech_cache[tech_key]})
            pred, recs = train_chain(panels, x, features, target, config['core'], config['scale_alpha'],
                                     range(2023, 2027), run/'models/core'/name, 'core')
            records.extend(recs)
            predictions[name] = pred
            print(f'[方向一] {target}/{name} 已完成年度训练', flush=True)
        selected = np.full(len(panels.frame), np.nan)
        selections = []
        for year in (2024, 2025, 2026):
            end = purge_end(panels.dates, f'{year}-01-01', TARGETS[target])
            mask = (panels.years == year-1) & panels.times.le(end).to_numpy()
            scores = {}
            for name in PRIMARY:
                frame = panels.frame.loc[mask, ['time', target]].copy()
                frame[f'pred_{target}'] = predictions[name][mask]
                ic = daily_ics(frame, target)
                halves = [float(s.mean()) for s in np.array_split(ic.to_numpy(), 2)]
                if len(ic) < 100 or not np.isfinite(halves).all():
                    raise ValueError('选择验证期不足')
                scores[name] = {'ic': float(ic.mean()), 'half_ics': halves, 'days': len(ic),
                                'objective': float(ic.mean() - .15*np.std(halves))}
            choice = select_history(scores)
            selected[panels.years == year] = predictions[choice][panels.years == year]
            selections.append({'target': target, 'outer_year': year, 'validation_end': str(end.date()),
                               'validation_year': year-1, 'selected': choice, 'scores': scores})
        predictions['past_year_selector'] = selected
        result = panels.frame[KEYS].copy()
        for name, values in predictions.items():
            result[name] = values
        (run/'target_predictions').mkdir(exist_ok=True)
        result.to_parquet(run/'target_predictions'/f'{target}.parquet', index=False, compression='zstd')
        write_json(run/'selection'/f'{target}.json', selections)
        write_json(run/'records'/f'{target}.json', records)
    return target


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


def main(args):
    import mlflow
    from mlflow.tracking import MlflowClient
    run = DATA/'training_history_research'/datetime.now().strftime('%Y%m%d_%H%M%S')
    run.mkdir(parents=True)
    plan = {'direction': 1, 'next_directions_started': False, 'variants': VARIANTS, 'primary': PRIMARY,
            'outer_years': [2024, 2025, 2026], 'selection_years': [2023, 2024, 2025],
            'selection_rule': 'prior mature year only; IC-.15*std(half IC); gain>.001; each half decline<=.003',
            'window_anchor': 'mature training cutoff; trading day counts', 'alpha_rule': '1000*n_window/n_full',
            'decay_weights': 'exp2(-trading_age/half_life), normalize row mean 1',
            'upstream_lgbm': 'frozen original causal OOF/test', 'production_replaced': False,
            'point_in_time_membership': False, 'historical_research_not_blind_test': True}
    write_json(run/'locked_plan.json', plan)
    files = list((SOURCE_RUN/'predictions').glob('*.parquet')) + list((SOURCE_RUN/'inputs/technical_subgroups_v1').glob('*.parquet'))
    files += [ROLLING_RUN/'supplement/results/only_technical_refresh/predictions.parquet']
    hashes = {str(p): sha(p) for p in files}
    old_prod = json.loads((SOURCE_RUN/'production_before.json').read_text(encoding='utf-8'))
    production = {p: sha(p) for p in old_prod}
    write_json(run/'source_hashes.json', hashes)
    write_json(run/'production_before.json', production)
    (run/'source').mkdir()
    for name in (Path(__file__).name, 'test_sector_training_history_research.py'):
        shutil.copy2(Path(__file__).with_name(name), run/'source'/name)
    write_json(run/'environment.json', {'python': os.sys.version,
        'packages': {n: importlib.metadata.version(n) for n in ('mlflow','scikit-learn','numpy','pandas','scipy')},
        'git_head': subprocess.check_output(['git','rev-parse','HEAD'], text=True).strip(),
        'git_dirty': bool(subprocess.check_output(['git','status','--porcelain']))})
    mlflow.set_tracking_uri(TRACKING)
    client = MlflowClient()
    exp = client.get_experiment_by_name(EXPERIMENT)
    eid = exp.experiment_id if exp else client.create_experiment(EXPERIMENT,
        artifact_location=(DATA/'models/mlflow_artifacts/training_history_stage1_v1').as_uri())
    mlflow.set_experiment(experiment_id=eid)
    with mlflow.start_run(run_name=f'direction1_history_{run.name}') as parent:
        manifest = {'status':'running', 'run_dir':str(run), 'experiment_id':eid,
                    'parent_run_id':parent.info.run_id, 'direction':1, 'production_replaced':False}
        write_json(run/'run_manifest.json', manifest)
        print(json.dumps(manifest, ensure_ascii=False), flush=True)
        mlflow.set_tags({'experiment_kind':'custom_model_development', 'direction':'1_training_history',
                        'historical_research_not_blind_test':'true', 'point_in_time_eligible':'false'})
        mlflow.log_params({'plan_sha256':sha(run/'locked_plan.json'), 'workers':args.workers,
                           'threads':args.threads, 'local_output':str(run), 'primary_fixed_variants':13})
        mlflow.log_artifact(str(run/'locked_plan.json'))
        try:
            with ProcessPoolExecutor(max_workers=args.workers) as pool:
                for future in as_completed([pool.submit(run_target, (str(run), t, args.threads)) for t in TARGETS]):
                    future.result()
            panels = Panels()
            frames = {t:align(panels.frame, pd.read_parquet(run/'target_predictions'/f'{t}.parquet')) for t in TARGETS}
            metrics, quintiles, daily_tables = [], [], {}
            for name in [*VARIANTS, 'past_year_selector']:
                predictions = np.column_stack([frames[t][name] for t in TARGETS])
                if name == 'baseline':
                    expected = align(panels.frame, pd.read_parquet(files[-1]))
                    mask = np.isin(panels.years, (2024, 2025, 2026))
                    np.testing.assert_allclose(predictions[mask], expected.loc[mask, [f'pred_{t}' for t in TARGETS]], rtol=0, atol=1e-10)
                rows = score_variant(panels, predictions, name, run/'results'/name, years=(2024,2025,2026))
                metrics.extend(rows)
                quintiles.extend(quintile_metrics(panels, predictions, name))
                daily = pd.read_parquet(run/'results'/name/'daily_ic.parquet')
                daily_tables[name] = daily.pivot(index='time', columns='target', values='ic')
                with mlflow.start_run(run_name=f'history/{name}', nested=True):
                    mlflow.set_tags({'role':'past_only_selector' if name=='past_year_selector' else
                                    'fixed_primary_comparison' if name in PRIMARY else 'alpha_diagnostic'})
                    mlflow.log_params(VARIANTS.get(name, {'selection':'past year mature labels'}))
                    for period in ('all','2024','2025','2026'):
                        mlflow.log_metric(f'ic_{period}', float(np.mean([r['rank_ic'] for r in rows if r['period']==period])))
                    mlflow.log_artifacts(str(run/'results'/name), 'results')
            table = pd.DataFrame(metrics)
            table.to_csv(run/'metrics.csv', index=False, encoding='utf-8-sig')
            summary = table.groupby(['variant','period']).rank_ic.mean().unstack('period')
            summary['delta'] = summary['all']-summary.loc['baseline','all']
            summary.to_csv(run/'summary.csv', encoding='utf-8-sig')
            table[table.period.eq('all')].pivot(index='target', columns='variant', values='rank_ic').to_csv(run/'target_summary.csv', encoding='utf-8-sig')
            pd.DataFrame(quintiles).to_csv(run/'quintile_labels.csv', index=False, encoding='utf-8-sig')
            stats = [{'variant':n, **block_bootstrap((v-daily_tables['baseline']).dropna().mean(axis=1))}
                     for n,v in daily_tables.items() if n!='baseline']
            write_json(run/'paired_statistics.json', stats)
            records = [r for p in (run/'records').glob('*.json') for r in json.loads(p.read_text(encoding='utf-8'))]
            pd.DataFrame([{k:v for k,v in r.items() if k not in ('features','sample_keys','params')} for r in records]).to_csv(run/'training_records.csv', index=False, encoding='utf-8-sig')
            if any(sha(p)!=h for p,h in {**hashes, **production}.items()):
                raise ValueError('来源或生产文件在试验中变化')
            children = client.search_runs([eid], filter_string=f"tags.`mlflow.parentRunId` = '{parent.info.run_id}'", max_results=100)
            if len(children)!=16 or any(c.info.status!='FINISHED' for c in children):
                raise ValueError('结果子 Run 不完整')
            manifest.update(status='complete', model_records=len(records), result_variants=16,
                            baseline_reproduced=True, source_hashes_unchanged=True, production_hashes_unchanged=True)
            write_json(run/'run_manifest.json', manifest)
            for folder in ('models','selection','source'):
                mlflow.log_artifacts(str(run/folder), folder)
            for p in run.iterdir():
                if p.is_file():
                    mlflow.log_artifact(str(p))
            for name, row in summary.iterrows():
                mlflow.log_metric(f'{name}_mean_ic', float(row['all']))
            print(summary.to_string(), flush=True)
            print('COMPLETE '+json.dumps(manifest, ensure_ascii=False), flush=True)
        except BaseException as exc:
            manifest.update(status='failed', error=str(exc))
            write_json(run/'run_manifest.json', manifest)
            mlflow.log_artifact(str(run/'run_manifest.json'))
            raise


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--workers', type=int, default=2)
    parser.add_argument('--threads', type=int, default=2)
    args = parser.parse_args()
    if args.workers < 1 or args.threads < 1:
        parser.error('workers/threads 必须大于零')
    main(args)
