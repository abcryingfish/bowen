"""20 个备选参数、逐层消融和近年滚动研究；复制原方法，独立输出，不发布。"""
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


EXPERIMENT = "sector_candidate20_ablation_rolling_v1"


TRACKING = "sqlite:///D:/database/sector_peak_valley_ml/models/mlflow.db"


SOURCE_RUN = DATA / "retraining/20260917_155739"


TUNED_GROUPS = ("constituent_breadth", "leader_diffusion", "market_state_conditioned")
OPTUNA_RUN = DATA / "optuna_research/20260917_163302"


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


def choose_twenty():
    """仅依据已经冻结的选参分数，排除上次已采用的 trial；不读取后续预测。"""
    pools = {}
    for path in sorted((OPTUNA_RUN / "optuna").glob("*.json")):
        payload = json.loads(path.read_text(encoding="utf-8"))
        stage, target = path.stem.split("__")
        if stage in TUNED_GROUPS and stage not in POLICY[target]:
            continue  # 顶层明确不使用该目标的组，调整它不会改变最终结果。
        base = payload["trials"][0]
        for trial in payload["trials"]:
            if trial["state"] != "COMPLETE" or trial["number"] in (0, payload["selected"]["trial"]):
                continue
            if trial["value"] <= base["value"] + .001:
                continue
            if any(a < b - .005 for a, b in zip(trial["user_attrs"]["fold_ics"], base["user_attrs"]["fold_ics"])):
                continue
            item = {"stage": stage, "target": target, "trial": trial["number"], "params": trial["params"],
                    "validation_objective": trial["value"], "baseline_objective": base["value"],
                    "validation_gain": trial["value"] - base["value"], "fold_ics": trial["user_attrs"]["fold_ics"],
                    "selected_before": payload["selected"]["selected_before"], "source_study": str(path),
                    "source_sha256": sha(path), "previous_selected_trial": payload["selected"]["trial"]}
            pools.setdefault(stage, []).append(item)
    chosen = []
    for stage in (*TUNED_GROUPS, "ridge_technical", "ridge_core_blend"):
        ranked = sorted(pools[stage], key=lambda x: (-x["validation_gain"], x["target"], x["trial"]))
        first, targets = [], set()
        for item in ranked:
            if item["target"] not in targets:
                first.append(item)
                targets.add(item["target"])
        first = first[:4]
        for item in ranked:
            if len(first) == 4:
                break
            if item not in first:
                first.append(item)
        if len(first) != 4:
            raise ValueError(f"{stage} 不足四个合格备选，不能凑数")
        chosen.extend(first)
    for i, item in enumerate(chosen, 1):
        item["id"] = f"candidate_{i:02d}"
    return chosen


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


def save_model(model, x, path, metadata):
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(model, lgb.LGBMRegressor):
        native = path.with_suffix(".txt")
        model.booster_.save_model(str(native))
        restored = lgb.Booster(model_file=str(native))
        difference = np.max(np.abs(model.predict(x) - restored.predict(x, num_threads=2)))
    else:
        native = path.with_suffix(".joblib")
        joblib.dump({"model": model, "metadata": metadata}, native)
        restored = joblib.load(native)["model"]
        difference = np.max(np.abs(model.predict(x) - restored.predict(x)))
    if not np.isfinite(difference) or difference > 1e-10:
        raise ValueError("模型重载不一致")
    x.to_parquet(path.with_suffix(".example.parquet"), index=False)
    write_json(path.with_suffix(".json"), {**metadata, "model_params": model.get_params(),
        "native_path": str(native), "sha256": sha(native), "reload_max_abs_error": float(difference), "features": list(x)})


def fit_ridge_chain(panels, x, features, target, alpha, years, outdir):
    y = panels.frame[target].to_numpy()
    output = np.full(len(y), np.nan)
    valid_x = np.isfinite(x).all(axis=1)
    for year in (*years, 2023):
        end = purge_end(panels.dates, f"{year}-01-01", TARGETS[target])
        train = panels.times.le(end).to_numpy() & np.isfinite(y) & valid_x
        valid = (panels.years == year if year != 2023 else panels.years >= 2023) & valid_x
        if train.sum() < 1000 or not valid.any():
            raise ValueError("Ridge 样本不足")
        model = Ridge(alpha=alpha).fit(x[train], y[train])
        output[valid] = model.predict(x[valid])
        if outdir:
            example = pd.DataFrame(x[valid][:32], columns=features)
            save_model(model, example, Path(outdir) / f"{target}_{year}", {
                "target": target, "year": year, "train_end": str(end.date()), "train_rows": int(train.sum()),
                "prediction_usage": "OOF" if year < 2023 else "historical_test", "input_transform": "daily_cross_sectional_rank"})
    return output


