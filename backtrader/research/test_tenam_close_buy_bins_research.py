# -*- coding: utf-8 -*-
"""收盘信号、三种次日退出与资金连续性的手算验证。"""
from pathlib import Path
import sys
import pandas as pd
import pytest

sys.path.append(str(Path(__file__).resolve().parent))
from tenam_close_buy_bins_research import Account, BANDS, signal_mask, max_drawdown, load_adjustment_events, calculate_forward_returns


def quote(code="000001.SZ", **changes):
    q=dict(htsc_code=code,d_open=9.5,d_close=9.6,d_volume=100000.,
           o_close=9.5,o_open=9.5,o_high=9.5,o_bar_high=9.8,o_volume=1000.,
           s_close=9.55,s_high=9.57,s_low=9.53,s_volume=1000.,
           b_open=9.56,b_high=9.58,b_low=9.54,b_volume=1000.,
           e_close=9.6,e_high=9.62,e_low=9.58,e_volume=1000.,
           adj=1.,prev_ref=10.,signal_return=-.04)
    q.update(changes)
    return q


def step(a,q,date,index,allow=True):
    a.process({q["htsc_code"]:q},[q],pd.Timestamp(date),index,allow)


def test_signal_bounds_are_left_closed_right_open():
    f=pd.DataFrame(dict(signal_return=[-.05,-.03,-.050001,-.029999,-.04,-.04],d_volume=[1,1,1,1,0,float('nan')]))
    assert signal_mask(f).tolist()==[True,False,False,False,False,False]


@pytest.mark.parametrize("mode,expected",[("next_open",9.7),("next_10",9.8),("next_close",9.9)])
def test_three_exit_prices_and_no_same_day_exit(mode,expected):
    a=Account(mode,mode,mode,False,0.)
    step(a,quote(),"2024-01-02",0)
    assert not a.trades and a.positions["000001.SZ"]["entry_raw"]==9.6
    assert a.value()==pytest.approx(1.)
    nxt=quote(d_open=9.7,o_close=9.7,o_open=9.7,o_high=9.7,s_close=9.8,s_high=9.82,
              d_close=9.9,e_close=9.9,e_high=9.92)
    step(a,nxt,"2024-01-03",1,False)
    assert len(a.trades)==1 and not a.positions
    assert a.trades[0]["exit_raw"]==expected
    assert a.trades[0]["holding_sessions"]==1 and not a.trades[0]["delayed"]
    assert a.value()==pytest.approx(expected/9.6)


def test_entry_uses_close_minute_volume_not_1001_volume():
    a=Account("a","a","next_10",False,0.)
    q=quote(e_volume=0,b_volume=1000)
    step(a,q,"2024-01-02",0)
    assert not a.positions and a.cash==1.
    q=quote(e_volume=1000,b_volume=0)
    step(a,q,"2024-01-03",1)
    assert a.positions and a.cash==pytest.approx(0.)


def test_next_close_reinvestment_is_after_old_position_sale():
    a=Account("a","a","next_close",False,0.)
    step(a,quote(),"2024-01-02",0)
    step(a,quote(d_close=9.9,e_close=9.9,e_high=9.92),"2024-01-03",1)
    assert len(a.trades)==1 and len(a.positions)==1
    pos=a.positions["000001.SZ"]
    assert pos["entry_index"]==1 and pos["entry_raw"]==9.9
    assert pos["cost"]==pytest.approx(9.9/9.6)
    assert a.cash==pytest.approx(0.)


def test_next_10_does_not_sell_new_close_position_in_same_session():
    a=Account("a","a","next_10",False,0.)
    step(a,quote(),"2024-01-02",0)
    assert not a.trades
    step(a,quote(s_close=9.8,s_high=9.82,e_close=9.7,d_close=9.7),"2024-01-03",1)
    assert a.trades[0]["exit_raw"]==9.8
    assert a.positions["000001.SZ"]["entry_raw"]==9.7


