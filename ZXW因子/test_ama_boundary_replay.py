"""AMA轨道统计必须只由当前20根残差决定，冷算与缓存续算精确一致。"""
import importlib.util
from pathlib import Path
import sys

import numpy as np
import pandas as pd
import pytest

SPEC = importlib.util.spec_from_file_location("ama_boundary_test_module", Path(__file__).parent / "纯技术面因子/AMA.py")
ama = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = ama
SPEC.loader.exec_module(ama)


@pytest.mark.parametrize("offset", [0.0, 100.0, 1e9])
def test_every_window_matches_independent_sample_variance(offset):
    values = np.random.default_rng(41).normal(0, 0.01, (240, 3)) + offset
    values[50:52, 1] = np.nan
    values[90, 2] = np.inf
    actual = ama._fixed_window_sample_std(values, 20)
    assert np.isnan(actual[:19]).all()
    for end in range(19, len(values)):
        for col in range(3):
            window = values[end - 19:end + 1, col]
            if not np.isfinite(window).all():
                assert np.isnan(actual[end, col])
            else:
                # 平移后的独立numpy标准差避免大偏移的均值舍入。
                expected = np.std(window - window[0], ddof=1)
                np.testing.assert_allclose(actual[end, col], expected, rtol=5e-15, atol=0)


def test_window_is_independent_of_prefix_and_column_batch():
    values = np.random.default_rng(6).normal(size=(600, 4))
    values[:300] *= 1e8
    values[300:] *= 1e-5
    full = ama._fixed_window_sample_std(values, 20)
    for start in [301, 367, 580]:
        tail = ama._fixed_window_sample_std(values[start:], 20)
        np.testing.assert_array_equal(tail[19:], full[start + 19:])
    for col in range(4):
        single = ama._fixed_window_sample_std(values[:, col:col + 1], 20)
        np.testing.assert_array_equal(single[:, 0], full[:, col])


def test_constant_and_short_windows_keep_missing_warmup():
    result = ama._fixed_window_sample_std(np.full((40, 2), 3.25), 20)
    assert np.isnan(result[:19]).all()
    assert (result[19:] == 0).all()
    assert np.isnan(ama._fixed_window_sample_std(np.ones((15, 1)), 20)).all()


def test_cold_same_day_and_incremental_band_values_are_exact(tmp_path):
    x = np.arange(420)
    close = pd.DataFrame({"511820.SH": 100 + 0.001 * np.sin(x / 8) + 0.00001 * x},
                         index=pd.bdate_range("2024-01-01", periods=len(x)))
    cold = ama.build_ama_factor_matrices_with_state(close, state_cache_path=tmp_path / "cold.parquet")
    same_path, previous_path = tmp_path / "same.parquet", tmp_path / "previous.parquet"
    for path, frame in [(same_path, close), (previous_path, close.iloc[:-1])]:
        ama.build_ama_factor_matrices_with_state(frame, state_cache_path=path, state_only=True)
        ama.commit_ama_state_cache(path)
    same = ama.build_ama_factor_matrices_with_state(close.iloc[-20:], state_cache_path=same_path)
    advanced = ama.build_ama_factor_matrices_with_state(close.iloc[-21:], state_cache_path=previous_path)
    for field in ["upper_breakthrough", "lower_breakdown"]:
        assert cold[field].iloc[-1, 0] == same[field].iloc[-1, 0] == advanced[field].iloc[-1, 0]