def alternate_lgb(task):
    run, choice, threads = task
    run = Path(run)
    group, target = choice["stage"], choice["target"]
    frame = normalise(pd.read_parquet(SOURCE_RUN / "inputs/factor_groups_v1" / f"{group}.parquet"))
    targets = align(frame, normalise(pd.read_parquet(SOURCE_RUN / "inputs/targets.parquet")))
    features = [c for c in frame if c not in {*KEYS, FAMILY}]
    y = targets[target].to_numpy()
    dates = pd.DatetimeIndex(frame.time.unique()).sort_values()
    output = np.full(len(frame), np.nan)
    ti = list(TARGETS).index(target) + 1
    kind = "market_state_group_v1" if group == "market_state_conditioned" else "core_groups_v1"
    gi = 0 if kind == "market_state_group_v1" else CORE.index(group) + 1
    directory = run / "candidates" / choice["id"] / "lgbm"
    with threadpool_limits(limits=threads):
        for year in (2019, 2020, 2021, 2022, 2023):
            end = purge_end(dates, f"{year}-01-01", TARGETS[target])
            train = frame.time.between(TRAIN_START, end).to_numpy() & np.isfinite(y)
            valid = frame.time.dt.year.eq(year).to_numpy() if year < 2023 else frame.time.ge(TEST_START).to_numpy()
            seed = lgb_seed(kind, gi, ti, year if year < 2023 else None)
            model = make_lgb(seed, threads).set_params(**choice["params"])
            model.fit(frame.loc[train, features], y[train])
            output[valid] = model.predict(frame.loc[valid, features])
            save_model(model, frame.loc[valid, features].iloc[:32], directory / f"{target}_{year}", {
                "choice": choice, "seed": seed, "train_end": str(end.date()), "train_rows": int(train.sum()),
                "target": target, "year": year, "prediction_usage": "OOF" if year < 2023 else "historical_test"})
    result = frame.loc[frame.time.ge("2019-01-01"), KEYS].copy()
    result["prediction"] = output[frame.time.ge("2019-01-01")]
    path = directory.parent / "lgbm_predictions.parquet"
    result.to_parquet(path, index=False, compression="zstd")
    print(f"[备选 LGBM] {choice['id']} {group}/{target} 完成", flush=True)
    return str(path)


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


def run_twenty(run, panels, choices, workers, threads):
    import mlflow
    from mlflow.models import infer_signature
    validate_ridge_context(run, panels, choices)
    with ProcessPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(alternate_lgb, (str(run), c, threads)) for c in choices if c["stage"] in TUNED_GROUPS]
        for future in as_completed(futures):
            future.result()
    summaries = []
    baseline = panels.predictions("core_blend")
    for choice in choices:
        name, target, stage = choice["id"], choice["target"], choice["stage"]
        ti = list(TARGETS).index(target)
        directory = run / "candidates" / name
        replacements = None
        alpha = 1000.0
        if stage in TUNED_GROUPS:
            alt = align(panels.frame, pd.read_parquet(directory / "lgbm_predictions.parquet"))
            replacements = {stage: alt.prediction.to_numpy()}
        elif stage == "ridge_technical":
            x, features = panels.technical(target)
            values = fit_ridge_chain(panels, x, features, target, choice["params"]["alpha"], (2020, 2021, 2022), directory / "technical")
            replacements = {"technical": values}
        else:
            alpha = choice["params"]["alpha"]
        x, features = panels.groups(target, replacements=replacements)
        scores = baseline.copy()
        scores[:, ti] = fit_ridge_chain(panels, x, features, target, alpha, (2021, 2022), directory / "top")
        write_json(directory / "choice.json", choice)
        rows = score_variant(panels, scores, name, directory)
        summaries.extend(rows)
        with mlflow.start_run(run_name=f"20_candidates/{name}/{stage}/{target}", nested=True):
            mlflow.set_tags({"role": "single_change_candidate", "test_used_for_selection": "false", "probability_calibration": "not_performed_score_research_only"})
            mlflow.log_params({"stage": stage, "target": target, "source_trial": choice["trial"], **choice["params"]})
            mlflow.log_metric("source_validation_gain", choice["validation_gain"])
            for row in rows:
                if row["period"] == "all" and row["target"] == target:
                    mlflow.log_metric(f"{row['sample']}_affected_target_ic", row["rank_ic"])
            info_path = directory / "top" / f"{target}_2023.joblib"
            info = joblib.load(info_path)
            model = info["model"]
            example = pd.read_parquet(info_path.with_suffix(".example.parquet"))
            logged = mlflow.sklearn.log_model(model, name="final_top_ridge", input_example=example,
                signature=infer_signature(example, model.predict(example)), serialization_format="cloudpickle",
                pip_requirements=[f"{n}=={importlib.metadata.version(n)}" for n in ("scikit-learn", "numpy", "pandas", "cloudpickle")])
            restored = mlflow.sklearn.load_model(logged.model_uri)
            error = float(np.max(np.abs(restored.predict(example) - model.predict(example))))
            if error > 1e-10:
                raise ValueError("MLflow 重载不一致")
            mlflow.log_metric("model_reload_max_abs_error", error)
            mlflow.log_artifacts(str(directory), "candidate")
        print(f"[20候选] {name} {stage}/{target} 完成", flush=True)
    pd.DataFrame(summaries).to_csv(run / "candidate20_metrics.csv", index=False, encoding="utf-8-sig")


