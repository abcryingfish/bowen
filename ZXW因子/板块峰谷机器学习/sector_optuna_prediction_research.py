"""Optuna 预测能力研究；从重训入口复制，独立候选、时间隔离、禁止自动发布。"""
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
EXPERIMENT = "sector_peak_valley_optuna_prediction_v1"
TRACKING = "sqlite:///D:/database/sector_peak_valley_ml/models/mlflow.db"
SOURCE_RUN = DATA / "retraining/20260917_155739"
TUNED_GROUPS = ("constituent_breadth", "leader_diffusion", "market_state_conditioned")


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


def train_info(frame, mask, end):
    values = frame.loc[mask]
    if len(values) < 1000:
        raise ValueError(f"有效训练样本不足: {len(values)}")
    return {"train_rows": len(values), "train_codes": values.htsc_code.nunique(),
            "train_dates": values.time.nunique(), "train_start": str(values.time.min().date()),
            "train_end": str(values.time.max().date()), "purged_boundary_end": str(end.date())}


def pred_path(run, group, sample):
    return Path(run) / "predictions" / f"{group}_{sample}.parquet"


def save_predictions(run, group, frames):
    for sample, frame in frames.items():
        path = pred_path(run, group, sample)
        path.parent.mkdir(parents=True, exist_ok=True)
        frame.to_parquet(path, index=False, compression="zstd")


def train_base(task):
    """工作进程只训练和落盘；SQLite 仅由主进程写入。"""
    started = time.monotonic()
    run, group, kind, gi, features, threads = task
    run = Path(run)
    source = run / "inputs" / ("technical_subgroups_v1" if kind == "technical_subgroups_v1" else "factor_groups_v1") / f"{group}.parquet"
    frame = normalise(pd.read_parquet(source))
    target = normalise(pd.read_parquet(run / "inputs/targets.parquet"))
    target = align(frame, target)
    for t in TARGETS:
        frame[t] = pd.to_numeric(target[t], errors="raise").to_numpy()
    if features is None:
        features = [c for c in frame if c not in {*KEYS, FAMILY, *TARGETS}]
    if any(any(token in f.lower() for token in ("future_", "delta_peak", "delta_valley", "ex_post", "target_complete")) for f in features):
        raise ValueError(f"疑似标签特征泄露: {group}")
    frame[features] = frame[features].apply(pd.to_numeric, errors="raise")
    if np.isinf(frame[features].to_numpy(dtype=float)).any():
        raise ValueError(f"{group} 输入包含无穷值；不能悄悄改变原训练缺失处理")
    dates = pd.DatetimeIndex(frame.time.unique()).sort_values()
    base_columns = [*KEYS, FAMILY, *TARGETS]
    oof_mask = frame.time.dt.year.isin((2019, 2020, 2021, 2022))
    test_mask = frame.time.ge(TEST_START)
    frames = {"oof": frame.loc[oof_mask, base_columns].copy(),
              "test": frame.loc[test_mask, base_columns].copy(),
              "baseline": frame.loc[test_mask, base_columns].copy()}
    model_dir = run / "models" / kind
    original_dir = run / "baseline_models" / kind
    if kind != "market_state_group_v1":
        model_dir /= group
        original_dir /= group
    model_dir.mkdir(parents=True, exist_ok=True)
    records = []
    selections = json.loads((run / "selected_lgbm.json").read_text(encoding="utf-8"))
    with threadpool_limits(limits=threads):
        for ti, (t, bars) in enumerate(TARGETS.items(), 1):
            model_start = time.monotonic()
            pred = f"pred_{t}"
            frames["oof"][pred] = np.nan
            folder = model_dir / t
            folder.mkdir(exist_ok=True)
            folds = []
            for year in (2019, 2020, 2021, 2022):
                valid = frame.time.dt.year.eq(year)
                boundary = frame.loc[valid, "time"].min()
                end = purge_end(dates, boundary, bars)
                train = frame.time.between(TRAIN_START, end) & np.isfinite(frame[t])
                info = train_info(frame, train, end)
                seed = lgb_seed(kind, gi, ti, year)
                model = make_lgb(seed, threads)
                model.set_params(**selections[f"{group}/{t}"]["params"])
                model.fit(frame.loc[train, features], frame.loc[train, t])
                prediction = model.predict(frame.loc[valid, features])
                # 同一已排序 frame 的原索引，不跨文件按位置对齐。
                frames["oof"].loc[frame.index[valid], pred] = prediction
                model.booster_.save_model(str(folder / f"fold_{year}.txt"))
                metrics = regression_metrics(frames["oof"], t, pred, frames["oof"].time.dt.year.eq(year))
                folds.append({**info, "year": year, "seed": seed, "validation_start": str(boundary.date()),
                              "validation_end": str(frame.loc[valid, "time"].max().date()), "metrics": metrics})
            end = purge_end(dates, TEST_START, bars)
            train = frame.time.between(TRAIN_START, end) & np.isfinite(frame[t])
            info = train_info(frame, train, end)
            model = make_lgb(lgb_seed(kind, gi, ti), threads)
            model.set_params(**selections[f"{group}/{t}"]["params"])
            model.fit(frame.loc[train, features], frame.loc[train, t])
            final_path = model_dir / f"{t}.txt"
            model.booster_.save_model(str(final_path))
            frames["test"][pred] = model.predict(frame.loc[test_mask, features])
            original = lgb.Booster(model_file=str(original_dir / f"{t}.txt"))
            if original.feature_name() != features:
                raise ValueError(f"原生产模型特征顺序不一致: {group}/{t}")
            frames["baseline"][pred] = original.predict(frame.loc[test_mask, features], num_threads=threads)
            example = frame.loc[test_mask, features].iloc[:32]
            example.to_parquet(folder / "input_example.parquet", index=False)
            pd.DataFrame({"feature": features, "gain": model.booster_.feature_importance("gain"),
                          "split": model.booster_.feature_importance("split")}).to_csv(folder / "feature_importance.csv", index=False, encoding="utf-8-sig")
            mature_end = purge_end(dates, dates[-1] + pd.Timedelta(days=1), bars)
            metrics = regression_metrics(frames["test"], t, pred, frames["test"].time.le(mature_end))
            record = {"group": group, "kind": kind, "target": t, "algorithm": "LightGBM",
                      "path": str(final_path), "detail_dir": str(folder), "features": features,
                      "feature_dtypes": {f: str(frame[f].dtype) for f in features},
                      "null_counts": frame[features].isna().sum().to_dict(), "params": model.get_params(),
                      "purge_bars": bars, **info, "folds": folds, "test_metrics": metrics,
                      "mature_test_end": str(mature_end.date()), "input_sha256": sha(source),
                      "sha256": sha(final_path), "fit_duration_seconds": time.monotonic() - model_start}
            record["hyperparameter_selection"] = selections[f"{group}/{t}"]
            write_json(folder / "training_record.json", record)
            records.append(record)
            print(f"[训练] {group}/{t} 完成 (OOF 4 + final 1)", flush=True)
    save_predictions(run, group, frames)
    write_json(run / "records" / f"{group}.json", records)
    print(f"[组完成] {group} {time.monotonic() - started:.1f}s", flush=True)
    return records


