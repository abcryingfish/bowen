"""方向二：技术原始特征与子组分数去冗余，独立研究，不发布。"""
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

EXPERIMENT = "sector_technical_redundancy_stage2_v1"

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

def lgb_seed(kind, gi, ti, year=None):
    if kind == "technical_subgroups_v1":
        return 20260819 + gi * 1000 + (ti if year is None else ti * 10 + year - 2019)
    offset = gi * 1000 if kind == "core_groups_v1" else 0
    return 20260820 + offset + (ti if year is None else ti * 10 + year)

def make_lgb(seed, threads):
    return lgb.LGBMRegressor(
        objective="huber", n_estimators=180, learning_rate=0.04,
        num_leaves=31, max_depth=7, min_child_samples=200,
        subsample=0.85, subsample_freq=1, colsample_bytree=0.85,
        reg_alpha=0.10, reg_lambda=1.50, max_bin=127,
        random_state=seed, n_jobs=threads, verbosity=-1,
        deterministic=True, force_col_wise=True,
    )


VARIANTS = {
    'baseline': {'raw': None, 'scores': None},
    'raw98': {'raw': .98, 'scores': None},
    'raw90': {'raw': .90, 'scores': None},
    'score95': {'raw': None, 'scores': .95},
    'score85': {'raw': None, 'scores': .85},
    'score70': {'raw': None, 'scores': .70},
    'raw90_score85': {'raw': .90, 'scores': .85},
}
PRIMARY = list(VARIANTS)


def correlation_inputs(frame, times, mask, max_rows=60000):
    """筛选只读训练期；先逐日排名中心化，再作确定性等距行抽样。"""
    mask = np.asarray(mask, bool)
    if len(mask) != len(frame) or len(times) != len(frame) or mask.sum() < 20:
        raise ValueError('相关筛选的训练样本不足或未对齐')
    values = frame.loc[mask].reset_index(drop=True).replace([np.inf, -np.inf], np.nan)
    dates = times.loc[mask].reset_index(drop=True)
    coverage = values.notna().mean().to_numpy()
    ranks = values.groupby(dates).rank(method='average', pct=True)
    ranks -= ranks.groupby(dates).transform('mean')
    positions = np.linspace(0, len(ranks)-1, min(max_rows, len(ranks)), dtype=int)
    sampled = ranks.iloc[positions]
    varying = sampled.nunique(dropna=True).to_numpy() > 1
    correlation = sampled.corr(min_periods=20).to_numpy()
    return correlation, coverage, varying, {'train_rows': int(mask.sum()), 'sample_rows': len(positions),
        'selection_start': str(dates.min().date()), 'selection_end': str(dates.max().date()),
        'sampling': 'evenly_spaced_training_rows_after_daily_rank_centering', 'max_sample_rows': max_rows}


def choose_features(names, correlation, coverage, varying, threshold):
    if not 0 < threshold <= 1:
        raise ValueError('相关阈值必须在(0,1]')
    names = list(names)
    corr = np.asarray(correlation, float)
    if len(set(names))!=len(names) or corr.shape!=(len(names),len(names)):
        raise ValueError('相关矩阵维度或特征名异常')
    candidates = [i for i in range(len(names)) if varying[i]]
    if not candidates:
        raise ValueError('没有可用于筛选的变动特征')
    centrality = np.nan_to_num(np.abs(corr), nan=0.)[:,candidates].mean(axis=1)
    order = sorted(candidates, key=lambda i: (-coverage[i], -centrality[i], names[i]))
    kept, removed = [], []
    for i in range(len(names)):
        if not varying[i]:
            removed.append({'feature':names[i], 'reason':'constant_daily_centered_rank_in_training_sample'})
    for i in order:
        matches = [j for j in kept if np.isfinite(corr[i,j]) and abs(corr[i,j]) >= threshold]
        if matches:
            j = max(matches, key=lambda k: abs(corr[i,k]))
            removed.append({'feature':names[i], 'reason':'absolute_correlation',
                            'representative':names[j], 'correlation':float(corr[i,j])})
        else:
            kept.append(i)
    selected = [n for i,n in enumerate(names) if i in kept]
    return selected, {'threshold':threshold, 'features_before':names, 'selected_features':selected,
                     'removed':removed, 'priority':[names[i] for i in order],
                     'coverage':{n:float(c) for n,c in zip(names,coverage)},
                     'centrality':{n:float(c) for n,c in zip(names,centrality)}}


