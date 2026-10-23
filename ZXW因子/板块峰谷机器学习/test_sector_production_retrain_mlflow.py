"""训练契约回归：主键、隔离窗口、原超参数和概率语义。"""
import numpy as np
import pandas as pd
import pytest
import sys
from pathlib import Path

sys.path.append(str(Path(__file__).resolve().parent))

import sector_production_retrain_mlflow as retrain
import sector_technical_subgroup_model as technical
import sector_core_group_model as core
import sector_market_state_group_model as market
import sector_state_probability_output as probability


def test_alignment_shuffled_missing_duplicate_and_null():
    base = pd.DataFrame({"htsc_code": ["881001.THS", "885001.THS"], "time": pd.to_datetime(["2026-01-01"] * 2)})
    source = base.assign(value=[11, 22]).iloc[::-1]
    assert retrain.align(base, source).value.tolist() == [11, 22]
    with pytest.raises(ValueError):
        retrain.align(base, source.iloc[:1])
    with pytest.raises(ValueError):
        retrain.align(base, pd.concat([source.iloc[:1]] * 2))
    with pytest.raises(ValueError):
        retrain.normalise(base.assign(htsc_code=[None, "885001.THS"]))
    with pytest.raises(ValueError):
        retrain.normalise(base.assign(time=["NaT", "2026-01-01"]))
    with pytest.raises(ValueError):
        retrain.normalise(base.assign(sector_family=["881", "881"]))
    with pytest.raises(ValueError):
        retrain.align(base.assign(sector_family=["881", "885"]), source.assign(sector_family="881"))


@pytest.mark.parametrize("bars", [43, 45, 60])
def test_purge_exactly_excludes_last_bars(bars):
    dates = pd.bdate_range("2016-01-01", "2023-02-01")
    end = retrain.purge_end(dates, "2023-01-01", bars)
    assert len(dates[(dates > end) & (dates < "2023-01-01")]) == bars
    assert end == technical.purge_train_end(dates, pd.Timestamp("2023-01-01"), bars)


def test_original_hyperparameters_and_seed_formulas():
    for original in (technical, core, market):
        assert original.build_model(42, 2).get_params() == retrain.make_lgb(42, 2).get_params()
    assert retrain.lgb_seed("technical_subgroups_v1", 2, 3, 2021) == 20260819 + 2000 + 30 + 2
    assert retrain.lgb_seed("core_groups_v1", 2, 3, 2021) == 20260820 + 2000 + 30 + 2021
    assert retrain.lgb_seed("market_state_group_v1", 0, 3, 2021) == 20260820 + 30 + 2021
    assert retrain.lgb_seed("technical_subgroups_v1", 2, 3) == 20260819 + 2000 + 3


def test_daily_ic_matches_original_with_constant_and_small_cross_sections():
    rng = np.random.default_rng(7)
    values = pd.DataFrame({"time": np.repeat(pd.date_range("2020-01-01", periods=4), [30, 30, 30, 10]),
                           "actual": rng.normal(size=100), "prediction": rng.normal(size=100)})
    values.loc[:29, "prediction"] = 1
    values.loc[30, "actual"] = np.nan
    expected, days = technical.daily_rank_ic(values, "actual", "prediction")
    actual = retrain.regression_metrics(values, "actual", "prediction")
    assert actual["rank_ic"] == pytest.approx(expected, abs=1e-12)
    assert actual["ic_days"] == days


def test_probability_quadrants_and_features_match_original():
    p = pd.Series([.1, .8, .9, .1, .4, np.nan])
    v = pd.Series([.9, .1, .9, .4, .1, .3])
    pd.testing.assert_series_equal(retrain.classify(pd.DataFrame({"peak": p, "valley": v})), probability.classify_quadrant(p, v))


def test_historical_missing_oof_is_not_filled(tmp_path):
    base = pd.DataFrame({"htsc_code": ["881001.THS"] * 3,
                         "time": pd.to_datetime(["2019-01-02", "2020-01-02", "2021-01-04"]),
                         "sector_family": ["881"] * 3})
    for t in retrain.TARGETS:
        base[t] = 1.
        base[f"pred_{t}"] = [np.nan, .2, .3]
    retrain.save_predictions(tmp_path, "technical", {"oof": base})
    matrix, features = retrain.ranked_matrix(tmp_path, ["technical"], "oof")
    assert matrix.loc[0, features[next(iter(retrain.TARGETS))]].isna().all()


def test_mature_tail_excluded_even_when_targets_finite():
    dates = pd.bdate_range("2025-01-01", periods=120)
    end = retrain.purge_end(dates, dates[-1] + pd.Timedelta(days=1), 60)
    assert (dates > end).sum() == 60


def test_mlflow_ridge_and_probability_native_reload(tmp_path):
    """使用临时 Tracking 验证真实记录函数和 pyfunc 概率输出契约。"""
    import joblib
    import mlflow
    from sklearn.linear_model import LogisticRegression, Ridge
    from sklearn.pipeline import Pipeline
    from sklearn.preprocessing import PolynomialFeatures

    rng = np.random.default_rng(1)
    x = pd.DataFrame(rng.normal(size=(100, 4)), columns=["peak", "valley", "direction", "level"])
    models = [Ridge(alpha=1000.).fit(x, x.peak * .3),
              Pipeline([("poly", PolynomialFeatures(degree=2, include_bias=False)),
                        ("logit", LogisticRegression(max_iter=1000, random_state=42))]).fit(x, np.tile(retrain.STATES, 20))]
    old_uri = mlflow.get_tracking_uri()
    try:
        mlflow.set_tracking_uri("sqlite:///" + (tmp_path / "tracking.db").as_posix())
        experiment = mlflow.create_experiment("synthetic_tracking_verification", artifact_location=(tmp_path / "artifacts").as_uri())
        with mlflow.start_run(experiment_id=experiment):
            ids = {}
            for i, model in enumerate(models):
                folder = tmp_path / f"model_{i}"
                folder.mkdir()
                x.iloc[:10].to_parquet(folder / "input_example.parquet", index=False)
                path = folder / "native.joblib"
                joblib.dump({"model": model}, path)
                record = {"group": f"synthetic_{i}", "target": "synthetic", "kind": "synthetic",
                          "algorithm": "Ridge" if i == 0 else "PolynomialLogistic", "features": list(x),
                          "path": str(path), "detail_dir": str(folder), "params": {"alpha": 1000} if i == 0 else {"C": 1},
                          "train_start": "2020-01-01", "train_end": "2020-01-31", "train_rows": 100,
                          "mature_test_end": "2023-01-31", "purge_bars": 43, "sha256": retrain.sha(path),
                          "folds": [], "test_metrics": {}, "fit_duration_seconds": 0.0}
                retrain.record_mlflow([record], tmp_path, ids)
                loaded = mlflow.pyfunc.load_model(record["mlflow_model_uri"])
                expected = model.predict(x) if i == 0 else model.predict_proba(x)
                np.testing.assert_allclose(loaded.predict(x), expected, atol=1e-12)
            assert len(ids) == 2
    finally:
        mlflow.set_tracking_uri(old_uri)