def ranked_matrix(run, groups, sample):
    base = None
    score_columns = {}
    feature_map = {t: [] for t in TARGETS}
    for group in groups:
        values = normalise(pd.read_parquet(pred_path(run, group, sample)))
        if base is None:
            base = values[[*KEYS, FAMILY, *TARGETS]].copy()
        values = align(base, values)
        for t in TARGETS:
            column = f"score_{group}_{t}"
            score_columns[column] = values[f"pred_{t}"].groupby(values.time).rank(method="average", pct=True)
            feature_map[t].append(column)
    if base is None:
        raise ValueError("没有组预测输入")
    return pd.concat([base, pd.DataFrame(score_columns)], axis=1), feature_map


def train_ridge(run, name, groups, kind, years, policy=None):
    oof, feature_map = ranked_matrix(run, groups, "oof")
    test, _ = ranked_matrix(run, groups, "test")
    baseline, _ = ranked_matrix(run, groups, "baseline")
    frames = {sample: frame[[*KEYS, FAMILY, *TARGETS]].copy()
              for sample, frame in (("oof", oof), ("test", test), ("baseline", baseline))}
    dates = pd.DatetimeIndex(oof.time.unique()).sort_values()
    all_dates = dates.union(pd.DatetimeIndex(test.time.unique())).sort_values()
    records = []
    selections = json.loads((Path(run) / f"selected_ridge_{name}.json").read_text(encoding="utf-8"))
    model_dir = Path(run) / "models" / kind
    model_dir.mkdir(parents=True, exist_ok=True)
    for t, bars in TARGETS.items():
        started = time.monotonic()
        features = feature_map[t] if policy is None else [f"score_{g}_{t}" for g in policy[t]]
        folder = model_dir / t
        folder.mkdir(exist_ok=True)
        pred = f"pred_{t}"
        frames["oof"][pred] = np.nan
        folds = []
        for year in years:
            valid = oof.time.dt.year.eq(year)
            boundary = oof.loc[valid, "time"].min()
            end = purge_end(dates, boundary, bars)
            train = oof.time.le(end) & np.isfinite(oof[t]) & oof[features].notna().all(axis=1)
            info = train_info(oof, train, end)
            model = Ridge(alpha=float(selections[t]["alpha"]))
            model.fit(oof.loc[train, features], oof.loc[train, t])
            frames["oof"].loc[valid, pred] = model.predict(oof.loc[valid, features])
            joblib.dump({"model": model, "features": features}, folder / f"fold_{year}.joblib")
            folds.append({**info, "year": year, "validation_start": str(boundary.date()),
                          "validation_end": str(oof.loc[valid, "time"].max().date()),
                          "metrics": regression_metrics(frames["oof"], t, pred, valid)})
        end = purge_end(dates, TEST_START, bars)
        train = oof.time.le(end) & np.isfinite(oof[t]) & oof[features].notna().all(axis=1)
        info = train_info(oof, train, end)
        model = Ridge(alpha=float(selections[t]["alpha"]))
        model.fit(oof.loc[train, features], oof.loc[train, t])
        frames["test"][pred] = model.predict(test[features])
        path = model_dir / f"{t}.joblib"
        joblib.dump({"model": model, "features": features, "target": t,
                     "input_transform": "daily_cross_sectional_percentile_rank",
                     "purge_bars": bars, "final_train_end": str(end.date())}, path)
        old = joblib.load(Path(run) / "baseline_models" / kind / f"{t}.joblib")
        if old["features"] != features:
            raise ValueError(f"原 Ridge 特征顺序不一致 {name}/{t}")
        frames["baseline"][pred] = old["model"].predict(baseline[features])
        test[features].iloc[:32].to_parquet(folder / "input_example.parquet", index=False)
        pd.DataFrame({"feature": features, "coefficient": model.coef_}).to_csv(folder / "coefficients.csv", index=False, encoding="utf-8-sig")
        mature = purge_end(all_dates, all_dates[-1] + pd.Timedelta(days=1), bars)
        record = {"group": name, "kind": kind, "target": t, "algorithm": "Ridge", "path": str(path),
                  "detail_dir": str(folder), "features": features, "params": model.get_params(),
                  "feature_dtypes": {f: str(test[f].dtype) for f in features},
                  "purge_bars": bars, **info, "folds": folds, "intercept": float(model.intercept_),
                  "test_metrics": regression_metrics(frames["test"], t, pred, test.time.le(mature)),
                  "mature_test_end": str(mature.date()), "sha256": sha(path),
                  "upstream_groups": list(groups if policy is None else policy[t]),
                  "upstream_oof_sha256": {g: sha(pred_path(run, g, "oof")) for g in groups},
                  "fit_duration_seconds": time.monotonic() - started}
        record["hyperparameter_selection"] = selections[t]
        write_json(folder / "training_record.json", record)
        records.append(record)
        print(f"[Ridge] {name}/{t} 完成", flush=True)
    save_predictions(run, name, frames)
    write_json(Path(run) / "records" / f"{name}.json", records)
    return records


