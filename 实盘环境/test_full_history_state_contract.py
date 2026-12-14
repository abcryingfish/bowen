import importlib.util
import itertools
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.append(str(ROOT / "实盘环境/实时因子"))
sys.path.append(str(ROOT / "ZXW因子"))
spec = importlib.util.spec_from_file_location("full_history_prep_test", ROOT / "实盘环境/实时因子/盘前状态准备.py")
prep = importlib.util.module_from_spec(spec)
spec.loader.exec_module(prep)


def test_authorized_live_seed_survives_historical_price_repair():
    import realtime_factor_core as rt
    days = pd.bdate_range("2026-11-09", periods=4)
    close = np.array([10., 11., 12., 13.])
    state = rt.CodeRuntimeState("TEST", "2026-11-12", days.strftime("%Y-%m-%d").tolist(),
        *(close.copy() for _ in range(4)), np.ones(4), 100000.,
        chip=np.array([.1, .2, .7]), chip_base_low=9., chip_n_bins=3,
        cum_high=30., cum_low=1., recent_abs_concentration=np.array([12., 13.]),
        prior_super_strong_no_concentration=np.array([0., 1., 0., 1.]))
    daily = pd.DataFrame(dict(htsc_code="TEST", time=days, open=close*2,
        high=close*2, low=close*2, close=close*2, volume=1.))
    equity = pd.DataFrame(dict(htsc_code="TEST", time=days, turnover_rate=1.,
        floating_market_val=close*100000, close=close))
    result = prep.prepare_states({"TEST":state}, daily, equity, target_date="2026-11-12",
        repair_history_prices=True, preserve_chip_lineage=True)
    np.testing.assert_array_equal(result["TEST"].close_history, close*2)
    np.testing.assert_array_equal(result["TEST"].chip, [.1,.2,.7])
    np.testing.assert_array_equal(result["TEST"].prior_super_strong_no_concentration, [0.,1.,0.,1.])
    assert result["TEST"].cum_high == 30.
    assert result["TEST"].cum_low == 1.
    # 输入历史少一根时不能用全历史新种子悄悄替换真实盘中状态。
    with pytest.raises(ValueError, match="拒绝自动重置|拒绝静默重建"):
        prep.prepare_states(result, daily.drop(index=1), equity, target_date="2026-11-12", preserve_chip_lineage=True)


def test_live_seed_advance_uses_frozen_ratio_and_prior_shares(tmp_path, monkeypatch):
    import json
    import realtime_factor_core as rt
    from datetime import datetime
    dates = pd.bdate_range(end="2026-11-13", periods=40)
    prices = 20. + np.sin(np.arange(40)/3)
    daily = pd.DataFrame(dict(htsc_code="TEST", time=dates, open=prices,
        high=prices+.3, low=prices-.3, close=prices, volume=1000.))
    equity = pd.DataFrame(dict(htsc_code="TEST", time=dates, close=prices,
        turnover_rate=1., floating_market_val=prices*100000.))
    state = prep.build_states(daily, equity, "2026-11-13", {"TEST":np.zeros(4)})[0]
    state.quote_adj_factor=2.;state.quote_adj_day="2026-11-16";state.quote_adj_source_hash="test"
    quote=dict(htsc_code="TEST",open=10.,high=10.5,low=9.5,last_price=10.2,pvolume=1000.)
    expected=rt._compute_selected_chip_outputs(state,quote,datetime(2026,11,16,15),all_factors=True)
    snapshot=tmp_path/"quote_adjustment_2026-11-16.json"
    snapshot.write_text(json.dumps(dict(formula_version=rt.FACTOR_FORMULA_VERSION,
        trading_day="2026-11-16",evidence="live_qmt_query",errors={},
        records={"TEST":{"factor":2.,"source_hash":"test"}})),encoding="utf-8")
    monkeypatch.setattr(prep,"_accepted_close_replay",lambda *_:None)
    row=pd.DataFrame(dict(htsc_code=["TEST"],time=pd.to_datetime(["2026-11-16"]),
        open=[30.],high=[31.5],low=[28.5],close=[30.6],volume=[1000.],adj_factor=[3.],
        raw_open=[10.],raw_high=[10.5],raw_low=[9.5],raw_close=[10.2]))
    eq=pd.DataFrame(dict(htsc_code=["TEST"],time=row.time,turnover_rate=[.5],
        floating_market_val=[2040000.],close=[10.2]))
    prep.update_states_incremental({"TEST":state},row,eq,close_reference_db=tmp_path/"state.sqlite")
    assert state.float_shares==200000.
    assert state.last_adj_factor==3. and state.close_history[-1]==30.6
    assert state.quote_adj_factor==2.
    assert state.recent_abs_concentration[-1]==pytest.approx(expected["absolute_concentration"],abs=1e-12)
    snapshot.unlink()
    with pytest.raises(ValueError,match="缺少真实盘中"):
        prep._continuity_close_inputs(pd.Timestamp("2026-11-16"),{"TEST":state},tmp_path/"state.sqlite")