def test_limit_down_at_open_is_blocked_even_if_minute_later_trades_higher():
    a=Account("a","a","next_open",False,0.)
    step(a,quote(),"2024-01-02",0)
    blocked=quote(d_open=9.,o_close=9.,o_open=9.,o_high=9.,o_bar_high=9.5)
    step(a,blocked,"2024-01-03",1,False)
    assert not a.trades and a.blocked[0]["reason"]=="suspected_limit_down"
    step(a,quote(d_open=9.2,o_close=9.2,o_open=9.2,o_high=9.2),"2024-01-04",2,False)
    assert a.trades[0]["holding_sessions"]==2 and a.trades[0]["delayed"]


@pytest.mark.parametrize("overrides,reason",[({"o_volume":0},"zero_volume"),({"o_open":9.8},"opening_quote_mismatch")])
def test_bad_opening_quote_does_not_use_later_day_information(overrides,reason):
    a=Account("a","a","next_open",False,0.)
    step(a,quote(),"2024-01-02",0)
    step(a,quote(**overrides),"2024-01-03",1,False)
    assert not a.trades and a.blocked[0]["reason"]==reason


def test_blocked_close_keeps_cash_unavailable_for_new_stock():
    a=Account("a","a","next_close",False,0.)
    step(a,quote(),"2024-01-02",0)
    locked=quote(e_close=9.,e_high=9.,e_low=9.,d_close=9.)
    new=quote("000002.SZ")
    a.process({locked["htsc_code"]:locked,new["htsc_code"]:new},[new],pd.Timestamp("2024-01-03"),1,True)
    assert not a.trades and set(a.positions)=={"000001.SZ"} and a.cash==pytest.approx(0.)


def test_failed_buy_does_not_reallocate_slot_to_other_stock():
    a=Account("a","a","next_close",False,0.)
    good,bad=quote(),quote("000002.SZ",e_volume=0.)
    assert a.buy([good,bad],{},pd.Timestamp("2024-01-02"),0)==1
    assert a.cash==pytest.approx(.5)


def test_corporate_action_does_not_create_fake_overnight_loss():
    a=Account("a","a","next_open",False,0.)
    step(a,quote(e_close=10.,d_close=10.),"2024-01-02",0)
    split=quote(d_open=5.,o_close=5.,o_open=5.,o_high=5.,adj=2.,prev_ref=5.)
    step(a,split,"2024-01-03",1,False)
    assert a.value()==pytest.approx(1.) and a.trades[0]["net_return"]==pytest.approx(0.)


def test_raw_adjustment_effective_date_is_next_calendar_day(tmp_path):
    import duckdb
    p=tmp_path/"e.parquet"
    pd.DataFrame(dict(htsc_code=["000001.SZ"],event_date=[pd.Timestamp("2024-01-02")],dr=[2.])).to_parquet(p,index=False)
    c=duckdb.connect();load_adjustment_events(c,[p])
    row=c.execute('SELECT date,adj FROM events').fetchone()
    assert str(row[0])=='2024-01-03' and row[1]==pytest.approx(2.)
    c.close()


def test_small_capital_is_not_artificially_floored():
    a=Account("a","a","next_10",False,0.,cash=1e-22)
    step(a,quote(),"2024-01-02",0)
    step(a,quote(s_close=9.4,s_high=9.42),"2024-01-03",1,False)
    assert len(a.trades)==1 and a.value()/1e-22==pytest.approx(9.4/9.6)


def test_missing_market_day_does_not_jump_to_next_available_stock_day():
    a=Account("a","a","next_open",False,0.)
    step(a,quote(),"2024-01-02",0)
    a.process({},[],pd.Timestamp("2024-01-03"),1,False)
    assert not a.trades and len(a.blocked)==1
    step(a,quote(d_open=9.6,o_close=9.6,o_open=9.6,o_high=9.6),"2024-01-04",2,False)
    assert a.trades[0]["holding_sessions"]==2