def probability_features(frame, horizon, prefix="pred_"):
    ranks = frame[[f"{prefix}delta_{s}_{horizon}" for s in ("peak", "valley")]].groupby(frame.time).rank(method="average", pct=True)
    ranks.columns = ["peak", "valley"]
    ranks["direction"] = ranks.valley - ranks.peak
    ranks["level"] = (ranks.peak + ranks.valley) / 2 - 0.5
    return ranks


def classify(ranks):
    p, v = ranks.peak, ranks.valley
    result = pd.Series(pd.NA, index=ranks.index, dtype="string")
    valid = p.notna() & v.notna()
    result.loc[valid & p.le(.5) & v.gt(.5)] = STATES[0]
    result.loc[valid & p.gt(.5) & v.le(.5)] = STATES[1]
    result.loc[valid & p.gt(.5) & v.gt(.5)] = STATES[2]
    result.loc[valid & p.le(.5) & v.le(.5)] = STATES[4]
    result.loc[valid & p.le(.5) & v.le(.5) & v.gt(p)] = STATES[3]
    return result


def ordered_probabilities(model, features):
    classes = list(model.classes_)
    if set(classes) != set(STATES):
        raise ValueError("概率模型缺少五类状态")
    p = model.predict_proba(features)[:, [classes.index(s) for s in STATES]]
    if not np.isfinite(p).all() or np.any(p < 0) or np.any(p > 1) or np.max(np.abs(p.sum(axis=1) - 1)) > 1e-10:
        raise ValueError("概率验收失败")
    return p


def probability_metrics(actual, probabilities):
    indices = pd.Index(STATES).get_indexer(actual)
    if (indices < 0).any():
        raise ValueError("状态标签为空或未知")
    onehot = np.eye(5)[indices]
    return {"rows": len(actual), "log_loss": float(-np.log(np.clip(probabilities[np.arange(len(actual)), indices], 1e-15, 1)).mean()),
            "brier_multiclass": float(np.square(probabilities - onehot).sum(axis=1).mean()),
            "accuracy": float(np.mean(probabilities.argmax(axis=1) == indices))}


def train_probability(run):
    oof = normalise(pd.read_parquet(pred_path(run, "core_blend", "oof")))
    test = normalise(pd.read_parquet(pred_path(run, "core_blend", "test")))
    baseline = align(test, normalise(pd.read_parquet(pred_path(run, "core_blend", "baseline"))))
    dates = pd.DatetimeIndex(oof.time.unique()).sort_values()
    all_dates = dates.union(pd.DatetimeIndex(test.time.unique())).sort_values()
    outputs = {s: test[[*KEYS, FAMILY]].copy() for s in ("test", "baseline")}
    records, comparison = [], []
    kind = "state_probability_v2_5class"
    for h in HORIZONS:
        started = time.monotonic()
        bars = TARGETS[f"delta_peak_{h}"]
        features = probability_features(oof, h)
        actual = classify(probability_features(oof, h, ""))
        end = purge_end(dates, TEST_START, bars)
        valid = oof.time.dt.year.isin((2021, 2022)) & oof.time.le(end) & actual.notna() & features.notna().all(axis=1)
        info = train_info(oof, valid, end)
        if actual.loc[valid].nunique() != 5:
            raise ValueError("训练缺少五类状态")
        model = Pipeline([("poly", PolynomialFeatures(degree=2, include_bias=False)),
                          ("logit", LogisticRegression(C=1.0, max_iter=1000, random_state=42))])
        model.fit(features.loc[valid], actual.loc[valid])
        if model.named_steps["logit"].n_iter_.max() >= 1000:
            raise ValueError("Logistic 未收敛")
        folder = Path(run) / "models" / kind / h
        folder.mkdir(parents=True, exist_ok=True)
        path = folder.parent / f"state_probability_{h}.joblib"
        joblib.dump({"model": model, "horizon": h, "train_end": str(end.date()),
                     "train_rows": info["train_rows"], "states": list(STATES)}, path)
        actual_test = classify(probability_features(test, h, ""))
        mature = purge_end(all_dates, all_dates[-1] + pd.Timedelta(days=1), bars)
        eligible = test.time.le(mature) & actual_test.notna()
        test_features = probability_features(test, h)
        test_features.iloc[:32].to_parquet(folder / "input_example.parquet", index=False)
        old = joblib.load(Path(run) / "baseline_models" / kind / f"state_probability_{h}.joblib")["model"]
        for sample, m, x in (("test", model, test_features), ("baseline", old, probability_features(baseline, h))):
            probs = ordered_probabilities(m, x)
            for i, state in enumerate(STATES):
                outputs[sample][f"{h}_{state}"] = probs[:, i]
            metrics = probability_metrics(actual_test[eligible], probs[eligible])
            comparison.append({"horizon": h, "sample": "candidate" if sample == "test" else sample,
                               "period": "2023+_mature", "mature_end": str(mature.date()), **metrics})
            for year in sorted(test.time.dt.year.unique()):
                mask = eligible & test.time.dt.year.eq(year)
                if mask.any():
                    comparison.append({"horizon": h, "sample": "candidate" if sample == "test" else sample,
                                       "period": str(year), "mature_end": str(mature.date()),
                                       **probability_metrics(actual_test[mask], probs[mask])})
        record = {"group": "probability", "kind": kind, "target": h, "algorithm": "PolynomialLogistic",
                  "path": str(path), "detail_dir": str(folder), "features": list(features),
                  "params": {k: v for k, v in model.get_params(deep=True).items() if k not in ("steps", "poly", "logit")},
                  "purge_bars": bars, **info, "folds": [], "classes": list(model.classes_),
                  "training_class_counts": actual[valid].value_counts().to_dict(),
                  "test_metrics": next(
                      {k: v for k, v in r.items() if k in ("rows", "log_loss", "brier_multiclass", "accuracy")}
                      for r in comparison if r["horizon"] == h and r["sample"] == "candidate" and r["period"] == "2023+_mature"),
                  "mature_test_end": str(mature.date()), "sha256": sha(path), "upstream_groups": ["core_blend"],
                  "upstream_oof_sha256": sha(pred_path(run, "core_blend", "oof")),
                  "fit_duration_seconds": time.monotonic() - started,
                  "calibration_oof_evaluation": "not_available: calibration fitted on top-level OOF; no further held-out calibration fold"}
        write_json(folder / "training_record.json", record)
        records.append(record)
        print(f"[概率] {h} 完成", flush=True)
    save_predictions(run, "probability", outputs)
    pd.DataFrame(comparison).to_csv(Path(run) / "probability_comparison.csv", index=False, encoding="utf-8-sig")
    write_json(Path(run) / "records/probability.json", records)
    return records