def test_full_chip_origin_is_independent_of_price_history_limit():
    n = 1310
    dates = pd.bdate_range("2020-01-01", periods=n)
    price = np.r_[np.full(10, 20.), np.full(n-10, 10.)]
    data = pd.DataFrame(dict(htsc_code="TEST", time=dates, open=price, high=price+.2,
                             low=price-.2, close=price, volume=1000.))
    equity = pd.DataFrame(dict(htsc_code="TEST", time=dates, close=price,
                               turnover_rate=1., floating_market_val=price*100000))
    state = prep.build_states(data, equity, str(dates[-1].date()), {"TEST": np.zeros(4)})[0]
    assert len(state.history_dates) == 1300
    assert state.history_dates[0] == str(dates[10].date())
    assert state.cum_high == 20.2
    assert state.state_date == str(dates[-1].date())


def test_first_complete_origin_and_poison_persist_through_sqlite_and_incremental(tmp_path):
    import realtime_factor_core as rt
    dates=pd.bdate_range("2026-01-05",periods=7)
    prices=np.array([30.,20.,10.,11.,12.,11.,10.])
    daily=pd.DataFrame(dict(htsc_code="TEST",time=dates,open=prices,high=prices+.2,
                            low=prices-.2,close=prices,volume=1000.))
    equity=pd.DataFrame(dict(htsc_code="TEST",time=dates,close=prices,
        turnover_rate=[np.nan,np.nan,2.,3.,np.nan,2.,3.],floating_market_val=prices*100000))
    state=prep.build_states(daily.iloc[:2],equity.iloc[:2],str(dates[1].date()),{"TEST":np.zeros(2)})[0]
    assert state.chip_origin_date=="" and state.chip_invalid_since=="" and not state.chip.size
    target=tmp_path/"state.sqlite"
    rt.save_runtime_states(target,[state],trading_day=str(dates[2].date()))
    states=rt.load_runtime_states(target)
    prep.update_states_incremental(states,daily.iloc[2:4],equity.iloc[2:4])
    assert states["TEST"].chip_origin_date==str(dates[2].date())
    assert states["TEST"].chip.size>0 and states["TEST"].cum_high==11.2
    rt.save_runtime_states(target,states.values(),trading_day=str(dates[4].date()))
    restored=rt.load_runtime_states(target)
    prep.update_states_incremental(restored,daily.iloc[4:],equity.iloc[4:])
    cold=prep.build_states(daily,equity,str(dates[-1].date()),{"TEST":np.zeros(4)})[0]
    updated=restored["TEST"]
    assert updated.chip_origin_date==cold.chip_origin_date==str(dates[2].date())
    assert updated.chip_invalid_since==cold.chip_invalid_since==str(dates[4].date())
    assert not updated.chip.size and not cold.chip.size
    rt.save_runtime_states(target,[updated],trading_day="2026-01-14")
    reread=rt.load_runtime_states(target)["TEST"]
    assert reread.chip_invalid_since==updated.chip_invalid_since


def test_chip_close_rejects_missing_open_and_does_not_replace_zero_high():
    import realtime_factor_core as rt
    from datetime import datetime
    state=rt.CodeRuntimeState("TEST","2026-11-13",[],*(np.zeros(0) for _ in range(5)),100000.,
        chip=np.ones(100),chip_base_low=9.,chip_n_bins=100,cum_high=12.,cum_low=8.,
        quote_adj_factor=1.,quote_adj_day="2026-11-16",quote_adj_source_hash="synthetic_test_input")
    quote=dict(open=10.,high=10.2,low=9.8,last_price=10.,pvolume=1000.)
    assert rt._compute_selected_chip_outputs(state,quote,datetime(2026,11,16,15))
    for field,value in (("open",np.nan),("high",0.),("low",None)):
        assert not rt._compute_selected_chip_outputs(state,dict(quote,**{field:value}),datetime(2026,11,16,15))


