"""技术子组与核心组贡献权重的因果滚动研究，复制既有实现，不发布。"""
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


EXPERIMENT = "sector_weight_rolling_v1"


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


def adjusted_coefficients(coef, multipliers):
    """贡献倍数调整，保留符号及总绝对系数规模，不能误当作投资仓位。"""
    coef, multipliers = np.asarray(coef, float), np.asarray(multipliers, float)
    if coef.shape != multipliers.shape or not np.isfinite(coef).all() or not np.isfinite(multipliers).all():
        raise ValueError("权重维度/数值异常")
    if (multipliers < .5).any() or (multipliers > 1.5).any():
        raise ValueError("贡献倍数超出预定范围")
    weighted = coef * multipliers
    total = np.abs(weighted).sum()
    return weighted if total == 0 else weighted * (np.abs(coef).sum()/total)


class DailyEvaluator:
    """缓存每日实际值秩，trial 中只计算预测秩；不跨日期排名。"""
    def __init__(self, times, actual):
        from scipy.stats import rankdata
        times = np.asarray(times)
        actual = np.asarray(actual, float)
        valid = np.isfinite(actual)
        self.positions = np.flatnonzero(valid)
        times, actual = times[valid], actual[valid]
        self.groups = []
        starts = np.r_[0, np.flatnonzero(times[1:] != times[:-1])+1, len(times)]
        for a,b in zip(starts[:-1], starts[1:]):
            if b-a < 20:continue
            ranks=rankdata(actual[a:b],method="average")
            ranks-=ranks.mean()
            norm=np.linalg.norm(ranks)
            if norm>0:self.groups.append((a,b,ranks/norm))
        if len(self.groups)<20:raise ValueError("有效验证交易日不足")

    def score(self, prediction):
        from scipy.stats import rankdata
        prediction=np.asarray(prediction,float)[self.positions]
        if not np.isfinite(prediction).all():raise ValueError("预测含非有限值")
        values=[]
        for a,b,actual in self.groups:
            ranks=rankdata(prediction[a:b],method="average");ranks-=ranks.mean();norm=np.linalg.norm(ranks)
            if norm==0:raise ValueError("预测截面为常数")
            values.append(float(actual @ (ranks/norm)))
        halves=[float(x.mean()) for x in np.array_split(np.asarray(values),2)]
        return {"ic":float(np.mean(values)),"halves":halves,"days":len(values)}


def fit_at(panels,x,target,year):
    end=purge_end(panels.dates,f"{year}-01-01",TARGETS[target])
    y=panels.frame[target].to_numpy()
    train=panels.times.le(end).to_numpy() & np.isfinite(y) & np.isfinite(x).all(axis=1)
    if train.sum()<1000:raise ValueError("Ridge 训练样本不足")
    model=Ridge(alpha=1000.).fit(x[train],y[train])
    return model,{"train_end":str(end.date()),"train_start":str(panels.times[train].min().date()),
                  "train_rows":int(train.sum()),"boundary":f"{year}-01-01","purge_bars":TARGETS[target]}


def select_weights(panels,x,target,year,names,trials,path):
    """内层模型在 year-1 开始前拟合，内层标签必须在 year 开始前成熟。"""
    inner,info=fit_at(panels,x,target,year-1)
    end=purge_end(panels.dates,f"{year}-01-01",TARGETS[target])
    mask=(panels.years==year-1)&panels.times.le(end).to_numpy()&np.isfinite(x).all(axis=1)
    evaluator=DailyEvaluator(panels.times[mask],panels.frame.loc[mask,target])
    xv=x[mask]
    base=evaluator.score(xv@inner.coef_+inner.intercept_)
    def objective_value(score,mults):
        return float(score["ic"]-.15*np.std(score["halves"])-.0005*np.mean(np.log(mults)**2))
    study=optuna.create_study(direction="maximize",sampler=optuna.samplers.TPESampler(seed=20260918,n_startup_trials=12),
                              pruner=optuna.pruners.NopPruner())
    study.enqueue_trial({name:1. for name in names})
    # 单组增减对照先入队，再做联合搜索；总次数固定，不看外层表现追加。
    for name in names:
        for value in (.5,1.5):study.enqueue_trial({n:value if n==name else 1. for n in names})
    def objective(trial):
        mults=np.array([trial.suggest_float(n,.5,1.5) for n in names])
        coeff=adjusted_coefficients(inner.coef_,mults)
        score=evaluator.score(xv@coeff+inner.intercept_)
        trial.set_user_attr("score",score)
        return objective_value(score,mults)
    study.optimize(objective,n_trials=trials)
    default=study.trials[0]
    eligible=[t for t in study.trials if t.value>default.value+.001
              and all(a>=b-.003 for a,b in zip(t.user_attrs["score"]["halves"],base["halves"]))]
    best=max(eligible,key=lambda t:(t.value,-t.number)) if eligible else default
    multipliers=np.array([best.params[n] for n in names])
    record={"target":target,"outer_year":year,"inner_year":year-1,"inner_model":info,
            "inner_validation_start":str(panels.times[mask].min().date()),"inner_validation_end":str(end.date()),
            "selected_trial":best.number,"multipliers":dict(zip(names,multipliers.tolist())),
            "baseline_score":base,"selected_score":best.user_attrs["score"],"objective_gain":best.value-default.value,
            "trials":[{"number":t.number,"value":t.value,"params":t.params,"score":t.user_attrs["score"],"state":t.state.name} for t in study.trials]}
    write_json(path,record)
    return multipliers,record