def record_mlflow(records, run, child_ids):
    import mlflow
    from mlflow.models import infer_signature
    from mlflow.tracking import MlflowClient
    versions = {name: importlib.metadata.version(name) for name in ("lightgbm", "scikit-learn", "pandas", "numpy", "mlflow", "cloudpickle")}
    for r in records:
        with mlflow.start_run(run_name=f'{r["group"]}/{r["target"]}', nested=True) as child:
            key = f'{r["group"]}/{r["target"]}'
            child_ids[key] = child.info.run_id
            mlflow.set_tags({"pipeline_stage": r["kind"], "algorithm": r["algorithm"], "candidate_only": "true",
                             "model_sha256": r["sha256"], "test_used_for_selection": "false",
                             "history_qualification": "fixed_membership_snapshot_not_point_in_time"})
            params = {**r["params"], "target": r["target"], "feature_count": len(r["features"]),
                      "purge_bars": r["purge_bars"], "train_start": r["train_start"], "train_end": r["train_end"],
                      "train_rows": r["train_rows"], "test_start": "2023-01-01", "mature_test_end": r["mature_test_end"],
                      "missing_handling": "LightGBM_native_NaN; Ridge_train_requires_all_inputs; no_imputation",
                      "rank_transform": "daily_cross_sectional_average_percentile" if r["algorithm"] != "LightGBM" else "none"}
            mlflow.log_params({k: str(v) if v is None or isinstance(v, (tuple, list, dict)) else v for k, v in params.items()})
            mlflow.log_metrics({f"test_{k}": float(v) for k, v in r["test_metrics"].items()})
            mlflow.log_metric("fit_duration_seconds", r["fit_duration_seconds"])
            for fold in r["folds"]:
                mlflow.log_metrics({f"oof_{k}": float(v) for k, v in fold["metrics"].items()}, step=fold["year"])
            if "upstream_groups" in r:
                upstream = {k: v for k, v in child_ids.items() if k.split("/")[0] in r["upstream_groups"]
                            and (k.endswith("/" + r["target"]) or r["group"] == "probability")}
                mlflow.log_dict(upstream, "upstream_runs.json")
            example = pd.read_parquet(Path(r["detail_dir"]) / "input_example.parquet")
            if r["algorithm"] == "LightGBM":
                model = lgb.Booster(model_file=r["path"])
                expected = model.predict(example, num_threads=2)
                logged = mlflow.lightgbm.log_model(model, name="model", input_example=example,
                          signature=infer_signature(example, expected), pip_requirements=[f"{k}=={v}" for k, v in versions.items()])
                loaded = mlflow.lightgbm.load_model(logged.model_uri)
                actual = loaded.predict(example, num_threads=2)
            else:
                model = joblib.load(r["path"])["model"]
                proba = r["algorithm"] == "PolynomialLogistic"
                expected = model.predict_proba(example) if proba else model.predict(example)
                logged = mlflow.sklearn.log_model(model, name="model", input_example=example,
                          signature=infer_signature(example, expected), serialization_format="cloudpickle",
                          pyfunc_predict_fn="predict_proba" if proba else "predict",
                          pip_requirements=[f"{k}=={v}" for k, v in versions.items()])
                loaded = mlflow.sklearn.load_model(logged.model_uri)
                actual = loaded.predict_proba(example) if proba else loaded.predict(example)
            error = float(np.max(np.abs(np.asarray(expected) - np.asarray(actual))))
            if error > 1e-10:
                raise ValueError(f"MLflow 重载不一致 {key}: {error}")
            mlflow.log_metric("model_reload_max_abs_error", error)
            mlflow.log_artifact(r["path"], "native")
            mlflow.log_artifacts(r["detail_dir"], "training")
            mlflow.set_tag("model_uri", logged.model_uri)
            r["mlflow_run_id"] = child.info.run_id
            r["mlflow_model_uri"] = logged.model_uri
            write_json(Path(run) / "tracking" / f'{r["group"]}_{r["target"]}.json', r)
        print(f"[MLflow] {key}", flush=True)
    write_json(Path(run) / "child_run_ids.json", child_ids)


def model_files():
    kinds = ("technical_subgroups_v1", "core_groups_v1", "market_state_group_v1", "technical_group_v1", "core_blend_oof_selected_v3", "state_probability_v2_5class")
    return [p for kind in kinds for p in (DATA / "models" / kind).rglob("*") if p.is_file() and p.suffix in (".txt", ".joblib")]








