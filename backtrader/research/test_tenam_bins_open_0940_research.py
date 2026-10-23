# -*- coding: utf-8 -*-
"""资金闭合、无前视、T+1、除权与失败订单的手算回归测试。"""
import sys
from pathlib import Path

import pandas as pd
import pytest

sys.path.append(str(Path(__file__).resolve().parent))
from tenam_bins_open_0940_research import Account, fees_for_date, load_adjustment_events, load_panel, max_drawdown, signal_mask, suspected_down_lock, suspected_five_pct_up_lock, suspected_up_lock


def quote(code="000001.SZ", price=10.6, adj=1., **overrides):
    row=dict(htsc_code=code, s_close=price,s_high=price+.02,s_low=price-.02,s_volume=1000.,
             b_open=price,b_high=price+.02,b_low=price-.02,b_volume=1000.,
             e_close=price,e_high=price+.02,e_low=price-.02,e_volume=1000.,
             d_close=price,adj=adj,prev_ref=10.,signal_return=.06)
    row.update(overrides)
    return row


def test_signal_boundaries_and_no_stale_prices():
    f=pd.DataFrame(dict(signal_return=[-.03,0.,-.03001,.00001,-.02,-.02],s_volume=[1,1,1,1,0,float("nan")]))
    assert signal_mask(f,-.03,0.).tolist()==[True,False,False,False,False,False]


def test_t_plus_one_then_sale_before_reinvestment():
    a=Account("test","test","next_10",False,0.)
    d0=pd.Timestamp("2024-01-02"); d1=pd.Timestamp("2024-01-03")
    q=quote()
    a.process({q["htsc_code"]:q},[q],d0,0,True)
    assert not a.trades and a.cash==pytest.approx(0.)
    a.sell({q["htsc_code"]:q},d0,0,"s")
    assert not a.trades
    q1=quote(price=10.)
    a.process({q1["htsc_code"]:q1},[q1],d1,1,True)
    assert len(a.trades)==1
    assert a.trades[0]["net_return"]==pytest.approx(10/10.6-1)
    assert a.positions[q1["htsc_code"]]["entry_date"]==d1
    assert a.value()==pytest.approx(10/10.6)


def test_failed_buy_keeps_assigned_cash_no_lookahead_reallocation():
    a=Account("test","test","next_10",False,0.)
    good,bad=quote(),quote("000002.SZ",b_volume=0.)
    n=a.buy([good,bad],{},pd.Timestamp("2024-01-02"),0)
    assert n==1 and a.cash==pytest.approx(.5)
    assert a.value()==pytest.approx(1.)


def test_failed_sell_does_not_release_cash_or_jump_over_market_day():
    a=Account("test","test","next_10",False,0.)
    q=quote(); d0=pd.Timestamp("2024-01-02")
    a.process({q["htsc_code"]:q},[q],d0,0,True)
    d1=pd.Timestamp("2024-01-03"); new=quote("000002.SZ")
    a.process({new["htsc_code"]:new},[new],d1,1,True)
    assert not a.trades and len(a.positions)==1 and a.cash==0.
    a.process({q["htsc_code"]:q},[],pd.Timestamp("2024-01-04"),2,False)
    assert len(a.trades)==1 and a.trades[0]["delayed"]
    assert a.trades[0]["holding_sessions"]==2


def test_down_lock_delays_exit_until_tradeable_minute():
    a=Account("test","test","next_10",False,0.)
    q=quote(); d0=pd.Timestamp("2024-01-02")
    a.process({q["htsc_code"]:q},[q],d0,0,True)
    locked=quote(price=9.,s_high=9.,s_low=9.)
    assert suspected_down_lock(locked,"s",pd.Timestamp("2024-01-03"))
    a.process({q["htsc_code"]:locked},[],pd.Timestamp("2024-01-03"),1,False)
    assert not a.trades
    unlocked=quote(price=9.,s_high=9.02)
    a.process({q["htsc_code"]:unlocked},[],pd.Timestamp("2024-01-04"),2,False)
    assert len(a.trades)==1 and len(a.blocked)==1