def save_weight_model(path,model,multipliers,names,info,example):
    path.parent.mkdir(parents=True,exist_ok=True)
    coefficients=adjusted_coefficients(model.coef_,multipliers)
    payload={"coef":coefficients,"intercept":float(model.intercept_),"base_coef":model.coef_,"multipliers":multipliers,
             "features":names,"ridge_params":model.get_params(),"fit_info":info,"transform":"daily_cross_sectional_average_percentile"}
    joblib.dump(payload,path)
    loaded=joblib.load(path)
    expected=example@coefficients+model.intercept_
    error=float(np.max(np.abs(expected-(example@loaded["coef"]+loaded["intercept"]))))
    if error>1e-10:raise ValueError("权重模型重载失败")
    pd.DataFrame(example,columns=names).to_parquet(path.with_suffix(".example.parquet"),index=False)
    write_json(path.with_suffix(".json"),{**info,"features":names,"base_coef":model.coef_.tolist(),"multipliers":multipliers.tolist(),
        "effective_coef":coefficients.tolist(),"intercept":float(model.intercept_),"model_sha256":sha(path),"reload_error":error,
        "base_l1":float(np.abs(model.coef_).sum()),"effective_l1":float(np.abs(coefficients).sum())})
    return coefficients


def run_target(task):
    run,target,threads=task;run=Path(run)
    optuna.logging.set_verbosity(optuna.logging.WARNING)
    with threadpool_limits(limits=threads):
        panels=Panels();ti=list(TARGETS).index(target)
        tx,features=panels.technical(target)
        names=[f.removeprefix("score_").removesuffix(f"_{target}") for f in features]
        technical={mode:np.full(len(panels.frame),np.nan) for mode in ("base","weighted")}
        coefficients=[]
        for year in range(2021,2027):
            valid=panels.years==year
            mults,selection=select_weights(panels,tx,target,year,names,64,run/"selection/technical"/f"{target}_{year}.json")
            model,info=fit_at(panels,tx,target,year)
            for mode,mult in (("base",np.ones(len(names))),("weighted",mults)):
                coef=save_weight_model(run/"models/technical"/mode/f"{target}_{year}.joblib",model,mult,names,{**info,"target":target,"year":year,"mode":mode},tx[valid][:32])
                technical[mode][valid]=tx[valid]@coef+model.intercept_
                coefficients.extend({"layer":"technical","mode":mode,"target":target,"year":year,"feature":n,
                                     "base_coef":float(b),"multiplier":float(w),"effective_coef":float(c)} for n,b,w,c in zip(names,model.coef_,mult,coef))
            print(f"[技术权重] {target}/{year}: trial {selection['selected_trial']}, inner gain {selection['objective_gain']:.5f}",flush=True)
        outputs={n:np.full(len(panels.frame),np.nan) for n in ("baseline","technical_only","core_only","both")}
        # 单核心组的固定 0.5/1.5 倍诊断，用于区分联合搜索与组权重敏感性。
        for g in GROUPS:
            for factor in (.5,1.5):outputs[f"core_{g}_x{factor}"]=np.full(len(panels.frame),np.nan)
        for mode in ("base","weighted"):
            x,core_names=panels.groups(target,replacements={"technical":technical[mode]})
            x[panels.years<2021]=np.nan
            groups=list(POLICY[target])
            for year in (2024,2025,2026):
                valid=panels.years==year
                mults,selection=select_weights(panels,x,target,year,groups,48,run/"selection"/f"core_{mode}"/f"{target}_{year}.json")
                model,info=fit_at(panels,x,target,year)
                for adjusted,mult in ((False,np.ones(len(groups))),(True,mults)):
                    name=("both" if adjusted else "technical_only") if mode=="weighted" else ("core_only" if adjusted else "baseline")
                    coef=save_weight_model(run/"models/core"/name/f"{target}_{year}.joblib",model,mult,groups,{**info,"target":target,"year":year,"mode":name},x[valid][:32])
                    outputs[name][valid]=x[valid]@coef+model.intercept_
                    coefficients.extend({"layer":"core","mode":name,"target":target,"year":year,"feature":n,
                                         "base_coef":float(b),"multiplier":float(w),"effective_coef":float(c)} for n,b,w,c in zip(groups,model.coef_,mult,coef))
                if mode=="base":
                    for g in GROUPS:
                        for factor in (.5,1.5):
                            mult=np.ones(len(groups))
                            if g in groups:mult[groups.index(g)]=factor
                            outputs[f"core_{g}_x{factor}"][valid]=x[valid]@adjusted_coefficients(model.coef_,mult)+model.intercept_
                print(f"[核心权重] {mode}/{target}/{year}: trial {selection['selected_trial']}, inner gain {selection['objective_gain']:.5f}",flush=True)
        result=panels.frame[KEYS].copy()
        for name,values in outputs.items():result[name]=values
        (run/"target_predictions").mkdir(exist_ok=True)
        result.to_parquet(run/"target_predictions"/f"{target}.parquet",index=False,compression="zstd")
        pd.DataFrame(coefficients).to_csv(run/f"weights_{target}.csv",index=False,encoding="utf-8-sig")
        return target