def search_plan(trials):
    """开始前固化，不允许看见测试结果后再改变搜索规则。"""
    return {
        "source_run": str(SOURCE_RUN), "lgbm_groups": list(TUNED_GROUPS),
        "targets": TARGETS, "lgbm_trials_per_study": trials, "ridge_trials_per_study": 32,
        "lgbm_selection_years": [2017, 2018], "lgbm_selection_available_before": "2019-01-01",
        "technical_ridge_selection_year": 2019, "top_ridge_selection_year": 2020,
        "oof_report_only_years": [2021, 2022], "historical_test_start": "2023-01-01",
        "objective": "mean(fold_daily_rank_ic) - 0.15 * std(fold_daily_rank_ic, ddof=0)",
        "choose_candidate_if": "objective > default + 0.001 and each_fold_ic >= default_fold_ic - 0.005",
        "selection_fallback": "original_parameters", "test_used_for_selection": False,
        "ranking": "daily_average_percentile", "sampler": "TPESampler(seed=20260917, n_startup_trials=8)",
        "pruner": "NopPruner", "early_stopping": False,
        "lgbm_space": {"n_estimators": [120, 180, 300], "learning_rate": [0.02, 0.08, "log"],
                       "num_leaves": [15, 31, 63], "max_depth": [5, 7, 9],
                       "min_child_samples": [100, 800, "log"], "reg_lambda": [0.1, 20.0, "log"],
                       "colsample_bytree": [0.65, 1.0]},
        "ridge_space": {"alpha": [1.0, 100000.0, "log"]},
        "membership_limitation": "fixed_2026-08-14_snapshot_backfilled_not_point_in_time",
        "historical_test_limitation": "previously_inspected_not_pristine_holdout",
        "automatic_promotion": False,
    }


def selection_splits(dates, bars, *, ridge_year=None):
    """选参标签必须在下一层首次 OOF 之前成熟，包括选参验证集的尾部。"""
    if ridge_year is None:
        available_before = pd.Timestamp("2019-01-01")
        boundaries = [(pd.Timestamp(f"{year}-01-01"), pd.Timestamp(f"{year + 1}-01-01")) for year in (2017, 2018)]
    else:
        available_before = pd.Timestamp(f"{ridge_year + 1}-01-01")
        boundaries = [(pd.Timestamp(f"{ridge_year}-06-01"), pd.Timestamp(f"{ridge_year}-08-01")),
                      (pd.Timestamp(f"{ridge_year}-08-01"), available_before)]
    mature_end = purge_end(dates, available_before, bars)
    result = []
    for begin, stop in boundaries:
        valid_dates = dates[(dates >= begin) & (dates < stop) & (dates <= mature_end)]
        if len(valid_dates) < 10:
            raise ValueError("选参验证窗口过短")
        end = purge_end(dates, valid_dates[0], bars)
        result.append({"train_end": end, "validation_start": pd.Timestamp(valid_dates[0]),
                       "validation_end": pd.Timestamp(valid_dates[-1]), "available_before": available_before})
    return result


def selection_score(ics):
    if len(ics) != 2 or not np.isfinite(ics).all():
        raise ValueError("选参必须有两个有效 IC 折")
    return float(np.mean(ics) - .15 * np.std(ics))


def choose_trial(study):
    baseline = study.trials[0]
    if baseline.state != optuna.trial.TrialState.COMPLETE:
        raise ValueError("原参数对照未完成")
    default_ics = np.asarray(baseline.user_attrs["fold_ics"])
    accepted = [t for t in study.trials if t.state == optuna.trial.TrialState.COMPLETE
                and t.value > baseline.value + .001
                and np.all(np.asarray(t.user_attrs["fold_ics"]) >= default_ics - .005)]
    selected = max(accepted, key=lambda t: (t.value, -t.number)) if accepted else baseline
    return {"trial": selected.number, "params": selected.params, "objective": selected.value,
            "baseline_objective": baseline.value, "objective_gain": selected.value - baseline.value,
            "fold_ics": selected.user_attrs["fold_ics"], "baseline_fold_ics": baseline.user_attrs["fold_ics"],
            "accepted": selected.number != 0, "study_name": study.study_name,
            "selection_rule": "gain_gt_0.001_each_fold_degradation_le_0.005"}


def trial_records(study):
    return [{"number": t.number, "state": t.state.name, "value": t.value, "params": t.params,
             "user_attrs": t.user_attrs,
             "duration_seconds": None if t.duration is None else t.duration.total_seconds()}
            for t in study.trials]