def validate_ridge_context(run, panels, choices):
    """单层试验换回基准上游后，原 source trial 的更高验证分数必须重新成立。"""
    records = []
    for choice in choices:
        if choice["stage"] not in ("ridge_technical", "ridge_core_blend"):
            continue
        target = choice["target"]
        year = 2019 if choice["stage"] == "ridge_technical" else 2020
        x, _ = panels.technical(target) if year == 2019 else panels.groups(target)
        y = panels.frame[target].to_numpy()
        mature = purge_end(panels.dates, f"{year+1}-01-01", TARGETS[target])
        results = {}
        for alpha in (1000., float(choice["params"]["alpha"])):
            ics = []
            for begin, stop in ((f"{year}-06-01", f"{year}-08-01"), (f"{year}-08-01", f"{year+1}-01-01")):
                valid = panels.times.ge(begin).to_numpy() & panels.times.lt(stop).to_numpy() & panels.times.le(mature).to_numpy()
                boundary = panels.times[valid].min()
                end = purge_end(panels.dates, boundary, TARGETS[target])
                train = (panels.years == year) & panels.times.le(end).to_numpy() & np.isfinite(y) & np.isfinite(x).all(axis=1)
                if train.sum() < 1000:
                    raise ValueError("Ridge 验证上下文样本不足")
                model = Ridge(alpha=alpha).fit(x[train], y[train])
                metric = panels.frame.loc[valid, ["time", target]].copy()
                metric["prediction"] = model.predict(x[valid])
                ics.append(regression_metrics(metric, target, "prediction")["rank_ic"])
            results[str(alpha)] = {"fold_ics": ics, "objective": float(np.mean(ics) - .15*np.std(ics))}
        baseline = results["1000.0"]
        candidate = results[str(float(choice["params"]["alpha"]))]
        good = candidate["objective"] > baseline["objective"] + .001 and all(a >= b-.005 for a,b in zip(candidate["fold_ics"],baseline["fold_ics"]))
        records.append({"id": choice["id"], "target": target, "passed": good, "scores": results})
        if not good:
            raise ValueError(f"{choice['id']} 在固定基准上游未达到改善门槛，不得照搬另一上游的验证成绩")
    write_json(Path(run) / "ridge_candidate_validation_context.json", records)


