"""按原生产方法重训候选链路；冻结输入、逐层 OOF、MLflow 留痕，不发布模型。

训练公式复制自 sector_*_model / *_blend / state_probability_output，避免修改日更入口。
运行：项目 Python 本文件 --workers 3 --threads 4。只写独立 retraining 目录和 MLflow。
"""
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
EXPERIMENT = "sector_peak_valley_production_retrain_v1"
TRACKING = "sqlite:///D:/database/sector_peak_valley_ml/models/mlflow.db"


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
            model = Ridge(alpha=1000.0)
            model.fit(oof.loc[train, features], oof.loc[train, t])
            frames["oof"].loc[valid, pred] = model.predict(oof.loc[valid, features])
            joblib.dump({"model": model, "features": features}, folder / f"fold_{year}.joblib")
            folds.append({**info, "year": year, "validation_start": str(boundary.date()),
                          "validation_end": str(oof.loc[valid, "time"].max().date()),
                          "metrics": regression_metrics(frames["oof"], t, pred, valid)})
        end = purge_end(dates, TEST_START, bars)
        train = oof.time.le(end) & np.isfinite(oof[t]) & oof[features].notna().all(axis=1)
        info = train_info(oof, train, end)
        model = Ridge(alpha=1000.0)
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


def freeze(run):
    run.mkdir(parents=True, exist_ok=False)
    audit = ROOT / "outputs/sector_peak_valley_ml/stage_p_technical_subgroup_audit/factor_rank_ic_development.csv"
    files = [(p, Path("inputs/technical_subgroups_v1") / p.name) for p in sorted((DATA / "technical_subgroups_v1").glob("*.parquet"))]
    files += [(DATA / "factor_groups_v1" / f"{g}.parquet", Path("inputs/factor_groups_v1") / f"{g}.parquet") for g in (*CORE, "market_state_conditioned")]
    files += [(DATA / "targets_v1/v2_change_targets.parquet", Path("inputs/targets.parquet")), (audit, Path("inputs/feature_audit.csv"))]
    originals = model_files()
    files += [(p, Path("baseline_models") / p.relative_to(DATA / "models")) for p in originals]
    files += [(p, Path("source") / p.name) for p in Path(__file__).parent.glob("*.py")]
    files += [(p, Path("source") / p.name) for p in Path(__file__).parent.glob("*.json")]
    # 保留生成报告中的实际成分快照与复权契约；没有历史 PIT 成分时明确标记限制。
    report_dir = ROOT / "outputs/sector_peak_valley_ml/stage_l_factor_groups"
    for p in report_dir.glob("*manifest*.json"):
        files.append((p, Path("provenance") / p.name))
        manifest = json.loads(p.read_text(encoding="utf-8-sig"))
        snapshot = manifest.get("constituent_snapshot")
        if snapshot and Path(snapshot).is_file():
            files.append((Path(snapshot), Path("provenance") / Path(snapshot).name))
    inventory = []
    for source, relative in files:
        destination = run / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        before = sha(source)
        shutil.copy2(source, destination)
        if sha(destination) != before or sha(source) != before:
            raise ValueError(f"冻结期间文件发生改变: {source}")
        inventory.append({"source": str(source), "frozen": str(relative), "sha256": before, "bytes": destination.stat().st_size})
    write_json(run / "input_manifest.json", inventory)
    production_hashes = {str(p): sha(p) for p in originals}
    write_json(run / "production_before.json", production_hashes)
    git_head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True, check=True).stdout.strip()
    git_status = subprocess.run(["git", "status", "--porcelain"], cwd=ROOT, capture_output=True, check=True).stdout.decode("utf-8", errors="replace")
    write_json(run / "environment.json", {"git_head": git_head, "git_dirty": bool(git_status.strip()), "git_status": git_status,
               "python": os.sys.version, "packages": {n: importlib.metadata.version(n) for n in ("mlflow", "lightgbm", "scikit-learn", "pandas", "numpy", "pyarrow", "scipy", "joblib")}})
    return inventory, production_hashes


def compare_regression(run):
    candidate = normalise(pd.read_parquet(pred_path(run, "core_blend", "test")))
    baseline = align(candidate, normalise(pd.read_parquet(pred_path(run, "core_blend", "baseline"))))
    dates = pd.DatetimeIndex(candidate.time.unique()).sort_values()
    rows = []
    for t, bars in TARGETS.items():
        mature = purge_end(dates, dates[-1] + pd.Timedelta(days=1), bars)
        for sample, frame in (("candidate", candidate), ("baseline", baseline)):
            for period in ("2023+_mature", *sorted(candidate.time.dt.year.unique())):
                mask = frame.time.le(mature)
                if period != "2023+_mature":
                    mask &= frame.time.dt.year.eq(period)
                rows.append({"target": t, "sample": sample, "period": str(period),
                             "mature_end": str(mature.date()), **regression_metrics(frame, t, f"pred_{t}", mask)})
    pd.DataFrame(rows).to_csv(Path(run) / "regression_comparison.csv", index=False, encoding="utf-8-sig")