def tune_lgb_group(task):
    run, group, threads, trials = task
    run = Path(run)
    optuna.logging.set_verbosity(optuna.logging.WARNING)
    frame = normalise(pd.read_parquet(run / "inputs/factor_groups_v1" / f"{group}.parquet"))
    target = align(frame, normalise(pd.read_parquet(run / "inputs/targets.parquet")))
    features = [c for c in frame if c not in {*KEYS, FAMILY}]
    if any(any(s in f.lower() for s in ("future_", "delta_peak", "delta_valley", "ex_post", "target_complete")) for f in features):
        raise ValueError("选参特征中出现目标列")
    for t in TARGETS:
        frame[t] = target[t].to_numpy()
    dates = pd.DatetimeIndex(frame.time.unique()).sort_values()
    # 搜索进程随后只保留 2019 年前数据，测试/OOF 标签不能进入 objective。
    frame = frame.loc[frame.time.lt("2019-01-01")].copy()
    del target
    result = {}
    kind = "market_state_group_v1" if group == "market_state_conditioned" else "core_groups_v1"
    gi = 0 if group == "market_state_conditioned" else CORE.index(group) + 1
    study_path = run / "optuna" / f"{group}.db"
    study_path.parent.mkdir(exist_ok=True)
    with threadpool_limits(limits=threads):
        for ti, (t, bars) in enumerate(TARGETS.items(), 1):
            splits = selection_splits(dates, bars)
            cached = []
            for split in splits:
                train = frame.time.between(TRAIN_START, split["train_end"]) & np.isfinite(frame[t])
                valid = frame.time.between(split["validation_start"], split["validation_end"]) & np.isfinite(frame[t])
                info = train_info(frame, train, split["train_end"])
                x_train, y_train = frame.loc[train, features], frame.loc[train, t]
                x_valid = frame.loc[valid, features]
                if np.isinf(x_train.to_numpy(dtype=float)).any() or np.isinf(x_valid.to_numpy(dtype=float)).any():
                    raise ValueError("LGBM 搜索输入含无穷值")
                cached.append((x_train, y_train, x_valid, frame.loc[valid, ["time", t]].copy(),
                               {**info, **{k: str(v.date()) for k, v in split.items()}}))
            study = optuna.create_study(direction="maximize", study_name=f"{group}__{t}",
                storage="sqlite:///" + study_path.as_posix(),
                sampler=optuna.samplers.TPESampler(seed=20260917, n_startup_trials=8),
                pruner=optuna.pruners.NopPruner())
            defaults = {k: make_lgb(42, threads).get_params()[k] for k in search_plan(trials)["lgbm_space"]}
            study.enqueue_trial(defaults)

            def objective(trial):
                params = {
                    "n_estimators": trial.suggest_categorical("n_estimators", [120, 180, 300]),
                    "learning_rate": trial.suggest_float("learning_rate", .02, .08, log=True),
                    "num_leaves": trial.suggest_categorical("num_leaves", [15, 31, 63]),
                    "max_depth": trial.suggest_categorical("max_depth", [5, 7, 9]),
                    "min_child_samples": trial.suggest_int("min_child_samples", 100, 800, log=True),
                    "reg_lambda": trial.suggest_float("reg_lambda", .1, 20., log=True),
                    "colsample_bytree": trial.suggest_float("colsample_bytree", .65, 1.),
                }
                ics, fold_details = [], []
                for fold, (xt, yt, xv, metric_frame, info) in enumerate(cached):
                    seed = lgb_seed(kind, gi, ti, 2017 + fold)
                    model = make_lgb(seed, threads).set_params(**params)
                    model.fit(xt, yt)
                    evaluated = metric_frame.assign(prediction=model.predict(xv))
                    metrics = regression_metrics(evaluated, t, "prediction")
                    ics.append(metrics["rank_ic"])
                    fold_details.append({**info, "seed": seed, "metrics": metrics})
                trial.set_user_attr("fold_ics", ics)
                trial.set_user_attr("fold_details", fold_details)
                return selection_score(ics)

            study.optimize(objective, n_trials=trials, gc_after_trial=True)
            selected = choose_trial(study)
            selected["selected_before"] = "2019-01-01"
            result[f"{group}/{t}"] = selected
            write_json(run / "optuna" / f"{group}__{t}.json", {"selected": selected, "trials": trial_records(study)})
            print(f"[Optuna LGBM] {group}/{t}: trial {selected['trial']}, objective gain={selected['objective_gain']:.6f}", flush=True)
    return result


def tune_ridge(run, name, groups, year, policy=None):
    frame, feature_map = ranked_matrix(run, groups, "oof")
    dates = pd.DatetimeIndex(frame.time.unique()).sort_values()
    frame = frame.loc[frame.time.dt.year.eq(year)].copy()
    # Ridge 搜索只读取指定早期 OOF 年，不用 2021/2022 或 2023+ 结果。
    path = Path(run) / "optuna" / f"ridge_{name}.db"
    selections = {}
    for t, bars in TARGETS.items():
        features = feature_map[t] if policy is None else [f"score_{g}_{t}" for g in policy[t]]
        splits = selection_splits(dates, bars, ridge_year=year)
        cached = []
        for split in splits:
            valid_features = frame[features].notna().all(axis=1) & np.isfinite(frame[t])
            train = frame.time.le(split["train_end"]) & valid_features
            valid = frame.time.between(split["validation_start"], split["validation_end"]) & valid_features
            info = train_info(frame, train, split["train_end"])
            cached.append((frame.loc[train, features], frame.loc[train, t], frame.loc[valid, features],
                           frame.loc[valid, ["time", t]].copy(),
                           {**info, **{k: str(v.date()) for k, v in split.items()}}))
        study = optuna.create_study(direction="maximize", study_name=f"ridge_{name}__{t}",
            storage="sqlite:///" + path.as_posix(), sampler=optuna.samplers.TPESampler(seed=20260917, n_startup_trials=8),
            pruner=optuna.pruners.NopPruner())
        study.enqueue_trial({"alpha": 1000.0})

        def objective(trial):
            alpha = trial.suggest_float("alpha", 1., 100000., log=True)
            ics, details = [], []
            for xt, yt, xv, metric_frame, info in cached:
                model = Ridge(alpha=alpha).fit(xt, yt)
                metrics = regression_metrics(metric_frame.assign(prediction=model.predict(xv)), t, "prediction")
                ics.append(metrics["rank_ic"])
                details.append({**info, "metrics": metrics})
            trial.set_user_attr("fold_ics", ics)
            trial.set_user_attr("fold_details", details)
            return selection_score(ics)

        study.optimize(objective, n_trials=32)
        selected = choose_trial(study)
        selected.update(alpha=float(selected["params"]["alpha"]), selected_before=f"{year+1}-01-01")
        selections[t] = selected
        write_json(Path(run) / "optuna" / f"ridge_{name}__{t}.json", {"selected": selected, "trials": trial_records(study)})
        print(f"[Optuna Ridge] {name}/{t}: alpha={selected['alpha']:.3f}, gain={selected['objective_gain']:.6f}", flush=True)
    write_json(Path(run) / f"selected_ridge_{name}.json", selections)
    return selections


def prepare_research(run, plan):
    source_status = json.loads((SOURCE_RUN / "run_manifest.json").read_text(encoding="utf-8"))
    if source_status["status"] != "complete":
        raise ValueError("前次重训未完成")
    inventory = json.loads((SOURCE_RUN / "input_manifest.json").read_text(encoding="utf-8"))
    for entry in inventory:
        frozen = SOURCE_RUN / entry["frozen"]
        if sha(frozen) != entry["sha256"]:
            raise ValueError(f"前次冻结文件变化: {frozen}")
    run.mkdir(parents=True, exist_ok=False)
    write_json(run / "locked_search_plan.json", plan)
    for folder in ("inputs", "provenance", "baseline_models", "models", "predictions"):
        shutil.copytree(SOURCE_RUN / folder, run / folder)
    (run / "source").mkdir()
    for p in Path(__file__).parent.glob("*.py"):
        shutil.copy2(p, run / "source" / p.name)
    for name in ("input_manifest.json", "environment.json", "production_before.json"):
        shutil.copy2(SOURCE_RUN / name, run / name)
    write_json(run / "execution_environment.json", {
        "python": os.sys.version, "packages": {n: importlib.metadata.version(n) for n in
        ("optuna", "mlflow", "lightgbm", "scikit-learn", "numpy", "pandas", "scipy", "joblib")},
        "git_head": subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True, check=True).stdout.strip(),
        "git_status": subprocess.run(["git", "status", "--porcelain"], cwd=ROOT, capture_output=True, check=True).stdout.decode("utf-8", errors="replace"),
        "source_sha256": {p.name: sha(p) for p in (run / "source").glob("*.py")},
    })
    reused = {k: v for k, v in json.loads((SOURCE_RUN / "child_run_ids.json").read_text(encoding="utf-8")).items()
              if k.split("/")[0] not in {*TUNED_GROUPS, "technical", "core_blend", "probability"}}
    if len(reused) != 120:
        raise ValueError("预期复用 120 个未调参 LGBM 模型")
    write_json(run / "reused_upstream_runs.json", reused)
    return reused