def main(args):
    import mlflow
    from mlflow.tracking import MlflowClient
    run=DATA/"weight_research"/datetime.now().strftime("%Y%m%d_%H%M%S");run.mkdir(parents=True)
    plan={"technical_trials":64,"core_trials":48,"technical_years":list(range(2021,2027)),"outer_years":[2024,2025,2026],
          "multiplier_range":[.5,1.5],"sign_preserved":True,"absolute_coef_sum_preserved":True,
          "objective":"mean_daily_IC - .15*std(half_period_IC) - .0005*mean(log(multiplier)^2)",
          "selection":"objective gain > .001; neither half IC declines > .003; otherwise multipliers=1",
          "core_source":"original frozen causal scores; technical Ridge annually refitted with alpha1000",
          "technical_internal":"18 technical subgroup predictions; raw LGBM feature weights not modified",
          "primary_variants":["baseline","technical_only","core_only","both"],
          "diagnostics":"each core group's contribution x0.5 or x1.5; not used for selection",
          "point_in_time_membership":False,"historical_research_not_blind_test":True,"promotion":False}
    write_json(run/"locked_plan.json",plan)
    hashes={str(p):sha(p) for root in (SOURCE_RUN,ROLLING_RUN) for folder in ("predictions","models","supplement/results/only_technical_refresh")
            for p in (root/folder).rglob("*") if p.is_file() and p.suffix in (".parquet",".txt",".joblib")}
    production=json.loads((SOURCE_RUN/"production_before.json").read_text(encoding="utf-8"))
    write_json(run/"source_hashes.json",hashes);write_json(run/"production_before.json",production)
    (run/"source").mkdir()
    for name in (Path(__file__).name,"test_sector_weight_rolling_research.py"):shutil.copy2(Path(__file__).with_name(name),run/"source"/name)
    write_json(run/"environment.json",{"python":os.sys.version,"packages":{n:importlib.metadata.version(n) for n in ("mlflow","optuna","scipy","scikit-learn","numpy","pandas")}})
    mlflow.set_tracking_uri(TRACKING);client=MlflowClient();exp=client.get_experiment_by_name(EXPERIMENT)
    exp_id=exp.experiment_id if exp else client.create_experiment(EXPERIMENT,artifact_location=(DATA/"models/mlflow_artifacts/weight_rolling_v1").as_uri())
    mlflow.set_experiment(experiment_id=exp_id)
    with mlflow.start_run(run_name=f"contribution_weights_{run.name}") as parent:
        status={"status":"running","run_dir":str(run),"experiment_id":exp_id,"parent_run_id":parent.info.run_id,"production_replaced":False}
        write_json(run/"run_manifest.json",status);print(json.dumps(status,ensure_ascii=False),flush=True)
        mlflow.set_tags({"historical_research_not_blind_test":"true","point_in_time_eligible":"false","probabilities_recalibrated":"false"})
        mlflow.log_params({"technical_trials":64,"core_trials":48,"total_search_trials":4032,"workers":args.workers,"threads":args.threads,
                           "plan_sha256":sha(run/"locked_plan.json"),"local_output":str(run)})
        for f in ("locked_plan.json","source_hashes.json","production_before.json","environment.json"):mlflow.log_artifact(str(run/f))
        mlflow.log_artifacts(str(run/"source"),"source")
        try:
            with ProcessPoolExecutor(max_workers=args.workers) as pool:
                for future in as_completed([pool.submit(run_target,(str(run),t,args.threads)) for t in TARGETS]):future.result()
            panels=Panels();frames={t:align(panels.frame,pd.read_parquet(run/"target_predictions"/f"{t}.parquet")) for t in TARGETS}
            metrics=[];variants=[c for c in next(iter(frames.values())) if c not in KEYS]
            for name in variants:
                predictions=np.column_stack([frames[t][name] for t in TARGETS])
                if name=="baseline":
                    expected=align(panels.frame,pd.read_parquet(ROLLING_RUN/"supplement/results/only_technical_refresh/predictions.parquet"))
                    mask=np.isin(panels.years,(2024,2025,2026))
                    np.testing.assert_allclose(predictions[mask],expected.loc[mask,[f"pred_{t}" for t in TARGETS]],atol=1e-10)
                rows=score_variant(panels,predictions,name,run/"results"/name,years=(2024,2025,2026));metrics.extend(rows)
                with mlflow.start_run(run_name=f"weights/{name}",nested=True):
                    mlflow.set_tags({"role":"selected_weight_strategy" if name in plan['primary_variants'] else "fixed_sensitivity_diagnostic"})
                    for period in ("all","2024","2025","2026"):
                        mlflow.log_metric(f"ic_{period}",float(np.mean([r['rank_ic'] for r in rows if r['period']==period])))
                    mlflow.log_artifacts(str(run/"results"/name),"results")
            pd.DataFrame(metrics).to_csv(run/"weight_metrics.csv",index=False,encoding="utf-8-sig")
            weights=pd.concat([pd.read_csv(run/f"weights_{t}.csv") for t in TARGETS],ignore_index=True)
            weights.to_csv(run/"all_weights.csv",index=False,encoding="utf-8-sig")
            if any(sha(p)!=h for p,h in {**hashes,**production}.items()):raise ValueError("来源或生产文件变化")
            children=client.search_runs([exp_id],filter_string=f"tags.`mlflow.parentRunId` = '{parent.info.run_id}'",max_results=100)
            if len(children)!=16 or any(r.info.status!='FINISHED' for r in children):raise ValueError("16 个结果子运行验收失败")
            status.update(status="complete",result_variants=16,search_trials=4032,source_hashes_unchanged=True,production_hashes_unchanged=True)
            write_json(run/"run_manifest.json",status)
            for name in ("models","selection"):mlflow.log_artifacts(str(run/name),name)
            for name in ("run_manifest.json","all_weights.csv","weight_metrics.csv"):mlflow.log_artifact(str(run/name))
            print("COMPLETE "+json.dumps(status,ensure_ascii=False),flush=True)
        except BaseException as exc:
            status.update(status="failed",error=str(exc));write_json(run/"run_manifest.json",status);mlflow.log_artifact(str(run/"run_manifest.json"));raise


if __name__=="__main__":
    parser=argparse.ArgumentParser();parser.add_argument('--workers',type=int,default=3);parser.add_argument('--threads',type=int,default=3)
    args=parser.parse_args()
    if args.workers<1 or args.threads<1:parser.error('workers/threads 必须大于零')
    main(args)