def raw_group(task):
    run, group, gi, threads = task
    run = Path(run)
    frame = normalise(pd.read_parquet(SOURCE_RUN/'inputs/technical_subgroups_v1'/f'{group}.parquet'))
    target_frame = align(frame, normalise(pd.read_parquet(SOURCE_RUN/'inputs/targets.parquet')))
    dates = pd.DatetimeIndex(frame.time.unique()).sort_values()
    years = frame.time.dt.year.to_numpy()
    source_root = SOURCE_RUN/'models/technical_subgroups_v1'/group
    features = lgb.Booster(model_file=str(source_root/'delta_peak_20d.txt')).feature_name()
    if any(any(token in f.lower() for token in ('future_','delta_peak','delta_valley','ex_post','target_complete')) for f in features):
        raise ValueError('标签字段进入输入')
    if np.isinf(frame[features].to_numpy()).any():
        raise ValueError('原始特征存在无穷值')
    prediction = {v:frame.loc[years>=2019,[*KEYS,FAMILY]].copy() for v in ('raw98','raw90')}
    records=[]; correlation_cache={}
    with threadpool_limits(limits=threads):
        for ti,(target,bars) in enumerate(TARGETS.items(),1):
            y = target_frame[target].to_numpy()
            out = {v:np.full(len(frame),np.nan) for v in prediction}
            for year in (2019,2020,2021,2022,2023):
                boundary = frame.loc[years==year,'time'].min() if year<2023 else TEST_START
                end = purge_end(dates,boundary,bars)
                train = frame.time.between(TRAIN_START,end).to_numpy() & np.isfinite(y)
                valid = years==year if year<2023 else years>=2023
                if train.sum()<1000 or not valid.any():
                    raise ValueError('原始特征训练/预测样本不足')
                cache_key = hashlib.sha256(train.tobytes()).hexdigest()
                if cache_key not in correlation_cache:
                    correlation_cache[cache_key] = correlation_inputs(frame[features],frame.time,train)
                corr,coverage,varying,selection_meta = correlation_cache[cache_key]
                source = source_root/target/f'fold_{year}.txt' if year<2023 else source_root/f'{target}.txt'
                original = lgb.Booster(model_file=str(source))
                if original.feature_name()!=features:
                    raise ValueError('源模型特征顺序发生变化')
                seed = lgb_seed('technical_subgroups_v1',gi,ti,year if year<2023 else None)
                if original.params['seed']!=seed:
                    raise ValueError('种子与冻结原模型不一致')
                fitted={}
                for variant,threshold in (('raw98',.98),('raw90',.90)):
                    selected,selection = choose_features(features,corr,coverage,varying,threshold)
                    directory = run/'models/raw'/variant/group/target
                    directory.mkdir(parents=True,exist_ok=True)
                    path=directory/f'{year}.txt'
                    key=tuple(selected)
                    if selected==features:
                        booster=original;reuse=str(source);fit_kind='frozen_source_reused'
                    elif key in fitted:
                        booster,reuse=fitted[key];fit_kind='identical_selection_reused'
                    else:
                        model=make_lgb(seed,threads)
                        model.fit(frame.loc[train,selected],y[train])
                        booster=model.booster_;reuse=None;fit_kind='new_fit'
                    booster.save_model(str(path))
                    fitted[key]=(booster,str(path))
                    values=booster.predict(frame.loc[valid,selected],num_threads=threads)
                    out[variant][valid]=values
                    positions=np.flatnonzero(valid)
                    positions=positions[np.linspace(0,len(positions)-1,min(24,len(positions)),dtype=int)]
                    example=frame.loc[positions,selected]
                    example.to_parquet(path.with_suffix('.example.parquet'),index=False)
                    restored=lgb.Booster(model_file=str(path))
                    error=float(np.max(np.abs(restored.predict(example,num_threads=threads)-out[variant][positions])))
                    if error>1e-10:raise ValueError('LGBM重载不一致')
                    np.savez_compressed(path.with_suffix('.correlation.npz'),correlation=corr,coverage=coverage,varying=varying)
                    record={'stage':'raw','variant':variant,'group':group,'target':target,'year':year,'seed':seed,
                        'purge_bars':bars,'train_start':str(frame.loc[train,'time'].min().date()),'train_end':str(end.date()),
                        'train_rows':int(train.sum()),'prediction_start':str(frame.loc[valid,'time'].min().date()),
                        'prediction_end':str(frame.loc[valid,'time'].max().date()),'selection':{**selection,**selection_meta},
                        'params':make_lgb(seed,threads).get_params(),'fit_kind':fit_kind,'reused_from':reuse,
                        'model_file':str(path),'model_sha256':sha(path),'reload_max_abs_error':error,
                        'sample_keys':frame.loc[positions,KEYS].to_dict('records')}
                    write_json(path.with_suffix('.json'),record);records.append(record)
            for variant in prediction:
                prediction[variant][f'pred_{target}']=out[variant][years>=2019]
            print(f'[原始去冗余] {group}/{target} 两个阈值的5折模型完成',flush=True)
    for variant,values in prediction.items():
        path=run/'raw_predictions'/variant/f'{group}.parquet';path.parent.mkdir(parents=True,exist_ok=True)
        values.to_parquet(path,index=False,compression='zstd')
    write_json(run/'raw_records'/f'{group}.json',records)
    return group