def test_corporate_action_does_not_create_fake_loss():
    a=Account("test","test","next_10",False,0.)
    q=quote(price=10.,adj=1.)
    a.process({q["htsc_code"]:q},[q],pd.Timestamp("2024-01-02"),0,True)
    split=quote(price=5.,adj=2.,prev_ref=5.)
    a.process({q["htsc_code"]:split},[],pd.Timestamp("2024-01-03"),1,False)
    assert a.cash==pytest.approx(1.) and a.trades[0]["net_return"]==pytest.approx(0.)


def test_commission_transfer_stamp_and_slippage_close_exactly():
    a=Account("test","test","same_close",True,.0005)
    q=quote(price=10.)
    a.process({q["htsc_code"]:q},[q],pd.Timestamp("2024-01-02"),0,True)
    expected=(1-.0005)/(1+.0005)*(1-.0003-.00001-.0005)/(1+.0003+.00001)
    assert a.value()==pytest.approx(expected)
    assert a.trades[0]["net_return"]==pytest.approx(expected-1)
    assert a.total_fee==pytest.approx(a.trades[0]["fees"])


def test_fee_date_boundaries():
    assert fees_for_date("2022-04-28")==(.0003,.00002,.001)
    assert fees_for_date("2022-04-29")==(.0003,.00001,.001)
    assert fees_for_date("2023-08-28")==(.0003,.00001,.0005)


def test_weight_cap_retains_cash_and_terminal_day_has_no_buy():
    a=Account("test","test","next_10",False,0.,.05)
    q=quote()
    a.process({q["htsc_code"]:q},[q],pd.Timestamp("2024-01-02"),0,True)
    assert a.cash==pytest.approx(.95)
    a.process({q["htsc_code"]:q},[q],pd.Timestamp("2024-01-03"),1,False)
    assert not a.positions and a.cash==pytest.approx(1.)


def test_drawdown_includes_loss_from_initial_capital():
    assert max_drawdown([.8,.9,.7])==pytest.approx(-.3)
    assert max_drawdown([1.2,.9,1.1])==pytest.approx(-.25)


def test_duckdb_date32_and_market_calendar_compare_consistently(tmp_path):
    import datetime
    path=tmp_path/"dates.parquet"
    pd.DataFrame({"date":[datetime.date(2024,1,2)]}).to_parquet(path,index=False)
    frame=load_panel(path)
    assert (frame.date<=pd.Timestamp("2024-01-03")).all()
    assert frame.date.iloc[0] in {pd.Timestamp("2024-01-02"):0}


def test_quote_only_theory_is_distinct_from_executable_exit():
    q=quote(price=9.5,prev_ref=10.,e_close=9.,e_high=9.,e_low=9.,d_close=9.)
    theoretical=Account("test","test","same_close",False,0.,enforce_exit_liquidity=False)
    constrained=Account("test","test","same_close",False,0.)
    for a in [theoretical,constrained]:
        a.process({q["htsc_code"]:q},[q],pd.Timestamp("2024-01-02"),0,True)
    assert len(theoretical.trades)==1
    assert not constrained.trades and len(constrained.positions)==1
    assert theoretical.value()==pytest.approx(constrained.value())


def test_five_percent_proxy_uses_only_signal_minute():
    blocked=quote(price=10.5,s_high=10.5,s_low=10.5)
    assert suspected_five_pct_up_lock(blocked)
    free=quote("000002.SZ")
    a=Account("test","test","next_10",False,0.,skip_five_pct_up_locks=True)
    assert a.buy([blocked,free],{},pd.Timestamp("2024-01-02"),0)==1
    assert "000001.SZ" not in a.positions and a.cash==pytest.approx(0.)