def run_ablation(run, panels):
    import itertools
    import mlflow
    alpha = json.loads((OPTUNA_RUN / "selected_ridge_core_blend.json").read_text(encoding="utf-8"))
    variants = [(f"factorial_L{l}_T{t}_R{r}", TUNED_GROUPS if l else (), bool(t), bool(r))
                for l, t, r in itertools.product((0, 1), repeat=3)]
    variants += [(f"only_{g}", (g,), False, False) for g in TUNED_GROUPS]
    rows = []
    for name, tuned, tech, top in variants:
        scores = np.full((len(panels.frame), len(TARGETS)), np.nan)
        directory = run / "ablation" / name
        for ti, target in enumerate(TARGETS):
            x, features = panels.groups(target, tuned_groups=tuned, technical_tuned=tech)
            scores[:, ti] = fit_ridge_chain(panels, x, features, target, alpha[target]["alpha"] if top else 1000., (2021, 2022), directory / "top")
        if name in ("factorial_L0_T0_R0", "factorial_L1_T1_R1"):
            reference = panels.predictions("core_blend", name.endswith("R1"))
            np.testing.assert_allclose(scores, reference, atol=1e-10, equal_nan=True)
        metrics = score_variant(panels, scores, name, directory)
        rows.extend(metrics)
        with mlflow.start_run(run_name=f"ablation/{name}", nested=True):
            mlflow.set_tags({"role": "layer_ablation", "test_used_for_selection": "false"})
            mlflow.log_params({"tuned_lgbm_groups": str(tuned), "tuned_technical_ridge": tech, "tuned_top_ridge": top})
            for sample in ("oof", "test"):
                mlflow.log_metric(f"{sample}_mean_ic", float(np.mean([r["rank_ic"] for r in metrics if r["sample"] == sample and r["period"] == "all"])))
            mlflow.log_artifacts(str(directory), "ablation")
        print(f"[逐层消融] {name} 完成", flush=True)
    pd.DataFrame(rows).to_csv(run / "ablation_metrics.csv", index=False, encoding="utf-8-sig")


def rolling_base(task):
    run, group, threads = task
    run = Path(run)
    frame = normalise(pd.read_parquet(SOURCE_RUN / "inputs/factor_groups_v1" / f"{group}.parquet"))
    targets = align(frame, normalise(pd.read_parquet(SOURCE_RUN / "inputs/targets.parquet")))
    features = [c for c in frame if c not in {*KEYS, FAMILY}]
    dates = pd.DatetimeIndex(frame.time.unique()).sort_values()
    result = frame[KEYS].copy()
    with threadpool_limits(limits=threads):
        for ti, (target, bars) in enumerate(TARGETS.items(), 1):
            prediction = np.full(len(frame), np.nan)
            y = targets[target].to_numpy()
            for year in range(2021, 2027):
                end = purge_end(dates, f"{year}-01-01", bars)
                # 更新时点与 5 年历史窗口为事先固定规则，不根据外层指标挑选。
                train = frame.time.between(pd.Timestamp(f"{year-5}-01-01"), end).to_numpy() & np.isfinite(y)
                valid = frame.time.dt.year.eq(year).to_numpy()
                if train.sum() < 1000:
                    raise ValueError("滚动 LGBM 样本不足")
                kind = "market_state_group_v1" if group == "market_state_conditioned" else "core_groups_v1"
                gi = 0 if kind == "market_state_group_v1" else CORE.index(group) + 1
                seed = lgb_seed(kind, gi, ti, year)
                model = make_lgb(seed, threads)
                model.fit(frame.loc[train, features], y[train])
                prediction[valid] = model.predict(frame.loc[valid, features])
                save_model(model, frame.loc[valid, features].iloc[:32], run / "rolling/base_models" / group / f"{target}_{year}", {
                    "target": target, "year": year, "group": group, "train_start": str(frame.loc[train, "time"].min().date()),
                    "train_end": str(end.date()), "train_rows": int(train.sum()), "purge_bars": bars,
                    "method": "original_hyperparams_annual_refit_five_year_window", "seed": seed})
            result[f"pred_{target}"] = prediction
            print(f"[滚动LGBM] {group}/{target} 2021–2026 完成", flush=True)
    path = run / "rolling" / f"{group}_rolling.parquet"
    result.loc[frame.time.ge("2019-01-01")].to_parquet(path, index=False, compression="zstd")
    return str(path)


def rolling_technical(panels, run):
    result = np.full((len(panels.frame), 6), np.nan)
    for ti, (target, bars) in enumerate(TARGETS.items()):
        x, features = panels.technical(target)
        y = panels.frame[target].to_numpy()
        for year in range(2021, 2027):
            end = purge_end(panels.dates, f"{year}-01-01", bars)
            train = panels.times.le(end).to_numpy() & np.isfinite(y) & np.isfinite(x).all(axis=1)
            valid = panels.years == year
            model = Ridge(alpha=1000.).fit(x[train], y[train])
            result[valid, ti] = model.predict(x[valid])
            save_model(model, pd.DataFrame(x[valid][:32], columns=features), run / "rolling/technical_models" / f"{target}_{year}", {
                "year": year, "target": target, "train_end": str(end.date()), "train_rows": int(train.sum()),
                "method": "annual_technical_ridge_original_alpha_upstream_frozen_past_only"})
    return result