def ridge_chain(panels,x,features,target,threshold,stage,directory,years):
    y=panels.frame[target].to_numpy();pred=np.full(len(y),np.nan);records=[]
    for year in years:
        end=purge_end(panels.dates,f'{year}-01-01',TARGETS[target])
        train=panels.times.le(end).to_numpy() & np.isfinite(y) & np.isfinite(x).all(axis=1)
        if stage=='core':train &= panels.years>=2021
        valid=(panels.years==year) & np.isfinite(x).all(axis=1)
        if train.sum()<1000 or not valid.any():raise ValueError('Ridge样本不足')
        data=pd.DataFrame(x,columns=features)
        path=directory/f'{target}_{year}.joblib';path.parent.mkdir(parents=True,exist_ok=True)
        selection=None
        if threshold is not None:
            corr,coverage,varying,meta=correlation_inputs(data,panels.times,train)
            selected,selection=choose_features(features,corr,coverage,varying,threshold)
            selection.update(meta)
            np.savez_compressed(path.with_suffix('.correlation.npz'),correlation=corr,coverage=coverage,varying=varying)
        else:selected=features
        columns=[features.index(f) for f in selected]
        reduced=x[:,columns]
        model=Ridge(alpha=1000.).fit(reduced[train],y[train])
        pred[valid]=model.predict(reduced[valid])
        joblib.dump({'model':model,'features':selected},path)
        positions=np.flatnonzero(valid)
        positions=positions[np.linspace(0,len(positions)-1,min(24,len(positions)),dtype=int)]
        example=pd.DataFrame(reduced[positions],columns=selected)
        example.to_parquet(path.with_suffix('.example.parquet'),index=False)
        error=float(np.max(np.abs(joblib.load(path)['model'].predict(example.to_numpy())-pred[positions])))
        if error>1e-10:raise ValueError('Ridge重载不一致')
        record={'stage':stage,'target':target,'year':year,'features':selected,'features_before':features,
            'train_start':str(panels.times[train].min().date()),'train_end':str(end.date()),'train_rows':int(train.sum()),
            'purge_bars':TARGETS[target],'params':model.get_params(),'selection':selection,'model_file':str(path),
            'model_sha256':sha(path),'reload_max_abs_error':error,'sample_keys':panels.frame.loc[positions,KEYS].to_dict('records')}
        write_json(path.with_suffix('.json'),record);records.append(record)
    return pred,records


def choose_prior(scores):
    base=scores['baseline']
    eligible=[(n,s) for n,s in scores.items() if n in PRIMARY and s['objective']>base['objective']+.001 and
              all(a>=b-.003 for a,b in zip(s['half_ics'],base['half_ics']))]
    return max(eligible,key=lambda ns:(ns[1]['objective'],ns[0]))[0] if eligible else 'baseline'


