"""方向四：固定模型结构与种子，逐年更新底层LGBM训练样本；独立研究。"""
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

EXPERIMENT = "sector_lgbm_refresh_stage4_v1"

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

def make_lgb(seed, threads):
    return lgb.LGBMRegressor(
        objective="huber", n_estimators=180, learning_rate=0.04,
        num_leaves=31, max_depth=7, min_child_samples=200,
        subsample=0.85, subsample_freq=1, colsample_bytree=0.85,
        reg_alpha=0.10, reg_lambda=1.50, max_bin=127,
        random_state=seed, n_jobs=threads, verbosity=-1,
        deterministic=True, force_col_wise=True,
    )


OTHER = (*CORE, 'market_state_conditioned')
VARIANTS = {'baseline':{'technical':False,'core':[]},
            'technical_refresh':{'technical':True,'core':[]},
            'core_refresh':{'technical':False,'core':list(OTHER)},
            'full_refresh':{'technical':True,'core':list(OTHER)}}
for _group in OTHER:
    VARIANTS[f'only_{_group}']={'technical':False,'core':[_group]}
MAIN = ('technical_refresh','core_refresh','full_refresh','full_shrunk50')


def expanding_train(times,dates,y,year,bars):
    if year not in (2024,2025,2026):raise ValueError('底层更新仅允许2024–2026')
    end=purge_end(dates,f'{year}-01-01',bars)
    mask=times.between(TRAIN_START,end).to_numpy() & np.isfinite(y)
    original_end=purge_end(dates,TEST_START,bars)
    original=times.between(TRAIN_START,original_end).to_numpy() & np.isfinite(y)
    if mask.sum()<1000 or not np.all(mask[original]):raise ValueError('扩展训练未包含原合法历史')
    return mask,{'train_start':str(times[mask].min().date()),'train_end':str(end.date()),
        'train_rows':int(mask.sum()),'train_days':int(times[mask].nunique()),
        'source_final_train_end':str(original_end.date()),'source_final_train_rows':int(original.sum()),
        'added_rows':int(mask.sum()-original.sum()),'purge_bars':bars,'prediction_year':year}


def verify_original_params(booster):
    expected={'objective':'huber','num_iterations':180,'learning_rate':.04,'num_leaves':31,'max_depth':7,
        'min_data_in_leaf':200,'bagging_fraction':.85,'bagging_freq':1,'feature_fraction':.85,
        'lambda_l1':.1,'lambda_l2':1.5,'max_bin':127,'deterministic':True,'force_col_wise':True}
    for key,value in expected.items():
        actual=booster.params[key]
        if isinstance(value,float):
            if not np.isclose(actual,value,rtol=0,atol=1e-12):raise ValueError(f'冻结源模型超参不符: {key}')
        elif actual!=value:raise ValueError(f'冻结源模型超参不符: {key}')
    return int(booster.params['seed'])


def daily_rank_blend(times,baseline,candidate):
    a=np.asarray(baseline,float);b=np.asarray(candidate,float)
    if a.shape!=b.shape or len(times)!=len(a) or not np.isfinite(a).all() or not np.isfinite(b).all():
        raise ValueError('混合输入维度或数值异常')
    return .5*(pd.Series(a).groupby(np.asarray(times)).rank(pct=True,method='average').to_numpy()+
               pd.Series(b).groupby(np.asarray(times)).rank(pct=True,method='average').to_numpy())