ROLLING_OPTIONS = {
    "ridge_1000": {"alpha": 1000., "half_life": None, "window": None, "blend": 0.},
    "ridge_10": {"alpha": 10., "half_life": None, "window": None, "blend": 0.},
    "ridge_100000": {"alpha": 100000., "half_life": None, "window": None, "blend": 0.},
    "recent_weight": {"alpha": 1000., "half_life": 252, "window": None, "blend": 0.},
    "two_year_window": {"alpha": 1000., "half_life": None, "window": 504, "blend": 0.},
    "blend_equal25": {"alpha": 1000., "half_life": None, "window": None, "blend": .25},
    "blend_equal50": {"alpha": 1000., "half_life": None, "window": None, "blend": .5},
    "equal_weight": {"alpha": 1000., "half_life": None, "window": None, "blend": 1.},
}


def recency_weights(dates, times, train, end, half_life):
    if half_life is None:
        return None
    age = dates.get_indexer([end])[0] - dates.get_indexer(pd.DatetimeIndex(times[train]))
    weights = np.exp2(-age / half_life)
    # 归一均值为 1：只改变样本相对权重，不隐式改变 Ridge alpha 的有效强度。
    return weights / weights.mean()


def fit_rolling_option(panels, x, target, boundary, valid, option, path=None, features=None):
    end = purge_end(panels.dates, boundary, TARGETS[target])
    y = panels.frame[target].to_numpy()
    train = panels.times.le(end).to_numpy() & np.isfinite(y) & np.isfinite(x).all(axis=1)
    if option["window"]:
        last = panels.dates.get_indexer([end])[0]
        first = panels.dates[max(0, last - option["window"] + 1)]
        train &= panels.times.ge(first).to_numpy()
    if train.sum() < 1000 or not valid.any():
        raise ValueError("滚动 Ridge 样本不足")
    sample_weight = recency_weights(panels.dates, panels.times, train, end, option["half_life"])
    model = Ridge(alpha=option["alpha"]).fit(x[train], y[train], sample_weight=sample_weight)
    raw = model.predict(x[valid])
    # 权重混合先在同日截面统一量纲，避免预测值尺度与百分位相混。
    if option["blend"]:
        ranks = pd.Series(raw).groupby(panels.times.loc[valid].reset_index(drop=True)).rank(method="average", pct=True).to_numpy()
        raw = (1-option["blend"]) * ranks + option["blend"] * x[valid].mean(axis=1)
    if path:
        save_model(model, pd.DataFrame(x[valid][:32], columns=features), path, {
            "target": target, "boundary": str(pd.Timestamp(boundary).date()), "train_end": str(end.date()),
            "train_start": str(panels.times[train].min().date()), "train_rows": int(train.sum()), "option": option,
            "sample_weights_mean": 1. if sample_weight is None else float(sample_weight.mean()),
            "output_transform": "daily_rank_then_equal_weight_blend" if option["blend"] else "raw_ridge"})
    return raw


