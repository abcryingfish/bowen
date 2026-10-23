"""方向三：按目标选择Ridge配置，固定网格、双年验证，不改生产。"""
from __future__ import annotations

import argparse
import itertools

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

EXPERIMENT = "sector_target_specific_stage3_v1"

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


CONFIGS = {}
for _ta, _ra, _window, _group in itertools.product((100.,1000.,10000.),(100.,1000.,10000.),('full','window3'),('original','no_breadth','technical_relative')):
    _name = 'baseline' if (_ta,_ra,_window,_group)==(1000.,1000.,'full','original') else f'T{int(_ta)}_R{int(_ra)}_{_window}_{_group}'
    CONFIGS[_name] = {'technical_alpha':_ta,'core_alpha':_ra,'window':_window,'group_policy':_group}
CONFIGS = {'baseline':CONFIGS['baseline'], **{k:v for k,v in CONFIGS.items() if k!='baseline'}}
STRATEGIES = ('shared_selection','target_selection','target_shrunk50','target_frozen2024')


def group_names(target, policy):
    if policy=='original':return list(POLICY[target])
    if policy=='no_breadth':return [g for g in POLICY[target] if g!='constituent_breadth']
    if policy=='technical_relative':return ['technical','relative_strength']
    raise ValueError('未知核心组政策')


def training_design(panels,x,target,year,stage,alpha,window):
    end=purge_end(panels.dates,f'{year}-01-01',TARGETS[target])
    y=panels.frame[target].to_numpy()
    full=panels.times.le(end).to_numpy() & np.isfinite(y) & np.isfinite(x).all(axis=1)
    if stage=='core':full &= panels.years>=2021
    train=full.copy()
    if window=='window3':
        start=panels.dates[max(0,panels.dates.get_loc(end)-755)]
        train &= panels.times.ge(start).to_numpy()
    elif window!='full':raise ValueError('未知训练窗口')
    if full.sum()<1000 or train.sum()<1000:raise ValueError('合法训练样本不足')
    effective_alpha=float(alpha*train.sum()/full.sum())
    return train,effective_alpha,{'train_start':str(panels.times[train].min().date()),'train_end':str(end.date()),
        'train_rows':int(train.sum()),'full_history_rows':int(full.sum()),'train_days':int(panels.times[train].nunique()),
        'base_alpha':alpha,'effective_alpha':effective_alpha,'window':window,'purge_bars':TARGETS[target]}


def fit_chain(panels,x,features,target,alpha,window,stage,directory,years):
    y=panels.frame[target].to_numpy();prediction=np.full(len(y),np.nan);records=[]
    for year in years:
        train,effective_alpha,info=training_design(panels,x,target,year,stage,alpha,window)
        valid=(panels.years==year) & np.isfinite(x).all(axis=1)
        if not valid.any():raise ValueError('预测区间为空')
        model=Ridge(alpha=effective_alpha).fit(x[train],y[train])
        prediction[valid]=model.predict(x[valid])
        path=directory/f'{target}_{year}.joblib';path.parent.mkdir(parents=True,exist_ok=True)
        joblib.dump({'model':model,'features':features},path)
        positions=np.flatnonzero(valid)
        positions=positions[np.linspace(0,len(positions)-1,min(24,len(positions)),dtype=int)]
        example=pd.DataFrame(x[positions],columns=features)
        example.to_parquet(path.with_suffix('.example.parquet'),index=False)
        err=float(np.max(abs(joblib.load(path)['model'].predict(example.to_numpy())-prediction[positions])))
        if err>1e-10:raise ValueError('模型重载预测不一致')
        info.update(stage=stage,target=target,year=year,features=features,params=model.get_params(),
                    model_file=str(path),model_sha256=sha(path),reload_max_abs_error=err,
                    sample_keys=panels.frame.loc[positions,KEYS].to_dict('records'))
        write_json(path.with_suffix('.json'),info);records.append(info)
    return prediction,records


