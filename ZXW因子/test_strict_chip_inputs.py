"""筹码缺失输入不能伪装为零换手；状态和冷计算的资格必须一致。"""
import importlib
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.append(str(Path(__file__).resolve().parent))
chip = importlib.import_module("筹码结构因子")


def call(turnover, state=None, start="2026-01-05"):
    n = len(turnover)
    return chip._compute_chouma_cost_series_with_state(
        np.full(n, 10.2), np.full(n, 9.8), np.full(n, 10.), np.full(n, 1000.),
        np.asarray(turnover), chip._COST_PERCENTILES, pd.bdate_range(start, periods=n),
        state=state, min_d=.01, ac=1., use_volume=False)


def test_missing_turnover_poison_is_not_zero():
    actual, state, absolute = call([2., np.nan, 3.])
    expected, _, _ = call([2.])
    np.testing.assert_array_equal(actual[:, :1], expected)
    assert np.isnan(actual[:, 1:]).all()
    assert np.isnan(absolute[1:]).all()
    assert state["n_bins"] == 0 and state["invalid_since"] == "2026-01-06"
    later, _, _ = call([4.], state=state, start="2026-01-08")
    assert np.isnan(later).all()


def test_real_zero_turnover_remains_valid():
    values, state, _ = call([2., 0., 3.])
    assert np.isfinite(values).all()
    assert state["n_bins"] > 0


def test_turnover_empty_query_remains_missing_and_real_zero_is_preserved(tmp_path):
    folder=tmp_path/"year=2026/month=01"
    folder.mkdir(parents=True)
    dates=pd.bdate_range("2026-01-05",periods=2)
    pd.DataFrame({"time":dates,"htsc_code":["REAL","REAL"],"turnover_rate":[0.,2.]}).to_parquet(folder/"merged.parquet",index=False)
    absent=chip.load_turnover_wide(dates,pd.Index(["ABSENT"]),str(tmp_path))
    assert absent.isna().all().all()
    mixed=chip.load_turnover_wide(dates,pd.Index(["ABSENT","REAL"]),str(tmp_path))
    assert mixed.ABSENT.isna().all()
    np.testing.assert_array_equal(mixed.REAL,[0.,2.])


def test_relative_nan_semantics_match_accelerated_fallback_and_tail(monkeypatch):
    values=np.array([np.nan,np.nan,3.,3.,4.,2.,np.nan,5.])[:,None]
    accelerated=chip._tdx_relative_concentration(values)
    monkeypatch.setattr(chip,"_NUMBA_AVAILABLE",False)
    fallback=chip._tdx_relative_concentration(values)
    np.testing.assert_array_equal(fallback,accelerated)
    continued=chip._tdx_relative_concentration_with_tail(values[4:],[values[:4,0]])
    np.testing.assert_array_equal(continued,accelerated[4:])


def test_dual_input_replay_matches_independent_one_day_replay():
    n = 37
    dates = pd.bdate_range("2026-01-05", periods=n)
    close = 10 + np.sin(np.arange(n) / 4) * .6
    high, low = close + .21, close - .19
    volume = 1000 + np.arange(n) * 7.
    turnover = 2 + np.arange(n) * .03
    live_high, live_low, live_turnover = high.copy(), low.copy(), turnover.copy()
    live_high[5::5] *= .98
    live_low[5::5] *= .98
    live_turnover[3::3] += .3
    actual = chip._replay_chip_close_inputs(high, low, close, volume, turnover,
                                          live_high, live_low, live_turnover)
    state = None
    for i in range(n):
        if i:
            live, _, absolute = chip._compute_chouma_cost_series_with_state(
                live_high[i:i+1], live_low[i:i+1], close[i:i+1], volume[i:i+1],
                live_turnover[i:i+1], chip._COST_PERCENTILES, dates[i:i+1], state=state,
                min_d=chip.CHOUMA_MIN_D, ac=chip.CHOUMA_AC, use_volume=chip.CHOUMA_USE_VOLUME)
            np.testing.assert_allclose(actual[0][:, i], live[:, 0], atol=1e-12, rtol=0)
            np.testing.assert_allclose(actual[1][i], absolute[0], atol=1e-12, rtol=0)
        daily, state, absolute = chip._compute_chouma_cost_series_with_state(
            high[i:i+1], low[i:i+1], close[i:i+1], volume[i:i+1], turnover[i:i+1],
            chip._COST_PERCENTILES, dates[i:i+1], state=state,
            min_d=chip.CHOUMA_MIN_D, ac=chip.CHOUMA_AC, use_volume=chip.CHOUMA_USE_VOLUME)
        np.testing.assert_allclose(actual[2][:, i], daily[:, 0], atol=1e-12, rtol=0)
        np.testing.assert_allclose(actual[3][i], absolute[0], atol=1e-12, rtol=0)
    assert np.isnan(actual[0][:, 0]).all()
    np.testing.assert_allclose(actual[4], state["chip"], atol=1e-12, rtol=0)


def test_dual_input_missing_actual_poison_only_subsequent_observations():
    n = 6
    h, l, c, v, t = (np.full(n, value) for value in (10.2, 9.8, 10., 1000., 2.))
    actual_turnover = t.copy()
    actual_turnover[3] = np.nan
    result = chip._replay_chip_close_inputs(h, l, c, v, actual_turnover, h, l, t)
    assert np.isfinite(result[0][:, 3]).all()
    assert np.isnan(result[0][:, 4:]).all()
    assert result[9] == 3 and result[6] == 0