def run_rolling(run, panels, workers, threads):
    import mlflow
    with ProcessPoolExecutor(max_workers=workers) as pool:
        for future in as_completed([pool.submit(rolling_base, (str(run), g, threads)) for g in TUNED_GROUPS]):
            future.result()
    refreshed = {g: align(panels.frame, pd.read_parquet(run / "rolling" / f"{g}_rolling.parquet"))[[f"pred_{t}" for t in TARGETS]].to_numpy() for g in TUNED_GROUPS}
    technical = rolling_technical(panels, run)
    variants = {f"{source}_{option}": np.full((len(panels.frame), 6), np.nan)
                for source in ("frozen", "refreshed") for option in (*ROLLING_OPTIONS, "inner_selected")}
    selections = []
    for source in ("frozen", "refreshed"):
        for ti, (target, bars) in enumerate(TARGETS.items()):
            replacements = None if source == "frozen" else {**{g: refreshed[g][:, ti] for g in TUNED_GROUPS}, "technical": technical[:, ti]}
            x, features = panels.groups(target, replacements=replacements)
            # 两个上游版本均从 2021 起训练顶层，避免混入前 2023 最终模型的拟合内分数。
            x[panels.years < 2021] = np.nan
            for year in (2024, 2025, 2026):
                outer_valid = panels.years == year
                mature = purge_end(panels.dates, f"{year}-01-01", bars)
                inner_valid = (panels.years == year-1) & panels.times.le(mature).to_numpy()
                objective = {}
                for name, option in ROLLING_OPTIONS.items():
                    inner = fit_rolling_option(panels, x, target, f"{year-1}-01-01", inner_valid, option)
                    metric = panels.frame.loc[inner_valid, ["time", target]].copy()
                    metric[f"pred_{target}"] = inner
                    objective[name] = regression_metrics(metric, target, f"pred_{target}")["rank_ic"]
                    outer = fit_rolling_option(panels, x, target, f"{year}-01-01", outer_valid, option,
                        run / "rolling/models" / source / f"{target}_{year}_{name}", features)
                    variants[f"{source}_{name}"][outer_valid, ti] = outer
                best = max(objective, key=objective.get)
                # 事先固定的最小改善门槛，外层 IC 不参与选择。
                selected = best if objective[best] > objective["ridge_1000"] + .001 else "ridge_1000"
                variants[f"{source}_inner_selected"][outer_valid, ti] = variants[f"{source}_{selected}"][outer_valid, ti]
                selections.append({"source": source, "target": target, "outer_year": year, "inner_year": year-1,
                    "inner_mature_end": str(mature.date()), "selected": selected, "inner_ics": objective,
                    "selection_rule": "best_inner_daily_ic_exceeds_ridge1000_by_0.001_else_baseline"})
            print(f"[近年滚动] {source}/{target} 完成", flush=True)
    write_json(run / "rolling/inner_selections.json", selections)
    rows = []
    variants["static_same_method"] = panels.predictions("core_blend")
    for name, values in variants.items():
        directory = run / "rolling/results" / name
        metrics = score_variant(panels, values, name, directory, years=(2024, 2025, 2026))
        rows.extend(metrics)
        with mlflow.start_run(run_name=f"rolling/{name}", nested=True):
            mlflow.set_tags({"role": "rolling_score_evaluation", "outer_years": "2024,2025,2026",
                            "historical_research_not_blind_test": "true"})
            for period in ("all", "2024", "2025", "2026"):
                current = [r["rank_ic"] for r in metrics if r["period"] == period]
                mlflow.log_metric(f"ic_{period}", float(np.mean(current)))
            mlflow.log_artifacts(str(directory), "results")
    pd.DataFrame(rows).to_csv(run / "rolling_metrics.csv", index=False, encoding="utf-8-sig")