def evaluate_fixed(panels,prediction,target,variant):
    cutoff=purge_end(panels.dates,panels.dates[-1]+pd.Timedelta(days=1),TARGETS[target])
    mask=(panels.years>=2022) & panels.times.le(cutoff).to_numpy() & np.isfinite(prediction)
    frame=panels.frame.loc[mask,['time',target]].copy();frame[f'pred_{target}']=prediction[mask]
    ic=daily_ics(frame,target)
    rows=[]
    for period in ('all',2024,2025,2026):
        select=(frame.time.dt.year>=2024) if period=='all' else frame.time.dt.year.eq(period)
        part=frame.loc[select].replace([np.inf,-np.inf],np.nan).dropna()
        days=ic[ic.index.year>=2024] if period=='all' else ic[ic.index.year==period]
        error=part[f'pred_{target}']-part[target]
        rows.append({'variant':variant,'sample':'test','period':str(period),'target':target,
                     'rows':len(part),'ic_days':len(days),'rank_ic':float(days.mean()),
                     'mae':float(error.abs().mean()),'rmse':float(np.sqrt((error**2).mean()))})
    return rows,ic


def run_target(task):
    run,target,threads=task;run=Path(run);panels=Panels()
    tx,tf=panels.technical(target);technical={};matrices={};records=[];metrics=[];daily={}
    outputs=panels.frame[KEYS].copy()
    with threadpool_limits(limits=threads):
        for alpha in (100.,1000.,10000.):
            values,recs=fit_chain(panels,tx,tf,target,alpha,'full','technical',run/'models/technical'/f'a{int(alpha)}',range(2021,2027))
            technical[alpha]=values;records.extend(recs)
            matrices[alpha]=panels.groups(target,replacements={'technical':values})
        for number,(name,cfg) in enumerate(CONFIGS.items(),1):
            matrix,all_features=matrices[cfg['technical_alpha']]
            groups=group_names(target,cfg['group_policy'])
            features=[f'score_{g}_{target}' for g in groups]
            x=matrix[:,[all_features.index(f) for f in features]]
            values,recs=fit_chain(panels,x,features,target,cfg['core_alpha'],cfg['window'],'core',run/'models/core'/name,range(2022,2027))
            outputs[name]=values;records.extend(recs)
            rows,ics=evaluate_fixed(panels,values,target,name);metrics.extend(rows);daily[name]=ics
            if number%9==0:print(f'[方向三] {target}: {number}/54 配置训练及逐日IC完成',flush=True)
    (run/'target_predictions').mkdir(exist_ok=True);(run/'target_daily_ic').mkdir(exist_ok=True)
    outputs.to_parquet(run/'target_predictions'/f'{target}.parquet',index=False,compression='zstd')
    pd.DataFrame(daily).rename_axis('time').reset_index().to_parquet(run/'target_daily_ic'/f'{target}.parquet',index=False,compression='zstd')
    write_json(run/'records'/f'{target}.json',records)
    write_json(run/'target_metrics'/f'{target}.json',metrics)
    return target


def validation_scores(daily,year,end,common_dates):
    dates=pd.DatetimeIndex(common_dates)
    dates=dates[(dates>=pd.Timestamp(f'{year-2}-01-01')) & (dates<=pd.Timestamp(end))]
    frame=daily.reindex(dates)
    if frame.empty or not np.isfinite(frame.to_numpy()).all():raise ValueError('验证日期缺失或IC非法')
    halves=[(dates.year==y)&((dates.month<=6) if half==0 else (dates.month>6)) for y in (year-2,year-1) for half in (0,1)]
    if any(int(mask.sum())<40 for mask in halves):raise ValueError('日历半年验证样本不足')
    scores={}
    for name in CONFIGS:
        values=frame[name].to_numpy()
        half_ics=[float(values[mask].mean()) for mask in halves]
        annual=[float(values[dates.year==y].mean()) for y in (year-2,year-1)]
        scores[name]={'ic':float(values.mean()),'half_ics':half_ics,'year_ics':annual,
                     'objective':float(values.mean()-.15*np.std(half_ics)),'days':len(values),
                     'half_days':[int(mask.sum()) for mask in halves]}
    return scores


def choose_config(scores):
    baseline=scores['baseline'];eligible=[]
    for name,score in scores.items():
        if name not in CONFIGS:continue
        if (score['objective']>baseline['objective']+.001 and
            all(a>=b for a,b in zip(score['year_ics'],baseline['year_ics'])) and
            all(a>=b-.003 for a,b in zip(score['half_ics'],baseline['half_ics']))):
            eligible.append((name,score))
    return max(eligible,key=lambda item:(item[1]['objective'],item[0]))[0] if eligible else 'baseline'