def log_study_results(run, filenames=None):
    """主进程串行写 MLflow；每个 study 一个子 Run，每个 trial 记录独立 JSON 和指标 step。"""
    import mlflow
    paths = sorted((Path(run) / "optuna").glob("*.json")) if filenames is None else filenames
    for path in paths:
        payload = json.loads(path.read_text(encoding="utf-8"))
        selected = payload["selected"]
        with mlflow.start_run(run_name=f"search/{path.stem}", nested=True):
            mlflow.set_tags({"role": "optuna_search", "selected_before": selected["selected_before"],
                             "test_used_for_selection": "false"})
            mlflow.log_params({"study": path.stem, "trials": len(payload["trials"]),
                               "selected_trial": selected["trial"], **{f"selected_{k}": v for k, v in selected["params"].items()}})
            mlflow.log_metrics({"selected_objective": selected["objective"], "default_objective": selected["baseline_objective"],
                                "objective_gain": selected["objective_gain"]})
            for trial in payload["trials"]:
                if trial["value"] is not None:
                    mlflow.log_metric("trial_objective", trial["value"], step=trial["number"])
                    for fold, ic in enumerate(trial["user_attrs"]["fold_ics"], 1):
                        mlflow.log_metric(f"trial_fold_{fold}_ic", ic, step=trial["number"])
            mlflow.log_artifact(str(path), "trials")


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


def research_comparison(run):
    """参数已锁定后一次性评价；本函数不返回给 Optuna objective。"""
    summaries, daily_rows = [], []
    for sample in ("oof", "test"):
        candidate = normalise(pd.read_parquet(pred_path(run, "core_blend", sample)))
        control = align(candidate, normalise(pd.read_parquet(pred_path(SOURCE_RUN, "core_blend", sample))))
        variants = {"optuna": candidate, "same_method": control}
        if sample == "test":
            variants["production"] = align(candidate, normalise(pd.read_parquet(pred_path(run, "core_blend", "baseline"))))
        dates = pd.DatetimeIndex(candidate.time.unique()).sort_values()
        for t, bars in TARGETS.items():
            cutoff = purge_end(dates, TEST_START if sample == "oof" else dates[-1] + pd.Timedelta(days=1), bars)
            # OOF 总报告也裁掉 2022 尾部，保证属于 2023 前已经成熟的研究观测。
            for variant, frame in variants.items():
                eligible = frame.time.le(cutoff)
                if sample == "oof":
                    eligible &= frame.time.dt.year.isin((2021, 2022))
                for period in ("all", *sorted(frame.loc[eligible, "time"].dt.year.unique())):
                    mask = eligible if period == "all" else eligible & frame.time.dt.year.eq(period)
                    metrics = regression_metrics(frame, t, f"pred_{t}", mask)
                    summaries.append({"sample": sample, "variant": variant, "period": str(period), "target": t,
                                      "mature_end": str(cutoff.date()), **metrics})
                series = daily_ics(frame.loc[eligible], t)
                daily_rows.extend({"sample": sample, "variant": variant, "target": t, "time": str(date.date()), "ic": float(ic)}
                                  for date, ic in series.items())
    summary = pd.DataFrame(summaries)
    summary.to_csv(Path(run) / "optuna_ic_comparison.csv", index=False, encoding="utf-8-sig")
    daily = pd.DataFrame(daily_rows)
    daily.to_parquet(Path(run) / "daily_ic_comparison.parquet", index=False, compression="zstd")
    statistics = []
    for sample in ("oof", "test"):
        for control in (("same_method",) if sample == "oof" else ("same_method", "production")):
            part = daily[daily["sample"].eq(sample)]
            pivot = part.pivot(index=["time", "target"], columns="variant", values="ic").dropna(subset=["optuna", control])
            diff = (pivot.optuna - pivot[control]).unstack("target").reindex(columns=list(TARGETS)).dropna()
            statistics.append({"sample": sample, "control": control, "target": "six_target_daily_mean", **block_bootstrap(diff.mean(axis=1))})
            for t in TARGETS:
                statistics.append({"sample": sample, "control": control, "target": t, **block_bootstrap(diff[t])})
    write_json(Path(run) / "ic_block_bootstrap.json", statistics)
    # 概率同时与前次同方法重训比较，原生产基准已由 train_probability 计算。
    probability = pd.read_csv(Path(run) / "probability_comparison.csv")
    previous = pd.read_csv(SOURCE_RUN / "probability_comparison.csv")
    previous = previous.loc[previous["sample"].eq("candidate")].copy()
    previous["sample"] = "same_method"
    probability["sample"] = probability["sample"].replace({"candidate": "optuna", "baseline": "production"})
    pd.concat([probability, previous], ignore_index=True).to_csv(Path(run) / "optuna_probability_comparison.csv", index=False, encoding="utf-8-sig")
    return summary, statistics