def refresh_group(task):
    run,group,technical,threads=task;run=Path(run)
    kind='technical_subgroups_v1' if technical else 'market_state_group_v1' if group=='market_state_conditioned' else 'core_groups_v1'
    folder='technical_subgroups_v1' if technical else 'factor_groups_v1'
    frame=normalise(pd.read_parquet(SOURCE_RUN/'inputs'/folder/f'{group}.parquet'))
    targets=align(frame,normalise(pd.read_parquet(SOURCE_RUN/'inputs/targets.parquet')))
    dates=pd.DatetimeIndex(frame.time.unique()).sort_values();years=frame.time.dt.year.to_numpy()
    output=load_union(SOURCE_RUN,group);baseline=output.copy()
    fi=pd.MultiIndex.from_frame(frame[KEYS]);oi=pd.MultiIndex.from_frame(output[KEYS])
    positions=fi.get_indexer(oi)
    if (positions<0).any() or not fi.is_unique:raise ValueError('底层特征与预测主键不完整')
    records=[];metrics=[]
    with threadpool_limits(limits=threads):
        for target,bars in TARGETS.items():
            source=SOURCE_RUN/'models'/kind
            if kind!='market_state_group_v1':source/=group
            source/=f'{target}.txt'
            original=lgb.Booster(model_file=str(source));seed=verify_original_params(original)
            features=original.feature_name()
            if any(any(k in f.lower() for k in ('future_','delta_peak','delta_valley','ex_post','target_complete')) for f in features):raise ValueError('标签进入底层输入')
            if np.isinf(frame[features].to_numpy()).any():raise ValueError('底层特征包含无穷值')
            y=targets[target].to_numpy();pred=np.full(len(frame),np.nan)
            src_pos=np.flatnonzero(output.time.dt.year.eq(2023))
            src_pos=src_pos[np.linspace(0,len(src_pos)-1,min(24,len(src_pos)),dtype=int)]
            np.testing.assert_allclose(original.predict(frame.loc[positions[src_pos],features],num_threads=threads),
                output.iloc[src_pos][f'pred_{target}'],rtol=0,atol=1e-10)
            for year in (2024,2025,2026):
                train,info=expanding_train(frame.time,dates,y,year,bars)
                valid=years==year
                model=make_lgb(seed,threads);model.fit(frame.loc[train,features],y[train])
                pred[valid]=model.predict(frame.loc[valid,features])
                path=run/'models/lgbm'/group/target/f'{year}.txt';path.parent.mkdir(parents=True,exist_ok=True)
                model.booster_.save_model(str(path))
                sample=np.flatnonzero(valid);sample=sample[np.linspace(0,len(sample)-1,min(24,len(sample)),dtype=int)]
                example=frame.loc[sample,features];example.to_parquet(path.with_suffix('.example.parquet'),index=False)
                restored=lgb.Booster(model_file=str(path))
                err=float(np.max(abs(restored.predict(example,num_threads=threads)-pred[sample])))
                if err>1e-10:raise ValueError('底层模型重载不一致')
                info.update(stage='lgbm',group=group,technical=technical,kind=kind,target=target,year=year,features=features,
                    feature_dtypes={f:str(frame[f].dtype) for f in features},seed=seed,source_model=str(source),source_sha256=sha(source),
                    params=model.get_params(),model_file=str(path),model_sha256=sha(path),reload_max_abs_error=err,
                    prediction_start=str(frame.loc[valid,'time'].min().date()),prediction_end=str(frame.loc[valid,'time'].max().date()),
                    sample_keys=frame.loc[sample,KEYS].to_dict('records'))
                write_json(path.with_suffix('.json'),info);records.append(info)
                pd.DataFrame({'feature':features,'gain':model.booster_.feature_importance('gain'),
                              'split':model.booster_.feature_importance('split')}).to_csv(path.with_suffix('.importance.csv'),index=False,encoding='utf-8-sig')
            replace=output.time.dt.year.ge(2024).to_numpy()
            output.loc[replace,f'pred_{target}']=pred[positions[replace]]
            np.testing.assert_array_equal(output.loc[~replace,f'pred_{target}'],baseline.loc[~replace,f'pred_{target}'])
            cutoff=purge_end(dates,dates[-1]+pd.Timedelta(days=1),bars)
            for variant,data in [('frozen',baseline),('refreshed',output)]:
                for period in ('all',2024,2025,2026):
                    mask=data.time.le(cutoff) & (data.time.dt.year.ge(2024) if period=='all' else data.time.dt.year.eq(period))
                    metrics.append({'group':group,'target':target,'variant':variant,'period':str(period),
                                    **regression_metrics(data,target,f'pred_{target}',mask)})
            print(f'[底层更新] {group}/{target} 2024–2026 完成，固定seed={seed}',flush=True)
    dest=run/'refreshed_predictions'/f'{group}.parquet';dest.parent.mkdir(parents=True,exist_ok=True)
    output.to_parquet(dest,index=False,compression='zstd')
    write_json(run/'lgbm_records'/f'{group}.json',records)
    write_json(run/'base_metrics'/f'{group}.json',metrics)
    return group


