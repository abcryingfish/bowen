"""5/20日动量：逐股真实K线预热、异常价格/复权缺失，以及局部写入保护。"""
from pathlib import Path
import importlib.util

import numpy as np
import pandas as pd
import pytest


@pytest.fixture(params=[5,20])
def configured(request,tmp_path,monkeypatch):
    count=request.param
    source=Path(__file__).with_name(f"生成{count}日动量因子.py")
    spec=importlib.util.spec_from_file_location(f"tested_short_momentum_{count}",source)
    module=importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module,"MARKET_BASE_DIR",tmp_path/"market")
    monkeypatch.setattr(module,"ADJ_FACTOR_DAILY_DIR",tmp_path/"adj/adj_factor_daily")
    monkeypatch.setattr(module,"ADJ_RAW_BASE_DIR",tmp_path/"raw")
    monkeypatch.setattr(module,"OUTPUT_DIR",tmp_path/"output")
    return module


def save_sources(module,market,events=None,segments=None):
    for month,frame in market.groupby(pd.DatetimeIndex(market.time).to_period("M")):
        path=module.MARKET_BASE_DIR/f"year={month.year}/month={month.month:02d}/merged.parquet"
        path.parent.mkdir(parents=True,exist_ok=True)
        frame.to_parquet(path,index=False)
    if events is None:
        events=pd.DataFrame({"htsc_code":pd.Series(dtype=str),"event_date":pd.Series(dtype="datetime64[ns]")})
    raw=module.ADJ_RAW_BASE_DIR/"year=2026/month=06/merged.parquet"
    raw.parent.mkdir(parents=True,exist_ok=True)
    events.to_parquet(raw,index=False)
    if segments is None:
        segments=pd.DataFrame({"htsc_code":pd.Series(dtype=str),"begin_date":pd.Series(dtype="datetime64[ns]"),"xdy":pd.Series(dtype=float)})
    target=module.ADJ_FACTOR_DAILY_DIR.parent/"adj_factor_segments.parquet"
    target.parent.mkdir(parents=True,exist_ok=True)
    segments.to_parquet(target,index=False)


def market_frame(dates):
    return pd.DataFrame({"htsc_code":"000001.SZ","time":dates,"close":100.+np.arange(len(dates))})


def load_result(module):
    return pd.concat([pd.read_parquet(p) for p in module.OUTPUT_DIR.glob("year=*/month=*/merged.parquet")],ignore_index=True).sort_values(["time","htsc_code"]).reset_index(drop=True)


def test_actual_market_dates_replace_fixed_calendar_budget(configured):
    module=configured
    dates=pd.DatetimeIndex([*pd.bdate_range("2026-06-01",periods=30),pd.Timestamp("2026-11-13")])
    raw=market_frame(dates)
    save_sources(module,raw)
    prices=module._load_adjusted_prices(dates[-1],dates[-1])
    assert len(prices)==module.MOMENTUM_BARS+1
    actual=module._compute_momentum(prices).iloc[-1,0]
    assert actual==raw.close.iloc[-1]/raw.close.iloc[-1-module.MOMENTUM_BARS]-1.


def test_invalid_endpoints_are_unknown_but_valid_zero_return_is_zero(configured):
    module=configured
    dates=pd.bdate_range("2026-06-01",periods=module.MOMENTUM_BARS+3)
    prices=pd.DataFrame({"A":100.,"B":100.,"C":100.,"D":100.},index=dates)
    prices.loc[dates[-1],"A"]=0.
    prices.loc[dates[-1-module.MOMENTUM_BARS],"B"]=0.
    prices.loc[dates[-1],"C"]=np.inf
    result=module._compute_momentum(prices)
    assert result.loc[dates[-1],["A","B","C"]].isna().all()
    assert result.at[dates[-1],"D"]==0.
    assert not np.isinf(result.to_numpy()).any()


def test_absent_bar_skips_only_its_stock_while_bad_field_keeps_position(configured):
    module=configured
    dates=pd.bdate_range("2026-06-01",periods=module.MOMENTUM_BARS+2)
    prices=pd.DataFrame({"A":np.arange(len(dates))+100.,"B":100.},index=dates)
    prices.loc[dates[1],"A"]=np.nan
    observed=pd.DataFrame(True,index=dates,columns=prices.columns)
    damaged=module._compute_momentum(prices,observed_bars=observed)
    assert pd.isna(damaged.iloc[-1]["A"])
    observed.loc[dates[1],"A"]=False
    actual=module._compute_momentum(prices,observed_bars=observed)
    assert actual.iloc[-1]["A"]==prices.iloc[-1]["A"]/prices.iloc[0]["A"]-1.
    assert pd.isna(actual.loc[dates[1],"A"])
    assert actual.iloc[-1]["B"]==0.