def test_raw_event_applies_on_effective_ex_right_day_not_raw_day(tmp_path):
    import duckdb
    path=tmp_path/"events.parquet"
    pd.DataFrame(dict(htsc_code=["002594.SZ","002594.SZ"],
        event_date=pd.to_datetime(["2024-07-01","2025-07-28"]),dr=[1.02,3.035762])).to_parquet(path,index=False)
    c=duckdb.connect()
    load_adjustment_events(c,[path])
    prices=pd.DataFrame(dict(htsc_code=["002594.SZ"]*2,
        date=pd.to_datetime(["2025-07-28","2025-07-29"]),close=[337.,111.42]))
    c.register("prices",prices)
    got=c.execute("SELECT p.date,p.close,e.adj FROM prices p ASOF LEFT JOIN events e ON p.htsc_code=e.htsc_code AND p.date>=e.date ORDER BY p.date").df()
    assert got.adj.tolist()==pytest.approx([1.02,1.02*3.035762])
    assert abs(got.close.iloc[1]*got.adj.iloc[1]/(got.close.iloc[0]*got.adj.iloc[0])-1)<.01
    c.close()


def test_adjacent_bands_have_no_overlap():
    f=pd.DataFrame(dict(signal_return=[-.03001,-.03,-.02,-.00001,0.,.00001,.02,.03,.03001],s_volume=[100]*9))
    down=signal_mask(f,-.03,0.)
    up=signal_mask(f,0.,.03)
    assert down.tolist()==[False,True,True,True,False,False,False,False,False]
    assert up.tolist()==[False,False,False,False,True,True,True,False,False]
    assert (down & up).sum()==0


def test_limit_up_buy_rejection_preserves_slot_cash():
    locked=quote(price=10.5,b_low=10.5,b_high=10.5,s_high=10.5,s_low=10.5)
    regular=quote("000002.SZ")
    assert suspected_up_lock(locked,pd.Timestamp("2024-01-02"))
    a=Account("test","test","next_10",False,0.)
    assert a.buy([locked,regular],{},pd.Timestamp("2024-01-02"),0)==1
    assert a.cash==pytest.approx(.5)
    assert a.rejected_buys[0]["reason"]=="suspected_limit_up_1001"
    theoretical=Account("test","test","same_close",False,0.,enforce_entry_liquidity=False)
    assert theoretical.buy([locked,regular],{},pd.Timestamp("2024-01-02"),0)==2


def test_regular_stock_trading_through_five_percent_is_not_falsely_locked():
    row=quote(price=10.5,b_low=10.5,b_high=10.6)
    assert not suspected_up_lock(row,pd.Timestamp("2024-01-02"))


def test_cash_roundoff_scales_with_large_positive_nav():
    a=Account("test","test","next_10",False,0.,cash=1e12)
    qs=[quote(f"{i:06d}.SZ") for i in range(1,114)]
    assert a.buy(qs,{},pd.Timestamp("2024-01-02"),0)==113
    assert a.cash>=0.
    assert a.value()==pytest.approx(1e12,rel=1e-12)


def test_monthly_flush_preserves_open_position_and_account_continuity(tmp_path):
    from tenam_bins_open_0940_research import flush_month
    a=Account("case","case","next_10",False,0.)
    q=quote(price=10.6)
    a.process({q["htsc_code"]:q},[q],pd.Timestamp("2024-01-31"),0,True)
    before=a.value();units=a.positions[q["htsc_code"]]["units"]
    flush_month(tmp_path,{"case":a},{"band":[]},2024,1)
    assert a.value()==pytest.approx(before) and a.positions[q["htsc_code"]]["units"]==units
    sold=quote(price=10.8,prev_ref=10.6)
    a.process({sold["htsc_code"]:sold},[],pd.Timestamp("2024-02-01"),1,False)
    flush_month(tmp_path,{"case":a},{"band":[]},2024,2)
    assert not a.trades and not a.positions and a.cash==pytest.approx(10.8/10.6)
    saved=pd.read_parquet(tmp_path/"case/trades/sleeve=0/year=2024/month=02/merged.parquet")
    assert len(saved)==1 and saved.holding_sessions.iloc[0]==1 and saved.fees.iloc[0]==0.


def test_all_twenty_bins_partition_boundaries_exactly_once():
    import numpy as np
    from tenam_bins_open_0940_research import BANDS
    values=np.r_[np.arange(-10,11)/100, -.10000001,.10000001,np.nan,-.07+1e-16]
    f=pd.DataFrame(dict(signal_return=values,s_volume=1.))
    masks=np.column_stack([signal_mask(f,lo,hi) for lo,hi,_ in BANDS.values()])
    assert (masks[:21].sum(axis=1)==1).all()
    assert (masks[21:24].sum(axis=1)==0).all()
    assert masks[-1,3] and masks[-1].sum()==1
    assert masks[10,10] and masks[20,-1]


