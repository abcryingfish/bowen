"""强底全段/分段的门槛、NULL和五根真实K线续算等价。"""
from pathlib import Path
import importlib.util
import sys

import numpy as np
import pandas as pd
import pytest

sys.path.append(str(Path(__file__).resolve().parent))
spec = importlib.util.spec_from_file_location("tdx_incremental_test", Path(__file__).with_name("通达信强底信号.py"))
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


@pytest.mark.parametrize("split", [1, 4, 249, 250, 251, 270])
def test_incremental_matches_continuous_at_250_bar_gate(split):
    rng = np.random.default_rng(54)
    dates = pd.bdate_range("2025-01-01", periods=290)
    c = pd.DataFrame(10., index=dates, columns=["A", "B", "C"])
    c.iloc[16, 1] = np.nan  # 有真实位置但必要字段未知，维持原计数语义。
    deps = {key: pd.DataFrame(rng.choice([0., 1., np.nan], size=c.shape), index=dates, columns=c.columns)
            for key in ("mac_total", "kline_bottom", "r_condition", "ma_class_zxw", "concentration_total_score", "chip_peak_score")}
    def compute(start, end, initial=None, final=None):
        frame = c.iloc[start:end]
        return module.build_tdx_bottom_alert_bundle(frame, frame, frame, frame, frame,
            precomputed_factors={key: part.iloc[start:end] for key, part in deps.items()},
            state_initial=initial, state_final=final)["factor_dfs"]
    expected = compute(0, len(c))
    state = {}
    before = compute(0, split, final=state)
    after = compute(split, len(c), initial=state)
    for key in expected:
        pd.testing.assert_frame_equal(pd.concat([before[key], after[key]]), expected[key], check_exact=True)


def test_inconsistent_independent_counts_are_rejected():
    c = pd.DataFrame({"A": [10.]})
    deps = {key: c for key in ("mac_total", "kline_bottom", "r_condition", "ma_class_zxw", "concentration_total_score", "chip_peak_score")}
    with pytest.raises(ValueError, match="计数不一致"):
        module.build_tdx_bottom_alert_bundle(c, c, c, c, c, precomputed_factors=deps,
            state_initial={"tdx_bar_count": {"A": {"bar_count": 251}},
                           "tdx_five_day_level6": {"A": {"bar_count": 250, "prior": [1.]}}})


def test_empty_real_bar_input_does_not_advance_state():
    frame=pd.DataFrame(index=pd.DatetimeIndex([]),columns=["A"],dtype=float)
    deps={key:frame for key in ("mac_total","kline_bottom","r_condition","ma_class_zxw","concentration_total_score","chip_peak_score")}
    final={}
    output=module.build_tdx_bottom_alert_bundle(frame,frame,frame,frame,frame,
        precomputed_factors=deps,state_initial={"tdx_bar_count":{"A":{"bar_count":250}}},state_final=final)
    assert all(part.empty for part in output["factor_dfs"].values())
    assert final=={}
