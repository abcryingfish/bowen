"""每日推理的主键对齐与历史用途边界。"""

import importlib.util
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

_SPEC = importlib.util.spec_from_file_location("daily_signal_under_test", Path(__file__).with_name("sector_daily_signal.py"))
M = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(M)


def _rows():
    return pd.DataFrame({"htsc_code": ["881001.THS", "881002.THS", "881003.THS"],
                         "time": pd.to_datetime(["2026-09-14"] * 3),
                         "sector_family": ["881"] * 3, "x": [1., 3., 2.]})


def test_technical_predictions_are_invariant_to_input_order(monkeypatch):
    monkeypatch.setattr(M, "INDICATORS", ("ADX", "AMA"))
    monkeypatch.setattr(M, "TARGETS", ("delta_peak_5d",))
    inputs = {"ADX": _rows(), "AMA": _rows()}
    monkeypatch.setattr(M.pd, "read_parquet", lambda path: inputs[path.stem].copy())

    class Booster:
        def __init__(self, **kwargs): pass
        def feature_name(self): return ["x"]
        def predict(self, frame): return frame.x.to_numpy()

    class Combiner:
        def predict(self, frame): return frame.iloc[:, 0] + 2 * frame.iloc[:, 1]

    monkeypatch.setattr(M.lgb, "Booster", Booster)
    monkeypatch.setattr(M.joblib, "load", lambda path: {
        "features": ["score_ADX_delta_peak_5d", "score_AMA_delta_peak_5d"], "model": Combiner()})
    before = M.load_technical_scores(pd.Timestamp("2026-09-14"))
    inputs["AMA"] = inputs["AMA"].iloc[::-1].reset_index(drop=True)
    after = M.load_technical_scores(pd.Timestamp("2026-09-14"))
    pd.testing.assert_frame_equal(before, after)


@pytest.mark.parametrize("change", ["missing", "extra", "wrong_family", "duplicate", "null", "blank"])
def test_alignment_rejects_changed_universe(change):
    base = _rows()[M.KEYS]
    frame = _rows()
    if change == "missing": frame = frame.iloc[:-1]
    if change == "extra": frame.loc[3] = ["881004.THS", pd.Timestamp("2026-09-14"), "881", 4.]
    if change == "wrong_family": frame.loc[0, "sector_family"] = "885"
    if change == "duplicate": frame = pd.concat([frame, frame.iloc[:1]])
    if change == "null": frame.loc[0, "htsc_code"] = None
    if change == "blank": frame.loc[0, "htsc_code"] = " "
    with pytest.raises(ValueError): M.align_input_rows(base, frame, "test")


def test_top_layer_rejects_silent_inner_join_loss(monkeypatch):
    frame = _rows().drop(columns="x")
    for target in M.TARGETS: frame[f"pred_{target}"] = [1., 2., 3.]
    monkeypatch.setattr(M, "load_technical_scores", lambda date: frame)
    monkeypatch.setattr(M, "load_core_scores", lambda group, date: frame.iloc[:-1])
    with pytest.raises(ValueError, match="主键集合不一致"):
        M.build_continuous_scores(pd.Timestamp("2026-09-14"))


def test_development_date_is_rejected_before_inference(monkeypatch, tmp_path):
    monkeypatch.setattr(M, "build_continuous_scores", lambda date: pytest.fail("不得执行开发期最终模型推理"))
    with pytest.raises(ValueError, match="2023"):
        M.run_daily(asof_date="2021-01-04", output_path=tmp_path)
    assert not list(tmp_path.iterdir())


def test_history_migration_preserves_values_and_is_idempotent(tmp_path):
    path = tmp_path / M.PROBABILITY_HISTORY_DIRNAME / "year=2021/month=01/merged.parquet"
    path.parent.mkdir(parents=True)
    original = _rows().assign(time=pd.Timestamp("2021-01-04"), probability=[0.2, 0.3, 0.5])
    original.to_parquet(path, index=False)
    original = pd.read_parquet(path)
    result = M.annotate_existing_history(tmp_path)
    updated = pd.read_parquet(path)
    pd.testing.assert_frame_equal(updated[original.columns], original)
    assert not updated.evaluation_eligible.any()
    assert updated.prediction_origin.eq("historical_reconstruction").all()
    assert result["changed_files"] == 1
    assert M.annotate_existing_history(tmp_path)["changed_files"] == 0
    assert (tmp_path / "_history_usage_backup" / path.relative_to(tmp_path)).exists()


def test_partitionize_preserves_history_usage(tmp_path):
    frame = _rows()[M.KEYS]
    for horizon in M.HORIZONS:
        for state in M.STATES: frame[f"{horizon}_prob_{state}"] = 0.2
        frame[f"{horizon}_most_likely_state"] = "波谷看涨"
        frame[f"{horizon}_event_strength"] = 0.2
    frame = M.mark_history_usage(frame, "historical_reconstruction")
    frame.to_parquet(tmp_path / "sector_probability_history_15.parquet", index=False)
    M.partitionize_existing_history(tmp_path)
    result = pd.read_parquet(tmp_path / M.PROBABILITY_HISTORY_DIRNAME / "year=2026/month=09/merged.parquet")
    assert not result.evaluation_eligible.any()
    assert result.prediction_origin.eq("historical_reconstruction").all()