def test_prior_four_days_use_each_days_actual_market_axis():
    import realtime_factor_core as rt
    dates=pd.bdate_range(end="2026-11-13",periods=1310)
    groups={}
    for code,positions in {"LONG":np.arange(1310),"NEW":np.arange(1045,1310),
                           "GAPPED":np.r_[np.arange(930,1130),np.arange(1200,1310)]}.items():
        price=10+np.sin(np.arange(len(positions))/9)
        groups[code]=pd.DataFrame(dict(htsc_code=code,time=dates[positions],open=price,
            high=price+.2,low=price-.2,close=price,volume=1000.,adj_factor=1.))
    groups["GAPPED"].loc[250,"high"]=1.
    daily=pd.concat(groups.values(),ignore_index=True)
    observed=prep.compute_prior_states_wide(daily,pd.DataFrame())
    for slot,day in enumerate(dates[-4:]):
        states={};quotes=[]
        for code,group in groups.items():
            previous=group[group.time<day].tail(1300)
            state=rt.CodeRuntimeState(code,str(previous.time.iloc[-1].date()),
                previous.time.dt.strftime("%Y-%m-%d").tolist(),
                *(previous[field].to_numpy() for field in ("open","high","low","close","volume")),0.)
            states[code]=state
            row=group[group.time.eq(day)].iloc[0]
            quotes.append(dict(htsc_code=code,open=row.open,high=row.high,low=row.low,last_price=row.close,pvolume=row.volume))
        cache=rt._HistoricalFrameCache();cache.set_reference_codes(states,list(states))
        flags=rt.default_fast_signal_provider_factory(states,rt.TRACKABLE_SIGNAL_NAMES,frame_cache=cache)(quotes)
        for code in groups:
            expected=np.nan if flags[code]["_invalid_history"] else float(flags[code]["tdx_base"])
            np.testing.assert_allclose(observed[code][slot],expected,equal_nan=True)


def test_append_is_not_historical_revision_but_rewrite_is(tmp_path):
    directory = tmp_path / "year=2026/month=11"
    directory.mkdir(parents=True)
    source = directory / "merged.parquet"
    frame = pd.DataFrame(dict(htsc_code=["TEST"], time=pd.to_datetime(["2026-11-12"]), close=[10.]))
    frame.to_parquet(source, index=False)
    roots = [(tmp_path, ["htsc_code", "time", "close"])]
    first, changed = prep.inspect_source_revisions(roots, "2026-11-12", {})
    assert not changed
    updated = pd.concat([frame, pd.DataFrame(dict(htsc_code=["TEST"], time=pd.to_datetime(["2026-11-13"]), close=[11.]))])
    updated.to_parquet(source, index=False)
    second, changed = prep.inspect_source_revisions(roots, "2026-11-13", first)
    assert not changed
    updated.iloc[0, updated.columns.get_loc("close")] = 12.
    updated.to_parquet(source, index=False)
    _, changed = prep.inspect_source_revisions(roots, "2026-11-13", second)
    assert changed


def test_segment_adjustment_does_not_skip_equal_event_multipliers(tmp_path):
    root=tmp_path/"stock_adj_daily/adj_factor_daily"
    root.mkdir(parents=True)
    source=root.parent/"adj_factor_segments.parquet"
    pd.DataFrame({"htsc_code":["TEST","TEST"],"begin_date":pd.to_datetime(["2020-01-02","2026-11-13"]),
                  "xdy":[2.,2.]}).to_parquet(source,index=False)
    raw=tmp_path/"stock_adj_daily_raw/year=2026/month=11"
    raw.mkdir(parents=True)
    pd.DataFrame({"htsc_code":["TEST","TEST"],"time":["2020-01-02","2026-11-13"],
                  "dr":[2.,2.]}).to_parquet(raw/"merged.parquet",index=False)
    daily=pd.DataFrame({"htsc_code":["TEST","TEST","NOEVENT"],
                        "time":pd.to_datetime(["2026-11-12","2026-11-13","2026-11-13"]),"close":[10.,10.,10.]})
    factors=prep._read_recent_adj_factors(root,"2026-11-13",1300,daily=daily)
    result=prep.apply_backward_adjustment(daily,factors).set_index(["htsc_code","time"])
    assert result.at[("TEST",pd.Timestamp("2026-11-12")),"close"]==20.
    assert result.at[("TEST",pd.Timestamp("2026-11-13")),"close"]==40.
    assert result.at[("NOEVENT",pd.Timestamp("2026-11-13")),"close"]==10.
    sources=[(source,["htsc_code","begin_date","xdy"])]
    initial,_=prep.inspect_source_revisions(sources,"2026-11-13",{})
    frame=pd.read_parquet(source);frame.loc[0,"xdy"]=3.;frame.to_parquet(source,index=False)
    _,changed=prep.inspect_source_revisions(sources,"2026-11-13",initial)
    assert changed