def main(args):
    import mlflow
    from mlflow.tracking import MlflowClient
    choices = choose_twenty()
    run = DATA / "candidate20_research" / datetime.now().strftime("%Y%m%d_%H%M%S")
    run.mkdir(parents=True)
    plan = {"candidate_count": 20, "selection": "4 alternatives per each of 3 LGBM groups and 2 Ridge layers; source validation only; exclude prior winner",
            "candidates": choices, "ablation": "2x2x2 LGBM/technical_Ridge/top_Ridge plus each LGBM group alone",
            "rolling_outer_years": [2024, 2025, 2026], "rolling_inner_year": "outer_year-1, labels mature before outer",
            "rolling_lgbm": "three groups annual refit original parameters, five-year window, 2021-2026",
            "rolling_technical": "annual alpha1000 on causal fixed base scores",
            "rolling_options": ROLLING_OPTIONS, "same_data_and_fixed_membership_limitation": True,
            "historical_test_previously_viewed": True, "promotion": False, "probability_recalibration": False}
    write_json(run / "locked_plan.json", plan)
    # 复用不可变前次快照，逐文件哈希校验；记录来源而不复制数十份数据。
    inventory = json.loads((SOURCE_RUN / "input_manifest.json").read_text(encoding="utf-8"))
    for item in inventory:
        if sha(SOURCE_RUN / item["frozen"]) != item["sha256"]:
            raise ValueError("输入快照变化")
    provenance = {str(p): sha(p) for root in (SOURCE_RUN, OPTUNA_RUN) for folder in ("predictions", "models", "optuna")
                  for p in (root / folder).rglob("*") if p.is_file() and p.suffix in (".json", ".parquet", ".joblib", ".txt")}
    write_json(run / "source_hashes.json", provenance)
    production = json.loads((SOURCE_RUN / "production_before.json").read_text(encoding="utf-8"))
    write_json(run / "production_before.json", production)
    (run / "source").mkdir()
    for name in (Path(__file__).name, "test_sector_candidate20_rolling_research.py"):
        shutil.copy2(Path(__file__).with_name(name), run / "source" / name)
    write_json(run / "environment.json", {"python": os.sys.version,
        "packages": {n: importlib.metadata.version(n) for n in ("numpy", "pandas", "scikit-learn", "lightgbm", "mlflow")}})
    mlflow.set_tracking_uri(TRACKING)
    client = MlflowClient()
    exp = client.get_experiment_by_name(EXPERIMENT)
    exp_id = exp.experiment_id if exp else client.create_experiment(EXPERIMENT, artifact_location=(DATA / "models/mlflow_artifacts/candidate20_v1").as_uri())
    mlflow.set_experiment(experiment_id=exp_id)
    with mlflow.start_run(run_name=f"candidate20_layers_rolling_{run.name}") as parent:
        status = {"status": "running", "run_dir": str(run), "parent_run_id": parent.info.run_id,
                  "experiment_id": exp_id, "production_replaced": False}
        write_json(run / "run_manifest.json", status)
        print(json.dumps(status, ensure_ascii=False), flush=True)
        mlflow.set_tags({"role": "candidate20_layer_and_rolling_research", "test_previously_viewed": "true", "point_in_time_eligible": "false", "automatic_promotion": "false"})
        mlflow.log_params({"workers": args.workers, "threads": args.threads, "candidate_count": 20,
            "locked_plan_sha256": sha(run / "locked_plan.json"), "local_output": str(run),
            "source_same_method_parent": "6380b24c826c4d0a9db9059ca08a1617", "source_optuna_parent": "95ef998ab53e4d5888cc98e543f107d0"})
        mlflow.log_artifacts(str(run / "source"), "source")
        for p in ("locked_plan.json", "source_hashes.json", "environment.json", "production_before.json"):
            mlflow.log_artifact(str(run / p))
        try:
            panels = Panels()
            with threadpool_limits(limits=args.threads):
                score_variant(panels, panels.predictions("core_blend"), "same_method", run / "control")
                run_twenty(run, panels, choices, args.workers, args.threads)
                run_ablation(run, panels)
                run_rolling(run, panels, args.workers, args.threads)
            if any(sha(p) != h for p, h in production.items()):
                raise ValueError("生产模型变化")
            if any(sha(p) != h for p, h in provenance.items()):
                raise ValueError("研究输入快照变化")
            children = client.search_runs([exp_id], filter_string=f"tags.`mlflow.parentRunId` = '{parent.info.run_id}'", max_results=1000)
            if len(children) != 50 or any(c.info.status != "FINISHED" for c in children):
                raise ValueError("预期 20 候选 + 11 消融 + 19 滚动子运行全部完成")
            status.update(status="complete", candidate_count=20, ablation_count=11, rolling_count=19,
                          child_runs=50, production_hashes_unchanged=True, source_hashes_unchanged=True)
            write_json(run / "run_manifest.json", status)
            for p in ("candidate20_metrics.csv", "ablation_metrics.csv", "rolling_metrics.csv", "run_manifest.json"):
                mlflow.log_artifact(str(run / p))
            mlflow.log_artifacts(str(run / "rolling/models"), "rolling_models")
            mlflow.log_artifacts(str(run / "rolling/base_models"), "rolling_base_models")
            mlflow.log_artifacts(str(run / "rolling/technical_models"), "rolling_technical_models")
            mlflow.log_artifact(str(run / "rolling/inner_selections.json"))
            print("COMPLETE " + json.dumps(status, ensure_ascii=False), flush=True)
        except BaseException as exc:
            status.update(status="failed", error=str(exc))
            write_json(run / "run_manifest.json", status)
            mlflow.log_artifact(str(run / "run_manifest.json"))
            raise


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workers", type=int, default=3)
    parser.add_argument("--threads", type=int, default=4)
    args = parser.parse_args()
    if args.workers < 1 or args.threads < 1:
        parser.error("workers/threads 必须为正数")
    main(args)