def run_target(task):
    run,target,threads=task;run=Path(run);panels=Panels();ti=list(TARGETS).index(target)
    indicators=sorted(p.stem for p in (SOURCE_RUN/'inputs/technical_subgroups_v1').glob('*.parquet'))
    matrices={None:panels.technical(target)};predictions={};records=[]
    with threadpool_limits(limits=threads):
        for variant,config in VARIANTS.items():
            raw=config['raw']
            if raw not in matrices:
                raw_name='raw98' if raw==.98 else 'raw90'
                columns=[panels.rank(align(panels.frame,pd.read_parquet(run/'raw_predictions'/raw_name/f'{g}.parquet'))[f'pred_{target}'].to_numpy()) for g in indicators]
                matrices[raw]=(np.column_stack(columns),[f'score_{g}_{target}' for g in indicators])
            tx,features=matrices[raw]
            tech,recs=ridge_chain(panels,tx,features,target,config['scores'],'technical',run/'models/technical'/variant,range(2021,2027))
            records.extend(recs)
            x,features=panels.groups(target,replacements={'technical':tech})
            top,recs=ridge_chain(panels,x,features,target,None,'core',run/'models/core'/variant,range(2023,2027))
            records.extend(recs);predictions[variant]=top
            print(f'[下游去冗余] {target}/{variant} 完成',flush=True)
        selected=np.full(len(panels.frame),np.nan);selections=[]
        for year in (2024,2025,2026):
            end=purge_end(panels.dates,f'{year}-01-01',TARGETS[target])
            mask=(panels.years==year-1)&panels.times.le(end).to_numpy();scores={}
            for name in PRIMARY:
                frame=panels.frame.loc[mask,['time',target]].copy();frame[f'pred_{target}']=predictions[name][mask]
                ic=daily_ics(frame,target)
                halves=[float(a.mean()) for a in np.array_split(ic.to_numpy(),2)]
                if len(ic)<100 or not np.isfinite(halves).all():raise ValueError('选择验证期不足')
                scores[name]={'ic':float(ic.mean()),'half_ics':halves,'objective':float(ic.mean()-.15*np.std(halves)),'days':len(ic)}
            choice=choose_prior(scores)
            selected[panels.years==year]=predictions[choice][panels.years==year]
            selections.append({'target':target,'outer_year':year,'validation_year':year-1,
                               'validation_end':str(end.date()),'selected':choice,'scores':scores})
        predictions['past_year_selector']=selected
        result=panels.frame[KEYS].copy()
        for name,values in predictions.items():result[name]=values
        path=run/'target_predictions'/f'{target}.parquet';path.parent.mkdir(parents=True,exist_ok=True)
        result.to_parquet(path,index=False,compression='zstd')
        write_json(run/'selection'/f'{target}.json',selections);write_json(run/'ridge_records'/f'{target}.json',records)
    return target