def test_unknown_hold_equals_all_possible_missing_observations():
    from 次买入信号_独立全量 import _extend_binary_signal_hold
    raw = pd.DataFrame({"TEST": [0., np.nan, 0., 1., np.nan, 0., 0., 0., 0., 0., 0.]})
    possible = []
    for choices in itertools.product([0., 1.], repeat=2):
        concrete = raw.copy()
        concrete.iloc[1, 0], concrete.iloc[4, 0] = choices
        possible.append(_extend_binary_signal_hold(concrete).to_numpy())
    stack = np.stack(possible)
    expected = np.where(stack.min(axis=0) == stack.max(axis=0), stack[0], np.nan)
    np.testing.assert_allclose(_extend_binary_signal_hold(raw), expected, equal_nan=True)


def test_composite_missing_chip_is_unknown_but_known_false_remains_zero():
    from 次买入信号_独立全量 import build_total_buy_signal_bundle
    frame = pd.DataFrame({"TEST": [10., 10.]})
    factors = {"mac_total": pd.DataFrame({"TEST": [1., 0.]}),
               "r_condition": pd.DataFrame({"TEST": [1., 1.]}),
               "bottom_fishing_score": pd.DataFrame({"TEST": [1., 1.]}),
               "concentration_total_score": pd.DataFrame({"TEST": [np.nan, np.nan]}),
               "chip_peak_score": pd.DataFrame({"TEST": [np.nan, np.nan]})}
    result = build_total_buy_signal_bundle(frame, frame, frame, frame, precomputed_factors=factors)
    value = result["factor_dfs"]["total_buy_signal"]["TEST"]
    assert np.isnan(value.iloc[0])
    assert value.iloc[1] == 0


def test_total_buy_three_valued_conditions_match_exhaustive_boolean_possibilities():
    from 次买入信号_独立全量 import build_total_buy_signal_bundle
    combinations=list(itertools.product([0.,1.,np.nan],repeat=5))
    names=["mac_total","r_condition","bottom_fishing_score","concentration_total_score","chip_peak_score"]
    pre={name:pd.DataFrame({"TEST":[row[i] for row in combinations]}) for i,name in enumerate(names)}
    price=pd.DataFrame({"TEST":np.full(len(combinations),10.)})
    actual=build_total_buy_signal_bundle(price,price,price,price,precomputed_factors=pre)["factor_dfs"]["total_buy_signal"].TEST
    for row,observed in zip(combinations,actual):
        choices=[(False,True) if np.isnan(value) else (value>0,) for value in row]
        outcomes={float(a and b and c and (d or e)) for a,b,c,d,e in itertools.product(*choices)}
        if len(outcomes)==1:
            assert observed==next(iter(outcomes))
        else:
            assert np.isnan(observed)


def test_missing_volume_is_not_a_valid_no_signal_and_zero_baseline_matches_intraday():
    from 卖出因子_量能 import _volume_recent_vs_prior_surge,build_sell_factor_volume_bundle
    volume=pd.DataFrame({"TEST":np.full(125,1000.)})
    volume.iloc[20,0]=np.nan
    assert np.isnan(_volume_recent_vs_prior_surge(volume,multiplier=1.5,prior_days=120).iloc[-1,0])
    volume.iloc[:]=0.;volume.iloc[-1,0]=1000.
    assert _volume_recent_vs_prior_surge(volume,multiplier=1.5,prior_days=120).iloc[-1,0]==0.
    price=pd.DataFrame({"TEST":[10.,10.]})
    pre={"mac_total":pd.DataFrame({"TEST":[np.nan,0.]}),
         "top_escape_score":pd.DataFrame({"TEST":[1.,np.nan]}),
         "j_overbought_factor":pd.DataFrame({"TEST":[1.,np.nan]})}
    result=build_sell_factor_volume_bundle(price,price,price,price,price,precomputed_factors=pre)
    assert np.isnan(result["factor_dfs"]["sell_factor_1_5_120"].iloc[0,0])
    assert result["factor_dfs"]["sell_factor_1_5_120"].iloc[1,0]==0.