def run_training(args):
    import mlflow
    from mlflow.tracking import MlflowClient
    run = DATA / "retraining" / datetime.now().strftime("%Y%m%d_%H%M%S")
    inventory, production_hashes = freeze(run)
    audit = pd.read_csv(run / "inputs/feature_audit.csv", encoding="utf-8-sig")
    feature_map = {str(i): sorted(g.feature.astype(str).unique()) for i, g in audit.groupby("indicator", sort=True)}
    if len(feature_map) != 18:
        raise ValueError("正式技术子组必须为 18 个")
    mlflow.set_tracking_uri(TRACKING)
    client = MlflowClient()
    exp = client.get_experiment_by_name(EXPERIMENT)
    experiment_id = exp.experiment_id if exp else client.create_experiment(EXPERIMENT, artifact_location=(DATA / "models/mlflow_artifacts/production_retrain_v1").as_uri())
    mlflow.set_experiment(experiment_id=experiment_id)
    child_ids = {}
    with mlflow.start_run(run_name=f"production_same_method_{run.name}") as parent:
        status = {"run_dir": str(run), "experiment_id": experiment_id, "parent_run_id": parent.info.run_id,
                  "status": "running", "model_count": 153, "production_replaced": False}
        write_json(run / "run_manifest.json", status)
        print(json.dumps(status, ensure_ascii=False), flush=True)
        mlflow.set_tags({"pipeline": "production_delta_targets", "candidate_only": "true", "automatic_promotion": "false",
                         "membership_policy": "latest_snapshot_backfilled_to_history", "point_in_time_eligible": "false",
                         "manual_selection_provenance": "not_encoded", "test_status": "historically_used_not_pristine_holdout"})
        mlflow.log_params({"train_start": "2016-01-01", "test_start": "2023-01-01", "workers": args.workers,
                           "threads_per_worker": args.threads, "LGBM_final_count": 138, "Ridge_final_count": 12,
                           "probability_count": 3, "base_oof_years": "2019,2020,2021,2022",
                           "technical_ridge_oof_years": "2020,2021,2022", "top_ridge_oof_years": "2021,2022",
                           "probability_train_years": "2021,2022", "adjustment_policy": "no_event_multiplier_1; event_gap_error; stock_only_once",
                           "input_manifest_sha256": sha(run / "input_manifest.json"), "local_candidate_dir": str(run)})
        mlflow.log_artifact(str(run / "input_manifest.json"))
        mlflow.log_artifact(str(run / "environment.json"))
        mlflow.log_dict({t: list(g) for t, g in POLICY.items()}, "fixed_group_policy.json")
        mlflow.log_artifacts(str(run / "source"), "source")
        if (run / "provenance").exists():
            mlflow.log_artifacts(str(run / "provenance"), "data_provenance")
        # 真正的不可变输入副本，后续日更覆盖源文件仍可复现本次训练。
        mlflow.log_artifacts(str(run / "inputs"), "inputs")
        tasks = [(str(run), g, "technical_subgroups_v1", i, features, args.threads)
                 for i, (g, features) in enumerate(feature_map.items(), 1)]
        tasks += [(str(run), g, "core_groups_v1", i, None, args.threads) for i, g in enumerate(CORE, 1)]
        tasks += [(str(run), "market_state_conditioned", "market_state_group_v1", 0, None, args.threads)]
        try:
            with ProcessPoolExecutor(max_workers=args.workers) as pool:
                futures = [pool.submit(train_base, task) for task in tasks]
                for future in as_completed(futures):
                    record_mlflow(future.result(), run, child_ids)
            with threadpool_limits(limits=args.threads):
                records = train_ridge(run, "technical", tuple(feature_map), "technical_group_v1", (2020, 2021, 2022))
                record_mlflow(records, run, child_ids)
                records = train_ridge(run, "core_blend", GROUPS, "core_blend_oof_selected_v3", (2021, 2022), POLICY)
                record_mlflow(records, run, child_ids)
                records = train_probability(run)
                record_mlflow(records, run, child_ids)
            compare_regression(run)
            if {str(p): sha(p) for p in model_files()} != production_hashes:
                raise ValueError("生产模型在训练期间发生变化，需要重新核查基准")
            children = client.search_runs([experiment_id], filter_string=f"tags.`mlflow.parentRunId` = '{parent.info.run_id}'", max_results=1000)
            if len(children) != 153 or any(c.info.status != "FINISHED" for c in children):
                raise ValueError("MLflow 子运行数量/状态验收失败")
            status.update(status="complete", logged_models=len(children), production_hashes_unchanged=True)
            write_json(run / "run_manifest.json", status)
            for path in ("probability_comparison.csv", "regression_comparison.csv", "run_manifest.json", "child_run_ids.json", "production_before.json"):
                mlflow.log_artifact(str(run / path))
            mlflow.log_artifacts(str(run / "predictions"), "predictions")
            mlflow.log_artifacts(str(run / "baseline_models"), "baseline_models")
            mlflow.log_metric("validated_model_count", len(children))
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
        parser.error("workers / threads 必须为正数")
    run_training(args)
