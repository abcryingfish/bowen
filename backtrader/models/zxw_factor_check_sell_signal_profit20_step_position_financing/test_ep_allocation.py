"""独立测试仓位取整、E/P聚合、日历滞后；不访问生产库。"""
import sys
from pathlib import Path

import duckdb
import pandas as pd
import pytest

BT_DIR = Path(__file__).resolve().parents[2]
if str(BT_DIR) not in sys.path:
    sys.path.append(str(BT_DIR))
from models.zxw_factor_check_sell_signal_profit20_step_position_financing.ep_allocation import (
    aggregate_ep, align_schedule, linear_grid, load_ep_schedule,
)


@pytest.mark.parametrize("ep,target", [(-.1,.5),(.04,.5),(.05,.62),(.06,.76),(.07,.88),(.08,1),(.2,1),(.0408,.52)])
def test_linear_original_grid(ep, target):
    assert linear_grid(ep) == target


@pytest.mark.parametrize("ep", [float("nan"), float("inf"), -float("inf")])
def test_invalid_ep_does_not_become_low_exposure(ep):
    with pytest.raises(ValueError):
        linear_grid(ep)


def test_aggregate_includes_losses_and_excludes_missing_profit_from_both_sums():
    frame = pd.DataFrame({"htsc_code":list("abcde"),"time":pd.Timestamp("2026-01-02"),
                          "total_market_val":[100.,300.,50.,50.,100.],
                          "net_profit_parent_ttm":[10.,15.,-5.,0.,None]})
    with duckdb.connect() as con:
        con.register("v",frame)
        row=aggregate_ep(con).iloc[0]
        assert row.ep==pytest.approx(20/500)
        assert row.valid_count==4 and row.loss_count==1
        con.unregister("v");con.register("v",pd.concat([frame,frame.iloc[:1]]))
        with pytest.raises(ValueError,match="重复键"):aggregate_ep(con)


def test_only_immediate_previous_market_day_and_half_grid():
    daily=pd.DataFrame({"signal_date":pd.to_datetime(["2026-01-02","2026-01-05","2026-01-06"]),
                        "ep":[.04,.06,.08]})
    result=align_schedule(daily,["2026-01-02","2026-01-05","2026-01-06"],["2026-01-05","2026-01-06"],timing="previous_close")
    assert list(result.target_exposure)==[1.,1.52]
    assert list(result.signal_date.dt.strftime("%Y-%m-%d"))==["2026-01-02","2026-01-05"]
    with pytest.raises(ValueError,match="缺少所需交易日"):
        align_schedule(daily.iloc[[0,2]],["2026-01-02","2026-01-05","2026-01-06"],["2026-01-06"],timing="previous_close")
    with pytest.raises(ValueError,match="重复日期"):
        align_schedule(pd.concat([daily,daily.iloc[:1]]),daily.signal_date,["2026-01-05"])


def test_partition_loader_scope_announcement_guard_and_no_double_lag(tmp_path):
    vroot=tmp_path/"valuation";croot=tmp_path/"daily"
    vd=vroot/"year=2026"/"month=01";vd.mkdir(parents=True)
    cd=croot/"year=2026"/"month=01";cd.mkdir(parents=True)
    data=pd.DataFrame({"time":pd.to_datetime(["2026-01-02"]*3+["2026-01-05"]*3),
        "htsc_code":["600000.SH","000001.SZ","430047.BJ"]*2,
        "total_market_val":[100.,100.,1000.]*2,"net_profit_parent_ttm":[10.,-2.,100.,15.,-3.,100.],
        "income_announce_date":pd.Timestamp("2025-10-30"),"capital_announce_date":pd.Timestamp("2025-10-30")})
    data.to_parquet(vd/"merged.parquet",index=False)
    pd.DataFrame({"time":pd.to_datetime(["2026-01-02","2026-01-05","2026-01-06"])}).to_parquet(cd/"merged.parquet",index=False)
    out,meta=load_ep_schedule(["2026-01-02","2026-01-05"],valuation_root=vroot,calendar_root=croot)
    assert list(out.ep)==pytest.approx([.04,.06])
    assert list(out.target_exposure)==[1.,1.52]
    assert meta["future_announcement_rows"]==0
    assert list(out.signal_date)==list(out.execution_date)
    with pytest.raises(ValueError,match="缺少所需交易日"):
        load_ep_schedule(["2026-01-06"],valuation_root=vroot,calendar_root=croot)
    data.loc[0,"income_announce_date"]=pd.Timestamp("2026-01-04")
    data.to_parquet(vd/"merged.parquet",index=False)
    with pytest.raises(ValueError,match="公告日"):
        load_ep_schedule(["2026-01-05"],valuation_root=vroot,calendar_root=croot)