def blend_rank_predictions(times,baseline,candidate):
    baseline=np.asarray(baseline,float);candidate=np.asarray(candidate,float)
    if len(times)!=len(baseline) or baseline.shape!=candidate.shape or not np.isfinite(baseline).all() or not np.isfinite(candidate).all():
        raise ValueError('排名混合输入非法')
    a=pd.Series(baseline).groupby(np.asarray(times)).rank(method='average',pct=True).to_numpy()
    b=pd.Series(candidate).groupby(np.asarray(times)).rank(method='average',pct=True).to_numpy()
    return (a+b)*.5


def build_selections(run,panels,frames,dailies):
    common_dates=next(iter(dailies.values())).index
    for daily in dailies.values():common_dates=common_dates.intersection(daily.index)
    common_dates=common_dates.sort_values()
    pooled=sum(d.reindex(common_dates) for d in dailies.values())/len(TARGETS)
    outputs={name:np.full((len(panels.frame),6),np.nan) for name in STRATEGIES}
    choices=[];frozen={}
    for year in (2024,2025,2026):
        end=purge_end(panels.dates,f'{year}-01-01',60)
        shared_scores=validation_scores(pooled,year,end,common_dates)
        shared_choice=choose_config(shared_scores)
        write_json(run/'selection'/f'shared_{year}.json',{'year':year,'validation_end':str(end.date()),
            'selected':shared_choice,'scores':shared_scores,'selection_purge_bars':60})
        mask=panels.years==year
        for ti,target in enumerate(TARGETS):
            scores=validation_scores(dailies[target],year,end,common_dates)
            selected=choose_config(scores)
            if year==2024:frozen[target]=selected
            write_json(run/'selection'/f'{target}_{year}.json',{'year':year,'target':target,'validation_end':str(end.date()),
                'selected':selected,'scores':scores,'selection_purge_bars':60})
            frame=frames[target]
            outputs['shared_selection'][mask,ti]=frame.loc[mask,shared_choice]
            outputs['target_selection'][mask,ti]=frame.loc[mask,selected]
            outputs['target_frozen2024'][mask,ti]=frame.loc[mask,frozen[target]]
            outputs['target_shrunk50'][mask,ti]=frame.loc[mask,'baseline'] if selected=='baseline' else blend_rank_predictions(
                panels.times[mask],frame.loc[mask,'baseline'].to_numpy(),frame.loc[mask,selected].to_numpy())
            choices.append({'year':year,'target':target,'shared':shared_choice,'target_specific':selected,
                            'frozen2024':frozen[target],'validation_end':str(end.date()),
                            'validation_objective_gain':scores[selected]['objective']-scores['baseline']['objective']})
    pd.DataFrame(choices).to_csv(run/'selection_summary.csv',index=False,encoding='utf-8-sig')
    return outputs