def test_drawdown_starts_from_initial_cash():
    assert max_drawdown([.9,.8,1.1])==pytest.approx(-.2)


def test_minute_float_precision_does_not_create_artificial_close_nav():
    a=Account("a","a","next_close",False,0.)
    q=quote(d_close=9.6,e_close=9.600000381469727)
    step(a,q,"2024-01-02",0)
    assert a.value()==pytest.approx(1.,abs=1e-14)
    assert a.positions["000001.SZ"]["entry_raw"]==9.6
    step(a,q,"2024-01-03",1,False)
    assert a.cash==pytest.approx(1.,abs=1e-14)
    assert a.trades[0]["exit_raw"]==9.6 and a.trades[0]["net_return"]==pytest.approx(0.,abs=1e-14)


def test_forward_returns_use_next_market_day_and_keep_missing(tmp_path):
    cache=tmp_path/"cache";cache.mkdir()
    dates=pd.to_datetime(["2024-01-02","2024-01-03","2024-01-04"])
    rows=[]
    for i,d in enumerate(dates):
        rows.append(dict(quote(),date=d,signal_return=-.04 if i==0 else .2))
    rows.append(dict(quote("000002.SZ"),date=dates[0]))
    rows.append(dict(quote("000002.SZ"),date=dates[2],signal_return=.2))
    pd.DataFrame(rows).to_parquet(cache/"panel.parquet",index=False)
    stats=calculate_forward_returns(tmp_path,{"panels":["panel.parquet"]},list(dates))
    assert all(s["signals"]==2 and s["valid"]==1 and s["missing"]==1 for s in stats)
    f=pd.read_parquet(tmp_path/"forward_returns.parquet")
    assert f.next_date.nunique()==1 and f.next_date.iloc[0]==dates[1]


def test_twenty_bins_cover_all_edges_once_without_gaps_or_overlap():
    import numpy as np
    edges=np.arange(-10,11)/100
    f=pd.DataFrame(dict(signal_return=[*edges,-.10001,.10001,np.nan],d_volume=1.))
    masks=np.array([signal_mask(f,low,high,inc).to_numpy() for low,high,_,inc in BANDS.values()])
    assert len(BANDS)==20 and masks.sum(axis=0).tolist()==[1]*21+[0,0,0]
    assert masks[:,10].argmax()==10
    assert masks[:,19].argmax()==19 and masks[:,20].argmax()==19
    assert list(BANDS)[9]=='down01_00' and list(BANDS)[10]=='up00_01'


def test_closing_mismatch_prevents_sale_and_keeps_position():
    a=Account('a','a','next_close',False,0.)
    step(a,quote(),'2024-01-02',0)
    step(a,quote(e_close=9.8),'2024-01-03',1,False)
    assert not a.trades and a.blocked[0]['reason']=='closing_quote_mismatch'
    step(a,quote(),'2024-01-04',2,False)
    assert a.trades[0]['holding_sessions']==2


def test_closing_limit_up_rejects_buy_without_using_next_day():
    a=Account('a','a','next_10',False,0.)
    step(a,quote(d_close=11.,e_close=11.,e_low=11.,e_high=11.,signal_return=.1),'2024-01-02',0)
    assert not a.positions and a.cash==1.
    assert a.rejected_buys[0]['reason']=='suspected_limit_up_1500'


def test_cash_is_held_on_no_signal_day_and_last_day_does_not_reenter():
    a=Account('a','a','next_10',False,0.)
    q=quote()
    a.process({q['htsc_code']:q},[],pd.Timestamp('2024-01-02'),0,True)
    assert a.value()==1. and not a.positions
    step(a,q,'2024-01-03',1)
    step(a,q,'2024-01-04',2,False)
    assert len(a.trades)==1 and not a.positions
