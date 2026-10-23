"""Optuna 选参时间资格、保守选择和配对评价回归。"""
from pathlib import Path
import sys

import numpy as np
import optuna
import pandas as pd
import pytest

sys.path.append(str(Path(__file__).resolve().parent))
import sector_optuna_prediction_research as research
import sector_production_retrain_mlflow as original


@pytest.mark.parametrize("bars", [43, 45, 60])
@pytest.mark.parametrize("year", [None, 2019, 2020])
def test_selection_labels_mature_before_first_downstream_oof(bars, year):
    dates = pd.bdate_range("2016-01-01", "2026-09-14")
    folds = research.selection_splits(dates, bars, ridge_year=year)
    boundary = pd.Timestamp("2019-01-01" if year is None else f"{year+1}-01-01")
    for fold in folds:
        assert (dates[(dates > fold["train_end"]) & (dates < fold["validation_start"])]).size == bars
        assert (dates[(dates > fold["validation_end"]) & (dates < boundary)]).size >= bars
        assert fold["train_end"] < fold["validation_start"] <= fold["validation_end"] < boundary


def fake_study(ics):
    study = optuna.create_study(direction="maximize")
    for i, values in enumerate(ics):
        study.add_trial(optuna.trial.create_trial(params={"alpha": float(i+1)},
            distributions={"alpha": optuna.distributions.FloatDistribution(1., 100.)},
            value=research.selection_score(values), user_attrs={"fold_ics": values}))
    return study


def test_reject_trial_with_one_deteriorating_fold_even_if_mean_better():
    study = fake_study([[.10, .10], [.08, .30], [.11, .12]])
    assert research.choose_trial(study)["trial"] == 2


def test_keep_original_when_gain_too_small():
    study = fake_study([[.10, .10], [.1005, .1005]])
    assert research.choose_trial(study)["trial"] == 0


def test_daily_ic_equivalent_to_previous_metrics():
    rng = np.random.default_rng(9)
    frame = pd.DataFrame({"time": np.repeat(pd.bdate_range("2020-01-01", periods=4), 30),
                          "target": rng.normal(size=120), "pred_target": rng.normal(size=120)})
    assert research.daily_ics(frame, "target").mean() == pytest.approx(original.regression_metrics(frame, "target", "pred_target")["rank_ic"])


def test_bootstrap_zero_difference_has_zero_interval():
    result = research.block_bootstrap(np.zeros(300), repeats=200)
    assert result["ci95_lower"] == result["ci95_upper"] == result["mean_delta_ic"] == 0


def test_untuned_hyperparams_preserved():
    assert research.make_lgb(42, 4).get_params() == original.make_lgb(42, 4).get_params()
    plan = research.search_plan(24)
    assert plan["historical_test_start"] == "2023-01-01"
    assert plan["test_used_for_selection"] is False