def test_equal_event_ratios_compound_and_no_event_keeps_identity(configured):
    module=configured
    dates=pd.bdate_range("2026-06-01",periods=35)
    raw=market_frame(dates)
    raw=pd.concat([raw,raw.assign(htsc_code="000002.SZ")],ignore_index=True)
    begin=dates[[5,10]]
    events=pd.DataFrame({"htsc_code":["000001.SZ"]*2,"event_date":begin-pd.Timedelta(days=1)})
    segments=pd.DataFrame({"htsc_code":["000001.SZ"]*2,"begin_date":begin,"xdy":[2.,2.]})
    save_sources(module,raw,events,segments)
    actual=module._load_adjusted_prices(dates[0],dates[-1])
    assert actual.at[dates[4],"000001.SZ"]==104.
    assert actual.at[dates[5],"000001.SZ"]==105.*2
    assert actual.at[dates[10],"000001.SZ"]==110.*4
    assert actual.at[dates[10],"000002.SZ"]==110.


@pytest.mark.parametrize("invalid_segment",[False,True])
def test_known_event_gap_or_invalid_ratio_never_falls_back_raw(configured,invalid_segment):
    module=configured
    dates=pd.bdate_range("2026-06-01",periods=35)
    raw=market_frame(dates)
    events=pd.DataFrame({"htsc_code":["000001.SZ"],"event_date":[dates[8]-pd.Timedelta(days=1)]})
    segments=None
    if invalid_segment:
        segments=pd.DataFrame({"htsc_code":["000001.SZ"],"begin_date":[dates[8]],"xdy":[-1.]})
    save_sources(module,raw,events,segments)
    actual=module._load_adjusted_prices(dates[0],dates[-1])
    assert actual.iloc[:8,0].notna().all()
    assert actual.iloc[8:,0].isna().all()


def test_real_file_full_incremental_and_null_overwrite(configured):
    module=configured
    dates=pd.bdate_range("2026-06-01",periods=60)
    raw=market_frame(dates)
    save_sources(module,raw)
    module.rebuild_factor(start_date=dates[0],end_date=dates[-1])
    full=load_result(module)
    day=dates[-5]
    module.rebuild_factor(start_date=day,end_date=dates[-1])
    pd.testing.assert_frame_equal(load_result(module),full,check_exact=True)
    raw.loc[raw.time.eq(day),"close"]=0.
    save_sources(module,raw)
    module.rebuild_factor(start_date=day,end_date=day)
    changed=load_result(module)
    assert changed.loc[changed.time.eq(day),"value"].isna().all()
    pd.testing.assert_frame_equal(changed[changed.time.ne(day)].reset_index(drop=True),
                                  full[full.time.ne(day)].reset_index(drop=True),check_exact=True)


def test_code_subset_preserves_unselected_stocks_and_outside_dates(configured):
    module = configured
    dates = pd.bdate_range("2026-06-01", periods=60)
    raw = market_frame(dates)
    raw = pd.concat([raw, raw.assign(htsc_code="000002.SZ")], ignore_index=True)
    save_sources(module, raw)
    module.rebuild_factor(start_date=dates[0], end_date=dates[-1])
    before = load_result(module)
    day = dates[-5]
    raw.loc[raw.time.eq(day), "close"] = 0.
    save_sources(module, raw)
    module.rebuild_factor(start_date=day, end_date=day, target_codes=["000001.sz"])
    after = load_result(module)
    selected = after.time.eq(day) & after.htsc_code.eq("000001.SZ")
    assert selected.sum() == 1 and after.loc[selected, "value"].isna().all()
    pd.testing.assert_frame_equal(after.loc[~selected].reset_index(drop=True),
                                  before.loc[~selected].reset_index(drop=True), check_exact=True)


def test_nonstock_only_subset_creates_no_factor_directory(configured):
    module = configured
    dates = pd.bdate_range("2026-06-01", periods=30)
    save_sources(module, market_frame(dates))
    result = module.rebuild_factor(start_date=dates[0], end_date=dates[-1], target_codes=["000001.SH"])
    assert result["rows"] == 0 and not module.OUTPUT_DIR.exists()