def run_research(args):
    import mlflow
    from mlflow.tracking import MlflowClient
    optuna.logging.set_verbosity(optuna.logging.WARNING)
    run = DATA / "optuna_research" / datetime.now().strftime("%Y%m%d_%H%M%S")
    plan = search_plan(args.trials)
    child_ids = prepare_research(run, plan)
    mlflow.set_tracking_uri(TRACKING)
    client = MlflowClient()
    exp = client.get_experiment_by_name(EXPERIMENT)
    exp_id = exp.experiment_id if exp else client.create_experiment(EXPERIMENT, artifact_location=(DATA / "models/mlflow_artifacts/optuna_prediction_v1").as_uri())
    mlflow.set_experiment(experiment_id=exp_id)
    client.set_experiment_tag(exp_id, "mlflow.experimentKind", "custom_model_development")
    with mlflow.start_run(run_name=f"optuna_early_selection_{run.name}") as parent:
        status = {"run_dir": str(run), "parent_run_id": parent.info.run_id, "experiment_id": exp_id,
                  "status": "running", "production_replaced": False, "source_parent_run_id": "6380b24c826c4d0a9db9059ca08a1617"}
        write_json(run / "run_manifest.json", status)
        print(json.dumps(status, ensure_ascii=False), flush=True)
        mlflow.set_tags({"candidate_only": "true", "test_used_for_selection": "false", "point_in_time_eligible": "false",
                         "test_status": "historically_used_not_pristine_holdout", "manual_selection_provenance": "not_encoded"})
        mlflow.log_params({"lgbm_studies": 18, "lgbm_trials_per_study": args.trials, "ridge_studies": 12,
                           "ridge_trials_per_study": 32, "workers": args.workers, "threads": args.threads,
                           "search_plan_sha256": sha(run / "locked_search_plan.json"), "source_parent_run_id": status["source_parent_run_id"],
                           "local_candidate_dir": str(run), "input_manifest_sha256": sha(run / "input_manifest.json")})
        for p in ("locked_search_plan.json", "reused_upstream_runs.json", "input_manifest.json", "execution_environment.json"):
            mlflow.log_artifact(str(run / p))
        mlflow.log_artifacts(str(run / "source"), "source")
        mlflow.log_artifacts(str(run / "inputs"), "inputs")
        mlflow.log_artifacts(str(run / "provenance"), "data_provenance")
        try:
            selections = {}
            with ProcessPoolExecutor(max_workers=args.workers) as pool:
                futures = [pool.submit(tune_lgb_group, (str(run), g, args.threads, args.trials)) for g in TUNED_GROUPS]
                for future in as_completed(futures):
                    selections.update(future.result())
            write_json(run / "selected_lgbm.json", selections)
            log_study_results(run)
            tasks = [(str(run), g, "market_state_group_v1" if g == "market_state_conditioned" else "core_groups_v1",
                      0 if g == "market_state_conditioned" else CORE.index(g)+1, None, args.threads) for g in TUNED_GROUPS]
            with ProcessPoolExecutor(max_workers=args.workers) as pool:
                for future in as_completed([pool.submit(train_base, task) for task in tasks]):
                    record_mlflow(future.result(), run, child_ids)
            technical_groups = tuple(sorted(p.stem for p in (run / "inputs/technical_subgroups_v1").glob("*.parquet")))
            with threadpool_limits(limits=args.threads):
                tune_ridge(run, "technical", technical_groups, 2019)
                log_study_results(run, sorted((run / "optuna").glob("ridge_technical__*.json")))
                record_mlflow(train_ridge(run, "technical", technical_groups, "technical_group_v1", (2020, 2021, 2022)), run, child_ids)
                tune_ridge(run, "core_blend", GROUPS, 2020, POLICY)
                log_study_results(run, sorted((run / "optuna").glob("ridge_core_blend__*.json")))
                record_mlflow(train_ridge(run, "core_blend", GROUPS, "core_blend_oof_selected_v3", (2021, 2022), POLICY), run, child_ids)
                record_mlflow(train_probability(run), run, child_ids)
            summary, statistics = research_comparison(run)
            original = json.loads((run / "production_before.json").read_text(encoding="utf-8"))
            if {str(p): sha(p) for p in model_files()} != original:
                raise ValueError("生产模型哈希发生变化")
            children = client.search_runs([exp_id], filter_string=f"tags.`mlflow.parentRunId` = '{parent.info.run_id}'", max_results=1000)
            if len(children) != 63 or any(c.info.status != "FINISHED" for c in children):
                raise ValueError("预期 30 个 study 子 Run 和 33 个模型子 Run 全部完成")
            for _, row in summary.loc[summary.period.eq("all")].iterrows():
                mlflow.log_metric(f"{row['sample']}_{row.variant}_{row.target}_ic", row.rank_ic)
            for item in statistics:
                if item["target"] == "six_target_daily_mean":
                    prefix = f"{item['sample']}_vs_{item['control']}"
                    mlflow.log_metrics({f"{prefix}_{k}": item[k] for k in ("mean_delta_ic", "ci95_lower", "ci95_upper")})
            status.update(status="complete", final_pipeline_models=153, newly_trained_models=33, reused_models=120,
                          studies=30, trials=18 * args.trials + 12 * 32, child_runs=63, production_hashes_unchanged=True)
            write_json(run / "run_manifest.json", status)
            for p in ("run_manifest.json", "child_run_ids.json", "selected_lgbm.json", "selected_ridge_technical.json",
                      "selected_ridge_core_blend.json", "optuna_ic_comparison.csv", "optuna_probability_comparison.csv",
                      "daily_ic_comparison.parquet", "ic_block_bootstrap.json", "production_before.json"):
                mlflow.log_artifact(str(run / p))
            mlflow.log_artifacts(str(run / "optuna"), "optuna")
            mlflow.log_artifacts(str(run / "predictions"), "predictions")
            mlflow.log_artifacts(str(run / "models"), "complete_candidate_bundle")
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
    parser.add_argument("--trials", type=int, default=24)
    args = parser.parse_args()
    if args.workers < 1 or args.threads < 1 or args.trials < 2:
        parser.error("workers / threads 必须为正数，trials 至少 2")
    run_research(args)