def ridge_chain(panels,x,features,target,stage,directory,years):
    y=panels.frame[target].to_numpy();prediction=np.full(len(y),np.nan);records=[]
    for year in years:
        end=purge_end(panels.dates,f'{year}-01-01',TARGETS[target])
        train=panels.times.le(end).to_numpy() & np.isfinite(y) & np.isfinite(x).all(axis=1)
        if stage=='core':train &= panels.years>=2021
        valid=(panels.years==year)&np.isfinite(x).all(axis=1)
        if train.sum()<1000 or not valid.any():raise ValueError('堆叠训练样本不足')
        model=Ridge(alpha=1000.).fit(x[train],y[train]);prediction[valid]=model.predict(x[valid])
        path=directory/f'{target}_{year}.joblib';path.parent.mkdir(parents=True,exist_ok=True)
        joblib.dump({'model':model,'features':features},path)
        sample=np.flatnonzero(valid);sample=sample[np.linspace(0,len(sample)-1,min(24,len(sample)),dtype=int)]
        example=pd.DataFrame(x[sample],columns=features);example.to_parquet(path.with_suffix('.example.parquet'),index=False)
        err=float(np.max(abs(joblib.load(path)['model'].predict(example.to_numpy())-prediction[sample])))
        if err>1e-10:raise ValueError('Ridge重载不一致')
        record={'stage':stage,'target':target,'year':year,'train_start':str(panels.times[train].min().date()),
            'train_end':str(end.date()),'train_rows':int(train.sum()),'purge_bars':TARGETS[target],
            'features':features,'params':model.get_params(),'model_file':str(path),'model_sha256':sha(path),
            'reload_max_abs_error':err,'sample_keys':panels.frame.loc[sample,KEYS].to_dict('records')}
        write_json(path.with_suffix('.json'),record);records.append(record)
    return prediction,records


def run_target(task):
    run,target,threads=task;run=Path(run);p=Panels();ti=list(TARGETS).index(target)
    groups=sorted(f.stem for f in (SOURCE_RUN/'inputs/technical_subgroups_v1').glob('*.parquet'))
    records=[];technical={};technical_metrics=[];refreshed={}
    with threadpool_limits(limits=threads):
        tx,features=p.technical(target)
        rx=np.column_stack([p.rank(align(p.frame,pd.read_parquet(run/'refreshed_predictions'/f'{g}.parquet'))[f'pred_{target}'].to_numpy()) for g in groups])
        for mode,x in [('frozen',tx),('refreshed',rx)]:
            technical[mode],recs=ridge_chain(p,x,features,target,'technical',run/'models/technical'/mode,range(2021,2027));records.extend(recs)
            f=p.frame[['time',target]].copy();f['prediction']=technical[mode]
            cutoff=purge_end(p.dates,p.dates[-1]+pd.Timedelta(days=1),TARGETS[target])
            for period in ('all',2024,2025,2026):
                mask=p.times.le(cutoff).to_numpy() & ((p.years>=2024) if period=='all' else (p.years==period))
                technical_metrics.append({'target':target,'variant':mode,'period':str(period),**regression_metrics(f,target,'prediction',mask)})
        np.testing.assert_array_equal(technical['refreshed'][p.years<2024],technical['frozen'][p.years<2024])
        for group in OTHER:
            refreshed[group]=align(p.frame,pd.read_parquet(run/'refreshed_predictions'/f'{group}.parquet'))[f'pred_{target}'].to_numpy()
        output=p.frame[KEYS].copy()
        for name,cfg in VARIANTS.items():
            replace={'technical':technical['refreshed' if cfg['technical'] else 'frozen']}
            replace.update({g:refreshed[g] for g in cfg['core']})
            x,features=p.groups(target,replacements=replace)
            values,recs=ridge_chain(p,x,features,target,'core',run/'models/core'/name,range(2024,2027));records.extend(recs)
            output[name]=values
        mask=p.years>=2024;values=np.full(len(p.frame),np.nan)
        values[mask]=daily_rank_blend(p.times[mask],output.loc[mask,'baseline'],output.loc[mask,'full_refresh'])
        output['full_shrunk50']=values
        path=run/'target_predictions'/f'{target}.parquet';path.parent.mkdir(parents=True,exist_ok=True)
        output.to_parquet(path,index=False,compression='zstd')
        write_json(run/'ridge_records'/f'{target}.json',records);write_json(run/'technical_metrics'/f'{target}.json',technical_metrics)
        print(f'[更新下游] {target} 10套结果完成',flush=True)
    return target