def test_loader_backfills_each_stock_across_long_no_bar_gap(configured):
    module=configured
    dates=pd.bdate_range("2026-06-01",periods=90)
    a=market_frame(dates)
    a=a.loc[(a.index < module.MOMENTUM_BARS+4) | (a.index >= 88)].copy()
    b=market_frame(dates).assign(htsc_code="000002.SZ")
    save_sources(module,pd.concat([a,b],ignore_index=True))
    prices=module._load_adjusted_prices(dates[-1],dates[-1])
    actual=module._compute_momentum(prices).loc[dates[-1]]
    assert actual["000001.SZ"]==a.close.iloc[-1]/a.close.iloc[-1-module.MOMENTUM_BARS]-1
    assert actual["000002.SZ"]==b.close.iloc[-1]/b.close.iloc[-1-module.MOMENTUM_BARS]-1
    assert prices.attrs["observed_bars"].sum().eq(module.MOMENTUM_BARS+1).all()
    isolated=module._load_adjusted_prices(dates[-1],dates[-1],["000001.SZ"])
    assert isolated.columns.tolist()==["000001.SZ"]
    assert module._compute_momentum(isolated).loc[dates[-1],"000001.SZ"]==actual["000001.SZ"]


def test_no_bar_has_no_saved_row_but_bad_field_keeps_null(configured):
    module=configured
    dates=pd.bdate_range("2026-06-01",periods=60)
    a=market_frame(dates)
    absent,damaged=dates[-5],dates[-3]
    a=a.loc[a.time.ne(absent)].copy()
    a.loc[a.time.eq(damaged),"close"]=np.nan
    b=market_frame(dates).assign(htsc_code="000002.SZ")
    save_sources(module,pd.concat([a,b],ignore_index=True))
    module.rebuild_factor(start_date=dates[-10],end_date=dates[-1])
    saved=load_result(module)
    assert not (saved.time.eq(absent)&saved.htsc_code.eq("000001.SZ")).any()
    bad=saved.loc[saved.time.eq(damaged)&saved.htsc_code.eq("000001.SZ"),"value"]
    assert len(bad)==1 and pd.isna(bad.iloc[0])
    other=saved.loc[saved.time.eq(absent)&saved.htsc_code.eq("000002.SZ"),"value"]
    assert len(other)==1 and np.isfinite(other.iloc[0])
    before=saved.copy()
    module.rebuild_factor(start_date=dates[-4],end_date=dates[-1])
    pd.testing.assert_frame_equal(load_result(module),before,check_exact=True)


def test_ambiguous_nan_input_requires_observed_bar_mask(configured):
    module=configured
    dates=pd.bdate_range("2026-06-01",periods=module.MOMENTUM_BARS+2)
    prices=pd.DataFrame({"A":100.},index=dates)
    prices.iloc[1,0]=np.nan
    with pytest.raises(ValueError,match="真实K线掩码"):
        module._compute_momentum(prices)


def test_protected_only_request_never_reads_or_writes(configured,monkeypatch):
    module=configured
    def unexpected(*args,**kwargs):
        raise AssertionError("protected date must return before input/output")
    monkeypatch.setattr(module,"_load_adjusted_prices",unexpected)
    result=module.rebuild_factor(start_date="2016-01-01",end_date="2026-04-30")
    assert result["status"]=="protected_history_skipped"
    assert result["rows"]==0 and not module.OUTPUT_DIR.exists()


def test_cross_cutoff_uses_old_raw_warmup_and_preserves_old_factor_file(configured):
    module=configured
    dates=pd.bdate_range("2026-03-02",periods=75)
    save_sources(module,market_frame(dates))
    old=module.OUTPUT_DIR/"year=2026/month=04/merged.parquet"
    old.parent.mkdir(parents=True,exist_ok=True)
    pd.DataFrame({"time":[pd.Timestamp("2026-04-30")],"htsc_code":["000001.SZ"],"value":[999.]}).to_parquet(old,index=False)
    original=old.read_bytes()
    result=module.rebuild_factor(start_date="2026-04-01",end_date=dates[-1])
    assert result["start_date"]=="2026-05-01"
    assert old.read_bytes()==original
    saved=load_result(module)
    new=saved.loc[saved.time>pd.Timestamp("2026-04-30")]
    first=new.iloc[0]
    loc=dates.get_loc(first.time)
    assert first.value==(100.+loc)/(100.+loc-module.MOMENTUM_BARS)-1
