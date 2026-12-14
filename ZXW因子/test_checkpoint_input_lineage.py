import sys
from pathlib import Path
import pandas as pd
import pytest
sys.path.append(str(Path(__file__).resolve().parent))
from 因子热缓存管理 import market_input_prefixes,verify_market_input_prefixes


def write_prices(path, rows):
    path.parent.mkdir(parents=True,exist_ok=True)
    df=pd.DataFrame(rows,columns=["htsc_code","time","close"])
    df["time"]=pd.to_datetime(df["time"])
    for name in ["open","high","low"]:df[name]=df.close
    df["volume"]=100.0;df.to_parquet(path,index=False)


def test_append_and_new_stock_do_not_invalidate_existing_seed(tmp_path):
    market=tmp_path/"market";path=market/"year=2026/month=11/merged.parquet"
    original=[("A","2026-11-18",12.0),("A","2026-11-19",12.1)]
    write_prices(path,original)
    options=dict(market_bases=[market],adjustment_base=tmp_path/"adj",segments_path=tmp_path/"segments.parquet")
    source=market_input_prefixes(**options,through_date="2026-11-19")
    write_prices(path,original+[("A","2026-11-20",12.2),("NEW","2026-11-18",8.1)])
    verify_market_input_prefixes(source,**options,cached_codes=["A"])
    write_prices(path,[("A","2026-11-18",12.01),original[1]])
    with pytest.raises(ValueError,match="A"):
        verify_market_input_prefixes(source,**options,cached_codes=["A"])


def test_future_segment_end_does_not_change_consumed_adjustments(tmp_path):
    segments=tmp_path/"segments.parquet"
    columns=["htsc_code","begin_date","end_date","xdy"]
    def write(rows):
        frame=pd.DataFrame(rows,columns=columns)
        for key in ["begin_date","end_date"]:frame[key]=pd.to_datetime(frame[key])
        frame.to_parquet(segments,index=False)
    write([("A","2020-01-01","2099-01-01",1.2)])
    options=dict(market_bases=[],adjustment_base=tmp_path/"adj",segments_path=segments)
    source=market_input_prefixes(**options,through_date="2026-11-19")
    write([("A","2020-01-01","2026-12-01",1.2),("A","2026-12-01","2099-01-01",1.3)])
    verify_market_input_prefixes(source,**options,cached_codes=["A"])


def test_distinct_entrypoints_do_not_overwrite_source_catalog(tmp_path):
    from 因子热缓存管理 import commit_independent_input_contract,load_independent_input_contract
    market=tmp_path/"market"
    write_prices(market/"year=2026/month=11/merged.parquet",[("A","2026-11-20",12.)])
    options=dict(market_bases=[market],adjustment_base=tmp_path/"adj",segments_path=tmp_path/"segments.parquet")
    source=market_input_prefixes(**options,through_date="2026-11-20")
    paths=[]
    for name in ["pure_incremental_enabled","daily_incremental_enabled"]:
        path=tmp_path/(name+".json")
        gate=commit_independent_input_contract(path,{"status":"verified"},source,
            **options,target_date="2026-11-20",codes=["A"])
        paths.append(gate["source_catalog"])
    assert paths[0]!=paths[1]
    for name in ["pure_incremental_enabled","daily_incremental_enabled"]:
        gate,restored=load_independent_input_contract(tmp_path/(name+".json"),**options)
        assert restored==source


@pytest.mark.parametrize("scenario", ["extension", "month_extension", "future_event", "past_multiplier", "past_end", "past_begin", "missing_code"])
def test_inclusive_segment_tail_preserves_consumed_prefix_guard(tmp_path, scenario):
    segments=tmp_path/"segments.parquet"
    def write(rows):
        frame=pd.DataFrame(rows,columns=["htsc_code","begin_date","end_date","xdy"])
        for key in ["begin_date","end_date"]:frame[key]=pd.to_datetime(frame[key])
        frame.to_parquet(segments,index=False)
    options=dict(market_bases=[],adjustment_base=tmp_path/"adj",segments_path=segments)
    original=[("A","2020-01-01","2026-11-20",1.2)]
    write(original)
    source=market_input_prefixes(**options,through_date="2026-11-20")
    changed=[("A","2020-01-01","2026-11-23",1.2)]
    if scenario=="month_extension":changed=[("A","2020-01-01","2026-12-01",1.2)]
    elif scenario=="future_event":changed=original+[("A","2026-11-23","2026-11-23",1.3)]
    elif scenario=="past_multiplier":changed=[("A","2020-01-01","2026-11-23",1.21)]
    elif scenario=="past_end":changed=[("A","2020-01-01","2026-11-19",1.2)]
    elif scenario=="past_begin":changed=[("A","2020-01-02","2026-11-23",1.2)]
    elif scenario=="missing_code":changed=[("B","2020-01-01","2026-11-23",1.2)]
    write(changed)
    if scenario in {"extension","month_extension","future_event"}:
        verify_market_input_prefixes(source,**options,cached_codes=["A"])
    else:
        with pytest.raises(ValueError,match="A"):
            verify_market_input_prefixes(source,**options,cached_codes=["A"])
