"""筹码状态续算不能把已处理日期的结果变成零。"""
import importlib.util
import os
import sys
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parent
sys.path.append(str(ROOT))
import 筹码结构因子 as chip
ORIGINAL_LOAD = chip._load_chip_state_cache
ORIGINAL_SAVE = chip._save_chip_state_cache


@pytest.fixture
def case(monkeypatch):
    monkeypatch.setenv("ZXW_CHIP_STATE_CACHE", "1")
    monkeypatch.setenv("ZXW_CHIP_BUNDLE_CACHE", "0")
    monkeypatch.setenv("ZXW_CHIP_STATE_BOOTSTRAP_MAX_CELLS", "50000")
    n = 40
    dates = pd.bdate_range("2026-08-03", periods=n)
    c = 10 + np.sin(np.arange(n) / 3)
    frames = {name: pd.DataFrame({"600000.SH": arr}, index=dates) for name, arr in {
        "C": c, "H": c + .3, "L": c - .2, "V": np.full(n, 1e6), "T": np.full(n, 3.)}.items()}
    states, writes = {}, []
    monkeypatch.setattr(chip, "_load_chip_state_cache", lambda: states.copy())
    def save(new):
        writes.append(new.copy())
        states.update(new)
    monkeypatch.setattr(chip, "_save_chip_state_cache", save)
    def run(start=0, stop=None):
        return chip.build_chip_structure_factor_bundle(
            **{name: frame.iloc[start:stop] for name, frame in frames.items()}, parallel=False)["factor_dfs"]
    return frames, states, writes, run


def assert_frames_equal(left, right):
    assert left.keys() == right.keys()
    for key in left:
        pd.testing.assert_frame_equal(left[key], right[key], check_exact=False, atol=1e-10, rtol=1e-12)


def test_same_day_and_historical_replay_are_complete_and_read_only(case):
    _, states, writes, run = case
    first = run()
    count = len(writes)
    repeat = run()
    assert_frames_equal(first, repeat)
    old = run(stop=10)
    assert_frames_equal({key: frame.iloc[:10] for key, frame in first.items()}, old)
    assert len(writes) == count
    assert states["600000.SH"]["last_dt"] == first["cost_95pct"].index[-1]


def test_overlap_keeps_previous_four_days_and_advances_original_seed(case):
    _, states, writes, run = case
    full = run()
    expected_chip = states["600000.SH"]["chip"].copy()
    states.clear()
    run(stop=36)
    incremental = run()
    assert_frames_equal(full, incremental)
    np.testing.assert_allclose(states["600000.SH"]["chip"], expected_chip, rtol=0, atol=0)
    count = len(writes)
    assert_frames_equal(incremental, run())
    assert len(writes) == count


def test_legacy_state_restores_outputs_instead_of_returning_false_zeros(case):
    _, states, _, run = case
    full = run()
    states["600000.SH"].pop("result_tail")
    repeated = run()
    assert_frames_equal(full, repeated)
    assert not repeated["cost_95pct"].isna().any().any()


def test_legacy_state_last_day_does_not_reseed_from_short_window(case):
    _, states, writes, run = case
    full = run()
    states["600000.SH"].pop("result_tail")
    count = len(writes)
    repeated = run(start=30)
    assert_frames_equal({key: frame.iloc[-1:] for key, frame in full.items()},
                        {key: frame.iloc[-1:] for key, frame in repeated.items()})
    assert len(writes) == count


def test_legacy_replay_does_not_certify_unverified_history(case):
    _, states, _, run = case
    run(stop=36)
    states["600000.SH"].pop("result_tail")
    run(start=30)
    tail = states["600000.SH"]["result_tail"]
    assert tail.index.min() == tail.index[-5]


def test_one_new_day_preserves_existing_result_tail(case):
    frames, states, _, run = case
    run(stop=36)
    run(start=36, stop=37)
    assert len(states["600000.SH"]["result_tail"]) == 37
    assert states["600000.SH"]["result_tail"].index[0] == frames["C"].index[0]


