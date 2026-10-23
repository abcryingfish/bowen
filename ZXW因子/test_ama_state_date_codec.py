"""Regression checks for durable AMA timestamps across pandas resolutions."""
import importlib.util
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

SPEC = importlib.util.spec_from_file_location("ama_codec_test_module", Path(__file__).parent / "纯技术面因子" / "AMA.py")
ama = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(ama)


@pytest.mark.parametrize("unit", ["ns", "us"])
def test_roundtrip_writes_explicit_nanoseconds(unit):
    dates = pd.date_range("2026-09-01", periods=20, freq="B").as_unit(unit)
    raw = ama._encode_datetime_array(dates)
    assert np.array_equal(np.frombuffer(raw, dtype=np.int64), dates.as_unit("ns").asi8)
    pd.testing.assert_index_equal(ama._decode_datetime_array(raw, last_dt=dates[-1]), dates.as_unit("ns"))


@pytest.mark.parametrize("unit", ["ns", "us"])
def test_legacy_unit_requires_matching_last_date(unit):
    dates = pd.date_range("2026-09-01", periods=20, freq="B").as_unit(unit)
    raw = np.ascontiguousarray(dates.asi8, dtype=np.int64).tobytes()
    pd.testing.assert_index_equal(ama._decode_datetime_array(memoryview(raw), last_dt=dates[-1]).as_unit("ns"), dates.as_unit("ns"))
    with pytest.raises((ValueError, OverflowError)):
        ama._decode_datetime_array(raw, last_dt="2026-10-08")


def test_empty_dates():
    assert ama._decode_datetime_array(ama._encode_datetime_array(pd.DatetimeIndex([]))).empty


def test_legacy_cache_incremental_matches_continuous_calculation(tmp_path):
    dates = pd.bdate_range("2025-01-01", periods=180).as_unit("us")
    values = 100 + np.arange(len(dates)) * 0.08 + 3 * np.sin(np.arange(len(dates)) / 7)
    close = pd.DataFrame({"000001.SZ": values}, index=dates)
    incremental = tmp_path / "incremental.parquet"
    continuous = tmp_path / "continuous.parquet"
    ama.build_ama_factor_matrices_with_state(close.iloc[:150], state_cache_path=incremental, state_only=True)
    ama.commit_ama_state_cache(incremental)
    frame = pd.read_parquet(incremental)
    for i, row in frame.iterrows():
        legacy = ama._decode_datetime_array(row.tail_dates_bytes, last_dt=row.last_dt).as_unit("us")
        frame.at[i, "tail_dates_bytes"] = np.ascontiguousarray(legacy.asi8, dtype=np.int64).tobytes()
    frame.to_parquet(incremental, index=False)
    loaded = ama.load_ama_state_cache(incremental)
    assert len(loaded["000001.SZ"]["tail_dates"]) == ama.AMA_STATE_TAIL_ROWS
    ama.build_ama_factor_matrices_with_state(close.iloc[130:], state_cache_path=incremental, state_only=True)
    ama.commit_ama_state_cache(incremental)
    ama.build_ama_factor_matrices_with_state(close, state_cache_path=continuous, state_only=True)
    ama.commit_ama_state_cache(continuous)
    got = ama.load_ama_state_cache(incremental)["000001.SZ"]
    wanted = ama.load_ama_state_cache(continuous)["000001.SZ"]
    assert got["last_dt"] == wanted["last_dt"] == dates[-1]
    pd.testing.assert_index_equal(got["tail_dates"], wanted["tail_dates"])
    np.testing.assert_allclose(got["close_tail"], wanted["close_tail"], rtol=0, atol=0)
    np.testing.assert_allclose(got["ama_tail"], wanted["ama_tail"], rtol=1e-12, atol=1e-12)