def main(args):
    import mlflow
    from mlflow.tracking import MlflowClient
    run=DATA/'target_specific_research'/datetime.now().strftime('%Y%m%d_%H%M%S');run.mkdir(parents=True)
    plan={'direction':3,'configs':CONFIGS,'strategies':STRATEGIES,'outer_years':[2024,2025,2026],
          'validation':'previous two calendar years, common target dates, 60 trading day maturity',
          'selection':'IC-.15*std(four calendar-half IC); objective gain>.001; neither year worsens; each half decline<=.003',
          'alpha_window_scaling':'base_alpha*window_rows/full_history_rows','shrink':'50/50 daily percentile ranks',
          'frozen_strategy':'select using 2022/2023 for2024 then retain config with annual coefficient refit',
          'upstream_lgbm':'original frozen causal OOF/test','production_replaced':False,
          'historical_research_not_blind_test':True,'point_in_time_membership':False,'next_direction_started':False}
    write_json(run/'locked_plan.json',plan)
    files=list((SOURCE_RUN/'predictions').glob('*.parquet'))+list((SOURCE_RUN/'inputs/technical_subgroups_v1').glob('*.parquet'))
    reference=ROLLING_RUN/'supplement/results/only_technical_refresh/predictions.parquet';files.append(reference)
    hashes={str(p):sha(p) for p in files}
    production={p:sha(p) for p in json.loads((SOURCE_RUN/'production_before.json').read_text(encoding='utf-8'))}
    write_json(run/'source_hashes.json',hashes);write_json(run/'production_before.json',production)
    (run/'source').mkdir()
    for name in (Path(__file__).name,'test_sector_target_specific_research.py'):
        shutil.copy2(Path(__file__).with_name(name),run/'source'/name)
    write_json(run/'environment.json',{'python':os.sys.version,'packages':{n:importlib.metadata.version(n) for n in
        ('mlflow','numpy','pandas','scipy','scikit-learn')},'git_head':subprocess.check_output(['git','rev-parse','HEAD'],text=True).strip(),
        'git_dirty':bool(subprocess.check_output(['git','status','--porcelain']))})
    mlflow.set_tracking_uri(TRACKING);client=MlflowClient();exp=client.get_experiment_by_name(EXPERIMENT)
    eid=exp.experiment_id if exp else client.create_experiment(EXPERIMENT,artifact_location=(DATA/'models/mlflow_artifacts/target_specific_stage3_v1').as_uri())
    mlflow.set_experiment(experiment_id=eid)
    with mlflow.start_run(run_name=f'direction3_target_config_{run.name}') as parent:
        manifest={'status':'running','run_dir':str(run),'experiment_id':eid,'parent_run_id':parent.info.run_id,'direction':3,'production_replaced':False}
        write_json(run/'run_manifest.json',manifest);print(json.dumps(manifest,ensure_ascii=False),flush=True)
        mlflow.set_tags({'experiment_kind':'custom_model_development','direction':'3_target_specific',
                        'historical_research_not_blind_test':'true','point_in_time_eligible':'false'})
        mlflow.log_params({'plan_sha256':sha(run/'locked_plan.json'),'fixed_configs':54,'workers':args.workers,'threads':args.threads,'local_output':str(run)})
        mlflow.log_artifact(str(run/'locked_plan.json'))
        try:
            with ProcessPoolExecutor(max_workers=args.workers) as pool:
                for future in as_completed([pool.submit(run_target,(str(run),t,args.threads)) for t in TARGETS]):future.result()
            panels=Panels();frames={t:align(panels.frame,pd.read_parquet(run/'target_predictions'/f'{t}.parquet')) for t in TARGETS}
            dailies={t:pd.read_parquet(run/'target_daily_ic'/f'{t}.parquet').set_index('time') for t in TARGETS}
            fixed_rows=[r for p in (run/'target_metrics').glob('*.json') for r in json.loads(p.read_text(encoding='utf-8'))]
            baseline=np.column_stack([frames[t]['baseline'] for t in TARGETS])
            expected=align(panels.frame,pd.read_parquet(reference));mask=np.isin(panels.years,(2024,2025,2026))
            np.testing.assert_allclose(baseline[mask],expected.loc[mask,[f'pred_{t}' for t in TARGETS]],rtol=0,atol=1e-10)
            outputs=build_selections(run,panels,frames,dailies)
            primary={'baseline':baseline,**outputs};all_rows=list(fixed_rows);quintiles=[];daily_tables={}
            for name in CONFIGS:
                folder=run/'results'/name;folder.mkdir(parents=True,exist_ok=True)
                current=[r for r in fixed_rows if r['variant']==name];pd.DataFrame(current).to_csv(folder/'metrics.csv',index=False,encoding='utf-8-sig')
                daily=pd.DataFrame({t:d[name] for t,d in dailies.items()});daily=daily[daily.index.year>=2024]
                daily_tables[name]=daily
                daily.rename_axis('time').reset_index().melt(id_vars='time',var_name='target',value_name='ic').dropna().to_parquet(folder/'daily_ic.parquet',index=False,compression='zstd')
            for name,values in primary.items():
                rows=score_variant(panels,values,name,run/'results'/name,years=(2024,2025,2026))
                if name!='baseline':all_rows.extend(rows)
                else:
                    actual=pd.DataFrame(rows).sort_values(['period','target']).rank_ic.to_numpy()
                    check=pd.DataFrame([r for r in fixed_rows if r['variant']=='baseline']).sort_values(['period','target']).rank_ic.to_numpy()
                    np.testing.assert_allclose(actual,check,rtol=0,atol=1e-12)
                quintiles.extend(quintile_metrics(panels,values,name))
                daily=pd.read_parquet(run/'results'/name/'daily_ic.parquet')
                daily_tables[name]=daily.pivot(index='time',columns='target',values='ic')
                daily_tables[name].index=pd.to_datetime(daily_tables[name].index)
            for name in [*CONFIGS,*STRATEGIES]:
                rows=[r for r in all_rows if r['variant']==name]
                with mlflow.start_run(run_name=f'target_config/{name}',nested=True):
                    mlflow.set_tags({'role':'causal_config_selection' if name in STRATEGIES else 'fixed_config_diagnostic'})
                    mlflow.log_params(CONFIGS.get(name,{'strategy':name}))
                    for period in ('all','2024','2025','2026'):
                        mlflow.log_metric(f'ic_{period}',float(np.mean([r['rank_ic'] for r in rows if r['period']==period])))
                    mlflow.log_artifacts(str(run/'results'/name),'results')
            table=pd.DataFrame(all_rows);table.to_csv(run/'metrics.csv',index=False,encoding='utf-8-sig')
            summary=table.groupby(['variant','period']).rank_ic.mean().unstack('period')
            summary['delta']=summary['all']-summary.loc['baseline','all'];summary.to_csv(run/'summary.csv',encoding='utf-8-sig')
            table[table.period.eq('all')].pivot(index='target',columns='variant',values='rank_ic').to_csv(run/'target_summary.csv',encoding='utf-8-sig')
            pd.DataFrame(quintiles).to_csv(run/'quintile_labels.csv',index=False,encoding='utf-8-sig')
            stats=[]
            for name in STRATEGIES:
                for control in ('baseline','shared_selection'):
                    if name!=control:stats.append({'variant':name,'control':control,**block_bootstrap((daily_tables[name]-daily_tables[control]).dropna().mean(axis=1))})
            write_json(run/'paired_statistics.json',stats)
            records=[r for p in (run/'records').glob('*.json') for r in json.loads(p.read_text(encoding='utf-8'))]
            pd.DataFrame([{k:v for k,v in r.items() if k not in ('features','params','sample_keys')} for r in records]).to_csv(run/'training_records.csv',index=False,encoding='utf-8-sig')
            if len(records)!=1728:raise ValueError('模型记录数不是1728')
            if any(sha(p)!=h for p,h in {**hashes,**production}.items()):raise ValueError('来源或生产文件变化')
            children=client.search_runs([eid],filter_string=f"tags.`mlflow.parentRunId` = '{parent.info.run_id}'",max_results=100)
            if len(children)!=58 or any(c.info.status!='FINISHED' for c in children):raise ValueError('结果子Run不完整')
            manifest.update(status='complete',model_records=len(records),fixed_configs=54,result_variants=58,
                baseline_reproduced=True,source_hashes_unchanged=True,production_hashes_unchanged=True)
            write_json(run/'run_manifest.json',manifest)
            write_json(run/'prediction_hashes.json',{str(p):sha(p) for folder in ('target_predictions','target_daily_ic') for p in (run/folder).glob('*.parquet')})
            for folder in ('models','selection','source'):mlflow.log_artifacts(str(run/folder),folder)
            for p in run.iterdir():
                if p.is_file():mlflow.log_artifact(str(p))
            for name in primary:mlflow.log_metric(f'{name}_mean_ic',float(summary.loc[name,'all']))
            print(summary.loc[list(primary)].to_string(),flush=True);print('COMPLETE '+json.dumps(manifest,ensure_ascii=False),flush=True)
        except BaseException as exc:
            manifest.update(status='failed',error=str(exc));write_json(run/'run_manifest.json',manifest)
            mlflow.log_artifact(str(run/'run_manifest.json'));raise


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--workers',type=int,default=3);parser.add_argument('--threads',type=int,default=2)
    args=parser.parse_args()
    if args.workers<1 or args.threads<1:parser.error('workers/threads必须为正')
    main(args)