def test_tiny_positive_capital_keeps_trading_without_artificial_floor():
    a=Account("tiny","tiny","same_close",False,0.,cash=1e-20)
    q=quote(price=10.,e_close=9.8,d_close=9.8)
    a.process({q["htsc_code"]:q},[q],pd.Timestamp("2024-01-02"),0,True)
    assert len(a.trades)==1
    assert a.value()/1e-20==pytest.approx(.98)


def test_next_close_cannot_sell_new_lot_today():
    a=Account("case","case","next_close",False,0.,cash=.5)
    q=quote(price=10.,e_close=11.,d_close=11.)
    date=pd.Timestamp("2024-01-02")
    a.process({q["htsc_code"]:q},[q],date,0,True)
    a.sell({q["htsc_code"]:q},date,0,"e")
    assert not a.trades and a.value()==pytest.approx(.55)
    q1=quote(price=12.,e_close=13.,d_close=13.)
    a.process({q1["htsc_code"]:q1},[],date+pd.Timedelta(days=1),1,False)
    assert a.cash==pytest.approx(.65)
    assert a.trades[0]["exit_raw"]==13.
    assert not a.trades[0]["delayed"]


def test_two_next_close_sleeves_buy_daily_without_reusing_close_proceeds():
    from tenam_bins_open_0940_research import combine_sleeves
    a=Account("bin_p00_next_close","case","next_close",False,0.,cash=.5,sleeve=0)
    b=Account("bin_p00_next_close","case","next_close",False,0.,cash=.5,sleeve=1)
    dates=pd.to_datetime(["2024-01-02","2024-01-03","2024-01-04"])
    for i,(morning,closing) in enumerate([(10.,11.),(12.,13.),(14.,15.)]):
        q=quote(price=morning,e_close=closing,d_close=closing)
        for ac in [a,b]:
            ac.process({q["htsc_code"]:q},[q],dates[i],i,i%2==ac.sleeve)
    c=combine_sleeves(a.name,"bin_p00","next_close",[a,b])
    assert [p["bought"] for p in c.daily]==[1,1,1]
    assert c.daily[0]["nav"]==pytest.approx(.55+.5)
    assert c.daily[1]["nav"]==pytest.approx(.65+.5*13/12)
    assert c.daily[2]["nav"]==pytest.approx(.65*15/14+.5*15/12)
    assert len(a.trades)==1 and len(b.trades)==1
    assert a.positions["000001.SZ"]["cost"]==pytest.approx(.65)
    assert b.cash==pytest.approx(.625)
    assert all(p["cash"]>=0 for p in c.daily)


def test_next_close_blocked_exit_retains_own_sleeve_cash():
    a=Account("case","case","next_close",False,0.,cash=.5)
    q=quote(price=10.)
    d=pd.Timestamp("2024-01-02")
    a.process({q["htsc_code"]:q},[q],d,0,True)
    blocked=quote(price=9.,e_close=9.,e_high=9.,e_low=9.,d_close=9.)
    a.process({q["htsc_code"]:blocked},[],d+pd.Timedelta(days=1),1,False)
    assert not a.trades and a.cash==pytest.approx(0.)
    a.process({q["htsc_code"]:q},[],d+pd.Timedelta(days=2),2,False)
    assert a.trades[0]["delayed"] and a.trades[0]["holding_sessions"]==2