def main(args):
    import mlflow
    from mlflow.tracking import MlflowClient
    run=DATA/'technical_redundancy_research'/datetime.now().strftime('%Y%m%d_%H%M%S');run.mkdir(parents=True)
    plan={'direction':2,'next_direction_started':False,'variants':VARIANTS,'primary':PRIMARY,
        'selector':'prior mature year IC-.15*std(half IC); gain>.001; each half decline<=.003',
        'raw_oof_years':[2019,2020,2021,2022],'raw_final_boundary':'2023-01-01',
        'technical_years':list(range(2021,2027)),'core_years':list(range(2023,2027)),'outer_years':[2024,2025,2026],
        'feature_selection':'train-only daily centered percentile ranks; max60000 evenly spaced rows; abs correlation greedy',
        'representative_priority':'coverage descending; mean absolute correlation descending; name ascending',
        'label_used_for_selection':False,'ridge_alpha':1000,'production_replaced':False,
        'point_in_time_membership':False,'historical_research_not_blind_test':True}
    write_json(run/'locked_plan.json',plan)
    paths=list((SOURCE_RUN/'predictions').glob('*.parquet'))+list((SOURCE_RUN/'inputs/technical_subgroups_v1').glob('*.parquet'))
    paths+=list((SOURCE_RUN/'models/technical_subgroups_v1').rglob('*.txt'))
    paths += [SOURCE_RUN/'inputs/targets.parquet',ROLLING_RUN/'supplement/results/only_technical_refresh/predictions.parquet']
    hashes={str(p):sha(p) for p in paths}
    production={p:sha(p) for p in json.loads((SOURCE_RUN/'production_before.json').read_text(encoding='utf-8'))}
    write_json(run/'source_hashes.json',hashes);write_json(run/'production_before.json',production)
    (run/'source').mkdir()
    for name in (Path(__file__).name,'test_sector_technical_redundancy_research.py'):
        shutil.copy2(Path(__file__).with_name(name),run/'source'/name)
    write_json(run/'environment.json',{'python':os.sys.version,'packages':{n:importlib.metadata.version(n) for n in
        ('mlflow','lightgbm','numpy','pandas','scipy','scikit-learn')},
        'git_head':subprocess.check_output(['git','rev-parse','HEAD'],text=True).strip(),
        'git_dirty':bool(subprocess.check_output(['git','status','--porcelain']))})
    mlflow.set_tracking_uri(TRACKING);client=MlflowClient();exp=client.get_experiment_by_name(EXPERIMENT)
    eid=exp.experiment_id if exp else client.create_experiment(EXPERIMENT,artifact_location=(DATA/'models/mlflow_artifacts/technical_redundancy_stage2_v1').as_uri())
    mlflow.set_experiment(experiment_id=eid)
    with mlflow.start_run(run_name=f'direction2_redundancy_{run.name}') as parent:
        manifest={'status':'running','run_dir':str(run),'experiment_id':eid,'parent_run_id':parent.info.run_id,'direction':2,'production_replaced':False}
        write_json(run/'run_manifest.json',manifest);print(json.dumps(manifest,ensure_ascii=False),flush=True)
        mlflow.set_tags({'experiment_kind':'custom_model_development','direction':'2_technical_redundancy',
                        'point_in_time_eligible':'false','historical_research_not_blind_test':'true'})
        mlflow.log_params({'plan_sha256':sha(run/'locked_plan.json'),'workers':args.workers,'threads':args.threads,'local_output':str(run)})
        mlflow.log_artifact(str(run/'locked_plan.json'))
        try:
            groups=sorted(p.stem for p in (SOURCE_RUN/'inputs/technical_subgroups_v1').glob('*.parquet'))
            with ProcessPoolExecutor(max_workers=args.workers) as pool:
                for future in as_completed([pool.submit(raw_group,(str(run),g,i,args.threads)) for i,g in enumerate(groups,1)]):future.result()
            with ProcessPoolExecutor(max_workers=args.workers) as pool:
                for future in as_completed([pool.submit(run_target,(str(run),t,args.threads)) for t in TARGETS]):future.result()
            panels=Panels();frames={t:align(panels.frame,pd.read_parquet(run/'target_predictions'/f'{t}.parquet')) for t in TARGETS}
            rows=[];quintiles=[];daily_tables={}
            for name in [*VARIANTS,'past_year_selector']:
                predictions=np.column_stack([frames[t][name] for t in TARGETS])
                if name=='baseline':
                    expected=align(panels.frame,pd.read_parquet(paths[-1]))
                    mask=np.isin(panels.years,(2024,2025,2026))
                    np.testing.assert_allclose(predictions[mask],expected.loc[mask,[f'pred_{t}' for t in TARGETS]],rtol=0,atol=1e-10)
                metrics=score_variant(panels,predictions,name,run/'results'/name,years=(2024,2025,2026));rows.extend(metrics)
                quintiles.extend(quintile_metrics(panels,predictions,name))
                daily=pd.read_parquet(run/'results'/name/'daily_ic.parquet')
                daily_tables[name]=daily.pivot(index='time',columns='target',values='ic')
                with mlflow.start_run(run_name=f'redundancy/{name}',nested=True):
                    mlflow.set_tags({'role':'past_only_selector' if name=='past_year_selector' else 'fixed_primary_comparison'})
                    mlflow.log_params(VARIANTS.get(name,{'selection':'past year mature labels'}))
                    for period in ('all','2024','2025','2026'):
                        mlflow.log_metric(f'ic_{period}',float(np.mean([r['rank_ic'] for r in metrics if r['period']==period])))
                    mlflow.log_artifacts(str(run/'results'/name),'results')
            table=pd.DataFrame(rows);table.to_csv(run/'metrics.csv',index=False,encoding='utf-8-sig')
            summary=table.groupby(['variant','period']).rank_ic.mean().unstack('period')
            summary['delta']=summary['all']-summary.loc['baseline','all'];summary.to_csv(run/'summary.csv',encoding='utf-8-sig')
            table[table.period.eq('all')].pivot(index='target',columns='variant',values='rank_ic').to_csv(run/'target_summary.csv',encoding='utf-8-sig')
            pd.DataFrame(quintiles).to_csv(run/'quintile_labels.csv',index=False,encoding='utf-8-sig')
            write_json(run/'paired_statistics.json',[{'variant':n,**block_bootstrap((v-daily_tables['baseline']).dropna().mean(axis=1))} for n,v in daily_tables.items() if n!='baseline'])
            raw_records=[r for p in (run/'raw_records').glob('*.json') for r in json.loads(p.read_text(encoding='utf-8'))]
            ridge_records=[r for p in (run/'ridge_records').glob('*.json') for r in json.loads(p.read_text(encoding='utf-8'))]
            selections=[r for p in (run/'selection').glob('*.json') for r in json.loads(p.read_text(encoding='utf-8'))]
            pd.DataFrame([{k:v for k,v in r.items() if k!='scores'} for r in selections]).to_csv(run/'selection_summary.csv',index=False,encoding='utf-8-sig')
            for label,records in [('raw',raw_records),('ridge',ridge_records)]:
                export=[]
                for rec in records:
                    s=rec['selection'];before=s['features_before'] if s else rec['features_before'];after=s['selected_features'] if s else rec['features']
                    export.append({**{k:v for k,v in rec.items() if k not in ('selection','params','sample_keys','features_before','features')},
                                   'before_count':len(before),'after_count':len(after),'removed_count':len(before)-len(after)})
                pd.DataFrame(export).to_csv(run/f'{label}_summary.csv',index=False,encoding='utf-8-sig')
            if len(raw_records)!=1080 or len(ridge_records)!=420:raise ValueError('模型记录数异常')
            if any(sha(p)!=h for p,h in {**hashes,**production}.items()):raise ValueError('来源或生产文件发生变化')
            children=client.search_runs([eid],filter_string=f"tags.`mlflow.parentRunId` = '{parent.info.run_id}'",max_results=100)
            if len(children)!=8 or any(c.info.status!='FINISHED' for c in children):raise ValueError('MLflow结果Run不完整')
            manifest.update(status='complete',raw_model_records=len(raw_records),raw_new_fits=sum(r['fit_kind']=='new_fit' for r in raw_records),
                ridge_model_records=len(ridge_records),result_variants=8,baseline_reproduced=True,
                source_hashes_unchanged=True,production_hashes_unchanged=True)
            write_json(run/'run_manifest.json',manifest)
            for folder in ('models','selection','source'):mlflow.log_artifacts(str(run/folder),folder)
            for p in run.iterdir():
                if p.is_file():mlflow.log_artifact(str(p))
            for n,r in summary.iterrows():mlflow.log_metric(f'{n}_mean_ic',float(r['all']))
            print(summary.to_string(),flush=True);print('COMPLETE '+json.dumps(manifest,ensure_ascii=False),flush=True)
        except BaseException as exc:
            manifest.update(status='failed',error=str(exc));write_json(run/'run_manifest.json',manifest)
            mlflow.log_artifact(str(run/'run_manifest.json'));raise


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--workers',type=int,default=3);parser.add_argument('--threads',type=int,default=3)
    args=parser.parse_args()
    if args.workers<1 or args.threads<1:parser.error('workers/threads必须为正')
    main(args)