def test_first_complete_input_initializes_once_and_records_origin():
    values,state,absolute=call([np.nan,np.nan,2.,3.])
    expected,expected_state,expected_abs=call([2.,3.],start="2026-01-07")
    assert np.isnan(values[:,:2]).all()
    np.testing.assert_array_equal(values[:,2:],expected)
    np.testing.assert_array_equal(absolute[2:],expected_abs)
    np.testing.assert_array_equal(state["chip"],expected_state["chip"])
    assert state["origin_date"]=="2026-01-07" and not state["invalid_since"]
    _,waiting,_=call([np.nan,np.nan])
    assert waiting["origin_date"]=="" and waiting["invalid_since"]==""
    continued,next_state,_=call([2.,3.],state=waiting,start="2026-01-07")
    np.testing.assert_array_equal(continued,expected)
    assert next_state["origin_date"]==state["origin_date"]


def test_origin_and_poison_survive_daily_cache_roundtrip(tmp_path):
    _,state,_=call([np.nan,2.,np.nan,3.])
    target=str(tmp_path/"state.parquet")
    chip._save_chip_state_cache({"TEST":state},target)
    restored=chip._load_chip_state_cache(target)["TEST"]
    assert restored["origin_date"]=="2026-01-06"
    assert restored["invalid_since"]=="2026-01-07"
    assert chip._state_usable_for_incremental(restored,.01,1.)
    values,updated,_=call([5.],state=restored,start="2026-01-09")
    assert np.isnan(values).all() and updated["origin_date"]==restored["origin_date"]


def test_leading_missing_cold_bundle_matches_clean_suffix(monkeypatch):
    monkeypatch.setenv("ZXW_CHIP_STATE_CACHE","0")
    monkeypatch.setenv("ZXW_CHIP_BUNDLE_CACHE","0")
    dates=pd.bdate_range("2026-01-05",periods=7)
    close=pd.DataFrame({"TEST":[20.,30.,10.,11.,12.,11.,10.]},index=dates)
    turnover=pd.DataFrame({"TEST":[np.nan,np.nan,2.,3.,2.,1.,4.]},index=dates)
    volume=close*0+1000.
    full=chip.build_chip_structure_factor_bundle(H=close+.2,L=close-.2,C=close,V=volume,T=turnover,parallel=False)
    clean=chip.build_chip_structure_factor_bundle(H=close.iloc[2:]+.2,L=close.iloc[2:]-.2,
        C=close.iloc[2:],V=volume.iloc[2:],T=turnover.iloc[2:],parallel=False)
    for key in full["factor_dfs"]:
        assert full["factor_dfs"][key].iloc[:2].isna().all().all()
        np.testing.assert_allclose(full["factor_dfs"][key].iloc[2:],clean["factor_dfs"][key],equal_nan=True)


def test_dual_input_origin_has_no_live_seed_on_initialization_day():
    n=6
    h,l,c,v,t=(np.full(n,x) for x in (10.2,9.8,10.,1000.,2.))
    t[:2]=np.nan
    output=chip._replay_chip_close_inputs(h,l,c,v,t,h,l,np.full(n,2.))
    assert output[10]==2 and output[9]==-1
    assert np.isnan(output[0][:,:3]).all()
    assert np.isfinite(output[0][:,3:]).all()
    assert np.isnan(output[2][:,:2]).all()


def test_cached_replay_does_not_reclassify_pre_origin_missing_as_poison(monkeypatch,tmp_path):
    monkeypatch.setenv("ZXW_CHIP_STATE_CACHE","1")
    monkeypatch.setenv("ZXW_CHIP_BUNDLE_CACHE","0")
    monkeypatch.setattr(chip,"CHIP_STATE_CACHE_PATH",str(tmp_path/"state.parquet"))
    dates=pd.bdate_range("2026-01-05",periods=7)
    close=pd.DataFrame({"TEST":[20.,30.,10.,11.,12.,11.,10.]},index=dates)
    turnover=pd.DataFrame({"TEST":[np.nan,np.nan,2.,3.,2.,1.,4.]},index=dates)
    def compute(end):
        frame=close.iloc[:end]
        return chip.build_chip_structure_factor_bundle(H=frame+.2,L=frame-.2,C=frame,
            V=frame*0+1000.,T=turnover.iloc[:end],parallel=False)
    compute(6)
    continued=compute(7)
    cached=chip._load_chip_state_cache()["TEST"]
    assert cached["n_bins"]>0 and cached["invalid_since"]==""
    assert cached["origin_date"]=="2026-01-07"
    monkeypatch.setenv("ZXW_CHIP_STATE_CACHE","0")
    cold=compute(7)
    for field in cold["factor_dfs"]:
        np.testing.assert_allclose(continued["factor_dfs"][field],cold["factor_dfs"][field],equal_nan=True)


def test_missing_turnover_in_cold_bundle_and_market_calendar_gap(monkeypatch):
    monkeypatch.setenv("ZXW_CHIP_STATE_CACHE", "0")
    monkeypatch.setenv("ZXW_CHIP_BUNDLE_CACHE", "0")
    dates = pd.bdate_range("2026-01-05", periods=5)
    close = pd.DataFrame({"test": [np.nan, 10., np.nan, 10., 10.]}, index=dates)
    volume = close.notna().astype(float) * 1000
    turnover = pd.DataFrame({"test": [np.nan, 2., np.nan, np.nan, 3.]}, index=dates)
    result = chip.build_chip_structure_factor_bundle(
        H=close+.2, L=close-.2, C=close, V=volume, T=turnover, parallel=False)
    for frame in result["factor_dfs"].values():
        assert np.isfinite(frame.iloc[1, 0])
        assert np.isnan(frame.iloc[3:, 0]).all()
        assert np.isnan(frame.iloc[0, 0])