@pytest.mark.parametrize("mode,expected",[("next_open",10.7),("next_0940",10.8)])
def test_new_exit_times_use_previous_days_position_and_exact_price(mode,expected):
    a=Account("test","test",mode,False,0.)
    q=quote(d_open=10.1,o_close=10.1,o_open=10.1,o_volume=1000,t_close=10.2,t_high=10.22,t_volume=1000)
    a.process({q["htsc_code"]:q},[q],pd.Timestamp("2024-01-02"),0,True)
    assert not a.trades and a.positions[q["htsc_code"]]["entry_raw"]==10.6
    a.sell({q["htsc_code"]:q},pd.Timestamp("2024-01-02"),0,"o" if mode=="next_open" else "t")
    assert not a.trades
    nxt=quote(d_open=10.7,o_close=10.7,o_open=10.7,o_volume=1000,
              t_close=10.8,t_high=10.82,t_low=10.78,t_volume=1000,s_close=10.9,e_close=11.,d_close=11.)
    a.process({q["htsc_code"]:nxt},[],pd.Timestamp("2024-01-03"),1,False)
    assert len(a.trades)==1 and a.trades[0]["exit_raw"]==expected
    assert a.trades[0]["holding_sessions"]==1 and not a.trades[0]["delayed"]
    assert a.cash==pytest.approx(expected/10.6)


def test_0940_missing_or_zero_quote_does_not_sell_at_1000_instead():
    a=Account("test","test","next_0940",False,0.)
    q=quote(t_close=10.6,t_high=10.62,t_volume=1000)
    a.process({q["htsc_code"]:q},[q],pd.Timestamp("2024-01-02"),0,True)
    unavailable=quote(t_close=10.7,t_high=10.72,t_volume=0,s_close=11.,s_volume=1000)
    a.process({q["htsc_code"]:unavailable},[],pd.Timestamp("2024-01-03"),1,False)
    assert not a.trades and len(a.blocked)==1
    available=quote(t_close=10.8,t_high=10.82,t_volume=1000)
    a.process({q["htsc_code"]:available},[],pd.Timestamp("2024-01-04"),2,False)
    assert a.trades[0]["exit_raw"]==10.8 and a.trades[0]["delayed"]


def test_open_limit_down_cannot_use_later_minute_high_as_open_liquidity():
    a=Account("test","test","next_open",False,0.)
    q=quote()
    a.process({q["htsc_code"]:q},[q],pd.Timestamp("2024-01-02"),0,True)
    locked=quote(d_open=9.,o_close=9.,o_open=9.,o_high=9.5,o_bar_high=9.5,o_volume=1000)
    a.process({q["htsc_code"]:locked},[],pd.Timestamp("2024-01-03"),1,False)
    assert not a.trades and a.blocked[0]["reason"]=="suspected_limit_down"


def test_0940_limit_down_retries_only_next_market_day_same_clock():
    a=Account("test","test","next_0940",False,0.)
    q=quote()
    a.process({q["htsc_code"]:q},[q],pd.Timestamp("2024-01-02"),0,True)
    locked=quote(t_close=9.,t_high=9.,t_volume=1000,s_close=10.8)
    a.process({q["htsc_code"]:locked},[],pd.Timestamp("2024-01-03"),1,False)
    assert not a.trades and a.blocked[0]["reason"]=="suspected_limit_down"


def test_opening_minute_and_daily_price_mismatch_is_not_filled():
    a=Account("test","test","next_open",False,0.)
    q=quote()
    a.process({q["htsc_code"]:q},[q],pd.Timestamp("2024-01-02"),0,True)
    bad=quote(d_open=10.7,o_close=10.7,o_open=10.8,o_volume=1000)
    a.process({q["htsc_code"]:bad},[],pd.Timestamp("2024-01-03"),1,False)
    assert not a.trades and a.blocked[0]["reason"]=="opening_quote_mismatch"


def test_0940_sale_cash_can_fund_new_1001_buy():
    a=Account("test","test","next_0940",False,0.)
    q=quote()
    a.process({q["htsc_code"]:q},[q],pd.Timestamp("2024-01-02"),0,True)
    nxt=quote(t_close=10.8,t_high=10.82,t_volume=1000,b_open=10.9,b_high=10.92,b_low=10.88)
    a.process({q["htsc_code"]:nxt},[nxt],pd.Timestamp("2024-01-03"),1,True)
    assert len(a.trades)==1 and a.positions[q["htsc_code"]]["entry_index"]==1
    assert a.positions[q["htsc_code"]]["cost"]==pytest.approx(10.8/10.6)
