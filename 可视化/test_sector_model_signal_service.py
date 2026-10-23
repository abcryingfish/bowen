"""旧历史和新用途字段的 API 兼容性。"""

import importlib.util
from pathlib import Path

import pandas as pd

_SPEC = importlib.util.spec_from_file_location("sector_signal_service_under_test", Path(__file__).with_name("sector_model_signal_service.py"))
M = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(M)


def test_legacy_rows_are_not_assumed_out_of_sample(tmp_path):
    frame = pd.DataFrame({"time": pd.to_datetime(["2021-01-04"]), "htsc_code": ["881001.THS"]})
    path = tmp_path / "legacy.parquet"
    frame.to_parquet(path, index=False)
    row = M._records(M._read_frames([path], list(frame.columns)))[0]
    assert row["evaluation_eligible"] is False
    assert row["prediction_origin"] == "legacy_unverified"


def test_history_projection_preserves_qualification_fields(tmp_path):
    frame = pd.DataFrame({"time": pd.to_datetime(["2021-01-04"]), "prediction_origin": ["historical_reconstruction"],
                          "evaluation_eligible": [False], "evaluation_note": ["仅供展示"]})
    path = tmp_path / "new.parquet"
    frame.to_parquet(path, index=False)
    row = M._records(M._read_frames([path], ["time"]))[0]
    assert row["prediction_origin"] == "historical_reconstruction"
    assert row["evaluation_eligible"] is False
    assert row["evaluation_note"] == "仅供展示"
