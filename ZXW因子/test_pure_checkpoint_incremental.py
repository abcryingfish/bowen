import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

sys.path.append(str(Path(__file__).resolve().parent))
from 纯技术面因子_bundle import (
    INDICATOR_NAMES, compute_pure_indicator_incremental,
    iter_pure_technical_factor_bundles, _pure_rolling_step,
)


def fixture_market():
    rng = np.random.default_rng(42)
    dates = pd.bdate_range("2022-01-03", periods=1250)
    c = np.exp(rng.normal(0, 0.025, (len(dates), 4)).cumsum(axis=0)) * 30
    frames = {k: pd.DataFrame(v, index=dates, columns=list("ABCD")) for k, v in dict(
        O=c * 0.999, H=c * 1.015, L=c * 0.98, C=c,
        V=rng.uniform(1000, 10000, c.shape)).items()}
    valid = pd.DataFrame(True, index=dates, columns=list("ABCD"))
    valid.iloc[500:510, 1] = False
    valid.iloc[:-30, 2] = False
    valid.iloc[-2, 1] = False
    for frame in frames.values():
        frame[~valid] = np.nan
    frames["C"].iloc[700, 3] = np.nan
    return frames, valid


@pytest.mark.parametrize("indicator", [n for n in INDICATOR_NAMES if n != "AMA"])
def test_three_sequential_days_match_full_history(indicator):
    frames, valid = fixture_market()
    original = next(iter_pure_technical_factor_bundles(
        **frames, valid_bar=valid, selected_indicators=[indicator]))["factor_dfs"]
    seed_frames = {k: f.iloc[:-3] for k, f in frames.items()}
    _, states = compute_pure_indicator_incremental(indicator, **seed_frames, valid_bar=valid.iloc[:-3])
    for day in valid.index[-3:]:
        start = min(pd.Timestamp(s["read_start"]) for s in states.values())
        tail = {k: f.loc[start:day] for k, f in frames.items()}
        outputs, states = compute_pure_indicator_incremental(
            indicator, **tail, valid_bar=valid.loc[start:day], initial_states=states)
        assert set(outputs) == set(original)
        for name in original:
            expected = original[name].loc[day].to_numpy(np.float32)
            actual = outputs[name].loc[day].to_numpy(np.float32)
            np.testing.assert_array_equal(actual, expected, err_msg=f"{name}/{day}")
        assert max(len(f) for f in tail.values()) < 450


def test_revision_rejected_before_continuation():
    frames, valid = fixture_market()
    _, states = compute_pure_indicator_incremental("MACD", **frames, valid_bar=valid)
    changed = {k: f.copy() for k, f in frames.items()}
    changed["C"].iloc[-10, 0] += 0.01
    with pytest.raises(ValueError, match="修订"):
        compute_pure_indicator_incremental("MACD", **changed, valid_bar=valid, initial_states=states)


def test_same_day_does_not_advance_checkpoint():
    frames, valid = fixture_market()
    _, states = compute_pure_indicator_incremental("MACD", **frames, valid_bar=valid)
    _, repeated = compute_pure_indicator_incremental("MACD", **frames, valid_bar=valid, initial_states=states)
    assert repeated == states


@pytest.mark.parametrize("method",["sum","mean","var","std"])
@pytest.mark.parametrize("window",[1,3,20,120])
def test_rolling_numeric_state_exactly_matches_pandas(method,window):
    rng=np.random.default_rng(61)
    values=rng.normal(2,1,2000);values[15:21]=np.nan;values[300:450]=7;values[500:700]=np.nan
    expected=getattr(pd.Series(values).rolling(window,min_periods=1),method)().to_numpy()
    state=np.zeros(9);state[7:]=np.nan
    kinds={"sum":0,"mean":1,"var":2,"std":3}
    full,seed,buffer=_pure_rolling_step(values,window,1,kinds[method],1,state,np.array([],float),-1,1199)
    np.testing.assert_array_equal(full,expected)
    tail=np.r_[values[1199],values[1200:]]
    part,_,_=_pure_rolling_step(tail,window,1,kinds[method],1,seed,buffer,0,len(tail)-1)
    np.testing.assert_array_equal(part,expected[1199:])


def _load_daily_entry():
    import importlib.util
    path=Path(__file__).parent / "纯技术面因子/将所有的技术面进行使用.py"
    spec=importlib.util.spec_from_file_location("pure_incremental_entry_test",path)
    module=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_daily_entry_handles_indicator_without_pending_rows(tmp_path,monkeypatch):
    from types import SimpleNamespace
    module=_load_daily_entry()
    monkeypatch.setattr(module,"load_independent_input_contract",lambda *a,**k: ({},{}))
    monkeypatch.setattr(module,"market_input_prefixes",lambda **k: {})
    args=SimpleNamespace(output_base_dir=tmp_path,target_codes="",selected_indicators="",
        target_factors="",repair_start_date=None,read_only_state_cache=False,
        stock_base_path=tmp_path,index_base_path=tmp_path,etf_base_path=tmp_path,
        adj_factor_base_path=tmp_path,wide_xdy_base_path=tmp_path,code_batch_size=2)
    pending=pd.DataFrame(columns=["indicator"])
    result=module._run_independent_pure_factors(args,pending,
        available_codes=["A"],effective_end=pd.Timestamp("2026-11-20"))
    assert result== (set(),[],False)


def test_daily_incremental_writer_keeps_unknown_but_excludes_no_bar(tmp_path):
    module=_load_daily_entry()
    dates=pd.to_datetime(["2026-11-19","2026-11-20"])
    frame=pd.DataFrame({"A":[0.,np.nan],"B":[np.nan,1.]},index=dates)
    observed=pd.DataFrame({"A":[True,True],"B":[False,True]},index=dates)
    module.write_factor_parts(factor_dfs={"TEST":frame},output_base_dir=tmp_path,
        save_ranges={"TEST":(dates[0],dates[-1])},max_workers=1,observed=observed)
    result=pd.concat([pd.read_parquet(p) for p in tmp_path.rglob("part_*.parquet")])
    assert len(result)==3
    assert result.set_index(["time","htsc_code"]).loc[(dates[0],"A"),"value"]==0
    assert pd.isna(result.set_index(["time","htsc_code"]).loc[(dates[1],"A"),"value"])
    assert not ((result.time==dates[0])&(result.htsc_code=="B")).any()