def main(args):
    import mlflow
    from mlflow.tracking import MlflowClient
    run=DATA/'lgbm_refresh_research'/datetime.now().strftime('%Y%m%d_%H%M%S');run.mkdir(parents=True)
    plan={'direction':4,'variants':VARIANTS,'main':MAIN,'start_annual_refresh':2024,'refresh_years':[2024,2025,2026],
          'training_window':'expanding from2016','seed_policy':'fixed original final model seed across all refresh years',
          'frozen_before2024':'original2019-2022OOF and2023forward predictions remain unchanged',
          'ridge_alpha':1000,'original_feature_order_and_core_policy':True,'probability_retrained':False,
          'blend':'50/50 daily percentile rank on all targets and years; original-scale MAE/RMSE excluded',
          'historical_research_not_blind_test':True,'point_in_time_membership':False,'production_replaced':False,'next_direction_started':False}
    write_json(run/'locked_plan.json',plan)
    files=list((SOURCE_RUN/'predictions').glob('*.parquet'))+list((SOURCE_RUN/'inputs').rglob('*.parquet'))
    for kind in ('technical_subgroups_v1','core_groups_v1','market_state_group_v1'):files+=list((SOURCE_RUN/'models'/kind).rglob('*.txt'))
    reference=ROLLING_RUN/'supplement/results/only_technical_refresh/predictions.parquet';files.append(reference)
    hashes={str(p):sha(p) for p in files};production={p:sha(p) for p in json.loads((SOURCE_RUN/'production_before.json').read_text(encoding='utf-8'))}
    write_json(run/'source_hashes.json',hashes);write_json(run/'production_before.json',production)
    (run/'source').mkdir()
    for name in (Path(__file__).name,'test_sector_lgbm_refresh_research.py'):shutil.copy2(Path(__file__).with_name(name),run/'source'/name)
    write_json(run/'environment.json',{'python':os.sys.version,'packages':{n:importlib.metadata.version(n) for n in
        ('mlflow','lightgbm','numpy','pandas','scipy','scikit-learn')},'git_head':subprocess.check_output(['git','rev-parse','HEAD'],text=True).strip(),
        'git_dirty':bool(subprocess.check_output(['git','status','--porcelain']))})
    mlflow.set_tracking_uri(TRACKING);client=MlflowClient();exp=client.get_experiment_by_name(EXPERIMENT)
    eid=exp.experiment_id if exp else client.create_experiment(EXPERIMENT,artifact_location=(DATA/'models/mlflow_artifacts/lgbm_refresh_stage4_v1').as_uri())
    mlflow.set_experiment(experiment_id=eid)
    with mlflow.start_run(run_name=f'direction4_lgbm_refresh_{run.name}') as parent:
        manifest={'status':'running','run_dir':str(run),'experiment_id':eid,'parent_run_id':parent.info.run_id,'direction':4,'production_replaced':False}
        write_json(run/'run_manifest.json',manifest);print(json.dumps(manifest,ensure_ascii=False),flush=True)
        mlflow.set_tags({'experiment_kind':'custom_model_development','direction':'4_lgbm_training_data_refresh',
                        'historical_research_not_blind_test':'true','point_in_time_eligible':'false','probability_retrained':'false'})
        mlflow.log_params({'plan_sha256':sha(run/'locked_plan.json'),'workers':args.workers,'threads':args.threads,'local_output':str(run)})
        mlflow.log_artifact(str(run/'locked_plan.json'))
        try:
            groups=sorted(p.stem for p in (SOURCE_RUN/'inputs/technical_subgroups_v1').glob('*.parquet'))
            tasks=[(str(run),g,True,args.threads) for g in groups]+[(str(run),g,False,args.threads) for g in OTHER]
            with ProcessPoolExecutor(max_workers=args.workers) as pool:
                for future in as_completed([pool.submit(refresh_group,t) for t in tasks]):future.result()
            with ProcessPoolExecutor(max_workers=args.workers) as pool:
                for future in as_completed([pool.submit(run_target,(str(run),t,args.threads)) for t in TARGETS]):future.result()
            panels=Panels();frames={t:align(panels.frame,pd.read_parquet(run/'target_predictions'/f'{t}.parquet')) for t in TARGETS}
            all_rows=[];quintiles=[];daily_tables={}
            for name in [*VARIANTS,'full_shrunk50']:
                prediction=np.column_stack([frames[t][name] for t in TARGETS])
                if name=='baseline':
                    expected=align(panels.frame,pd.read_parquet(reference));mask=np.isin(panels.years,(2024,2025,2026))
                    np.testing.assert_allclose(prediction[mask],expected.loc[mask,[f'pred_{t}' for t in TARGETS]],atol=1e-10,rtol=0)
                rows=score_variant(panels,prediction,name,run/'results'/name,years=(2024,2025,2026))
                if name=='full_shrunk50':
                    for row in rows:
                        row.pop('mae',None);row.pop('rmse',None)
                    pd.DataFrame(rows).to_csv(run/'results'/name/'metrics.csv',index=False,encoding='utf-8-sig')
                all_rows.extend(rows);quintiles.extend(quintile_metrics(panels,prediction,name))
                daily=pd.read_parquet(run/'results'/name/'daily_ic.parquet')
                daily_tables[name]=daily.pivot(index='time',columns='target',values='ic')
                with mlflow.start_run(run_name=f'lgbm_refresh/{name}',nested=True):
                    mlflow.set_tags({'role':'fixed_main_comparison' if name in ('baseline',*MAIN) else 'single_core_group_diagnostic',
                                    'score_scale':'daily_percentile' if name=='full_shrunk50' else 'ridge_original_label_scale'})
                    mlflow.log_params(VARIANTS.get(name,{'blend':'daily_rank_half_baseline_half_full_refresh'}))
                    for period in ('all','2024','2025','2026'):mlflow.log_metric(f'ic_{period}',float(np.mean([r['rank_ic'] for r in rows if r['period']==period])))
                    mlflow.log_artifacts(str(run/'results'/name),'results')
            table=pd.DataFrame(all_rows);table.to_csv(run/'metrics.csv',index=False,encoding='utf-8-sig')
            summary=table.groupby(['variant','period']).rank_ic.mean().unstack('period')
            summary['delta']=summary['all']-summary.loc['baseline','all'];summary.to_csv(run/'summary.csv',encoding='utf-8-sig')
            table[table.period.eq('all')].pivot(index='target',columns='variant',values='rank_ic').to_csv(run/'target_summary.csv',encoding='utf-8-sig')
            pd.DataFrame(quintiles).to_csv(run/'quintile_labels.csv',index=False,encoding='utf-8-sig')
            write_json(run/'paired_statistics.json',[{'variant':n,**block_bootstrap((v-daily_tables['baseline']).dropna().mean(axis=1))} for n,v in daily_tables.items() if n!='baseline'])
            for folder in ('base_metrics','technical_metrics'):
                rows=[r for path in (run/folder).glob('*.json') for r in json.loads(path.read_text(encoding='utf-8'))]
                pd.DataFrame(rows).to_csv(run/f'{folder}.csv',index=False,encoding='utf-8-sig')
            lgbm=[r for p in (run/'lgbm_records').glob('*.json') for r in json.loads(p.read_text(encoding='utf-8'))]
            ridge=[r for p in (run/'ridge_records').glob('*.json') for r in json.loads(p.read_text(encoding='utf-8'))]
            for kind,records in [('lgbm',lgbm),('ridge',ridge)]:
                pd.DataFrame([{k:v for k,v in r.items() if k not in ('features','params','sample_keys','feature_dtypes')} for r in records]).to_csv(run/f'{kind}_training_records.csv',index=False,encoding='utf-8-sig')
            if len(lgbm)!=414 or len(ridge)!=234:raise ValueError('模型数不符合预定方案')
            if any(sha(p)!=h for p,h in {**hashes,**production}.items()):raise ValueError('来源或生产文件变化')
            children=client.search_runs([eid],filter_string=f"tags.`mlflow.parentRunId` = '{parent.info.run_id}'",max_results=100)
            if len(children)!=10 or any(c.info.status!='FINISHED' for c in children):raise ValueError('结果子Run不完整')
            manifest.update(status='complete',lgbm_fits=414,ridge_fits=234,result_variants=10,baseline_reproduced=True,
                            source_hashes_unchanged=True,production_hashes_unchanged=True)
            write_json(run/'run_manifest.json',manifest)
            write_json(run/'prediction_hashes.json',{str(p):sha(p) for folder in ('refreshed_predictions','target_predictions') for p in (run/folder).glob('*.parquet')})
            for folder in ('models','source'):mlflow.log_artifacts(str(run/folder),folder)
            for p in run.iterdir():
                if p.is_file():mlflow.log_artifact(str(p))
            for name in ('baseline',*MAIN):mlflow.log_metric(f'{name}_mean_ic',float(summary.loc[name,'all']))
            print(summary.to_string(),flush=True);print('COMPLETE '+json.dumps(manifest,ensure_ascii=False),flush=True)
        except BaseException as exc:
            manifest.update(status='failed',error=str(exc));write_json(run/'run_manifest.json',manifest)
            mlflow.log_artifact(str(run/'run_manifest.json'));raise


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--workers',type=int,default=3);parser.add_argument('--threads',type=int,default=3)
    args=parser.parse_args()
    if args.workers<1 or args.threads<1:parser.error('workers/threads必须为正')
    main(args)