def test_legacy_1199_tail_requires_verified_full_replay(case):
    frames, states, _, run = case
    n = 1300
    dates = pd.bdate_range("2020-01-02", periods=n)
    c = 10 + np.sin(np.arange(n) / 25)
    for key, values in {"C": c, "H": c + .3, "L": c - .2,
                        "V": np.full(n, 1e6), "T": np.full(n, 3.)}.items():
        frames[key] = pd.DataFrame({"600000.SH": values}, index=dates)
    full = run()
    assert len(states["600000.SH"]["abs_conc_tail"]) == 1200
    states["600000.SH"].pop("result_tail")
    states["600000.SH"]["abs_conc_tail"] = states["600000.SH"]["abs_conc_tail"][-1199:]
    with pytest.raises(ValueError, match="1199"):
        run(start=-10)
    replay = run()
    assert_frames_equal(full, replay)


def test_legacy_tail_restores_only_from_matching_previous_snapshot(tmp_path, monkeypatch):
    previous_day, day = pd.Timestamp("2026-11-12"), pd.Timestamp("2026-11-13")
    previous = np.arange(1199, dtype=float)
    current = np.arange(1, 1200, dtype=float)
    state = {"last_dt": day, "abs_conc_tail": current, "min_d": chip.CHOUMA_MIN_D,
             "ac": chip.CHOUMA_AC, "algorithm_version": chip.CHIP_STATE_ALGORITHM_VERSION}
    path = tmp_path / "chip_structure_latest_state_20261112.parquet"
    pd.DataFrame([{"htsc_code": "600000.SH", "last_dt": previous_day,
                   "abs_conc_tail_bytes": chip._encode_float_array(previous),
                   "min_d": state["min_d"], "ac": state["ac"],
                   "algorithm_version": state["algorithm_version"]}]).to_parquet(path, index=False)
    before = path.read_bytes()
    monkeypatch.setattr(chip, "CHIP_STATE_CACHE_PATH", str(tmp_path / "latest.parquet"))
    dates = pd.DatetimeIndex([previous_day, day])
    restored = chip._restore_legacy_concentration_tails({"600000.SH": state}, dates, ["600000.SH"])
    np.testing.assert_array_equal(restored["600000.SH"]["abs_conc_tail"], np.arange(1200))
    assert len(state["abs_conc_tail"]) == 1199
    current[10] += 1
    rejected = chip._restore_legacy_concentration_tails({"600000.SH": state}, dates, ["600000.SH"])
    assert len(rejected["600000.SH"]["abs_conc_tail"]) == 1199
    assert path.read_bytes() == before


def test_changed_history_is_rejected(case):
    frames, _, _, run = case
    run()
    frames["C"].iloc[-2, 0] += .1
    with pytest.raises(ValueError, match="历史输入已改变"):
        run()


def test_new_stock_does_not_reset_other_stocks_seed(case):
    frames, states, _, run = case
    run(stop=36)
    states["600000.SH"]["cum_high"] = 100.
    for frame in frames.values():
        frame["600001.SH"] = frame["600000.SH"]
    output = run()
    assert set(states) == {"600000.SH", "600001.SH"}
    assert states["600000.SH"]["cum_high"] == 100.
    assert states["600001.SH"]["cum_high"] < 20.
    assert output["absolute_concentration"].iloc[-1, 0] < output["absolute_concentration"].iloc[-1, 1]


def test_compacted_range_index_never_updates_date_state(case):
    frames, _, writes, _ = case
    compact = {key: frame.reset_index(drop=True) for key, frame in frames.items()}
    chip.build_chip_structure_factor_bundle(**compact, parallel=False)
    assert not writes


def test_state_disk_roundtrip_and_date_rollback_guard(tmp_path, case, monkeypatch):
    _, states, _, run = case
    run()
    # 真实序列化仅写入 pytest 临时目录，不以动态模块名污染 Numba 缓存。
    module = chip
    monkeypatch.setattr(module, "_load_chip_state_cache", ORIGINAL_LOAD)
    monkeypatch.setattr(module, "_save_chip_state_cache", ORIGINAL_SAVE)
    path = str(tmp_path / "state.parquet")
    module._save_chip_state_cache(states, path)
    loaded = module._load_chip_state_cache(path)
    pd.testing.assert_frame_equal(states["600000.SH"]["result_tail"], loaded["600000.SH"]["result_tail"], check_freq=False)
    original = Path(path).read_bytes()
    backward = {"600000.SH": dict(states["600000.SH"], last_dt=pd.Timestamp("2026-01-01"))}
    with pytest.raises(ValueError, match="倒退"):
        module._save_chip_state_cache(backward, path)
    assert Path(path).read_bytes() == original