def test_adjusted_quote_preserves_original_price_without_roundtrip():
    day = pd.Timestamp("2026-11-13")
    # 7.13 * 1.07 / 1.07 不保证返回相同的二进制浮点值。
    daily = pd.DataFrame(dict(htsc_code=["TEST"], time=[day], open=[7.13],
                              high=[7.39], low=[7.01], close=[7.21], volume=[1000.]))
    factors = pd.DataFrame(dict(htsc_code=["TEST"], time=[day], adj_factor=[1.07]))
    adjusted = prep.apply_backward_adjustment(daily, factors)
    quote = prep._quote_from_adjusted_row(adjusted.iloc[0], day)
    for raw, live in (("open", "open"), ("high", "high"), ("low", "low"), ("close", "last_price")):
        assert quote[live] == daily.at[0, raw]
        assert adjusted.at[0, "raw_" + raw] == daily.at[0, raw]


def test_float_shares_fallback_uses_unadjusted_price_and_incremental_agrees():
    dates = pd.bdate_range("2026-01-05", periods=3)
    raw = pd.DataFrame(dict(htsc_code="TEST", time=dates, open=10., high=10.2,
                            low=9.8, close=10., volume=1000.))
    factors = pd.DataFrame(dict(htsc_code="TEST", time=dates, adj_factor=2.))
    daily = prep.apply_backward_adjustment(raw, factors)
    equity = pd.DataFrame(dict(htsc_code="TEST", time=dates, close=[10., 10., np.nan],
                               turnover_rate=2., floating_market_val=[1000000., 1000000., 2000000.]))
    assert prep._float_shares_from_equity(equity, daily) == 200000.
    state = prep.build_states(daily.iloc[:2], equity.iloc[:2], str(dates[1].date()), {"TEST":np.zeros(2)})[0]
    prep.update_states_incremental({"TEST":state}, daily.iloc[2:], equity.iloc[2:])
    assert state.float_shares == 200000.


def test_partial_rebuild_uses_full_reference_market_axis(monkeypatch):
    dates = pd.bdate_range("2020-01-01", periods=350)
    parts = []
    for code, count in (("LONG",350),("NEW",260)):
        parts.append(pd.DataFrame(dict(htsc_code=code, time=dates[-count:], open=10.,
                                       high=10.2,low=9.8,close=10.,volume=1000.)))
    daily = pd.concat(parts, ignore_index=True)
    # 记录实际收到的日期轴，独立于真实样本是否恰好产生布尔信号。
    lengths = []
    def mac(**frames):
        lengths.append(len(frames["C"]))
        return {"factor_dfs":{"mac_total":frames["C"]*0+1}}
    monkeypatch.setattr(prep,"build_d_class_factor_bundle",mac)
    prep.compute_prior_states_wide(daily, pd.DataFrame())
    full = list(lengths)
    lengths.clear()
    prep.compute_prior_states_wide(daily[daily.htsc_code.eq("NEW")], pd.DataFrame(), reference_daily=daily)
    assert lengths == full


def test_tdx_first_eligible_day_has_no_impossible_prequalification_hits():
    from 通达信强底信号 import build_tdx_bottom_alert_bundle
    frame = pd.DataFrame({"TEST":np.full(254,10.)})
    pre = {name: frame*0 for name in ("mac_total","kline_bottom","r_condition","ma_class_zxw",
                                     "concentration_total_score","chip_peak_score")}
    result = build_tdx_bottom_alert_bundle(frame,frame,frame,frame,frame,precomputed_factors=pre)
    for name in ("tdx_five_day_level6", "tdx_five_day_level6_no_concentration"):
        values = result["factor_dfs"][name].TEST
        assert values.iloc[:249].isna().all()
        assert values.iloc[249:].eq(0).all()
