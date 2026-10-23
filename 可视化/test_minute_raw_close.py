from datetime import datetime, timezone

import pandas as pd
import pytest

import daily_adjustment_service as adjustment
import market_data_service as service


MODES = ["none", "forward_ratio", "backward_ratio", "forward_ordinary", "backward_ordinary"]


def _ts(day):
    return int(datetime.fromisoformat(day).replace(tzinfo=timezone.utc).timestamp())


@pytest.fixture
def daily_source(monkeypatch, tmp_path):
    partition = tmp_path / "year=2026" / "month=01"
    partition.mkdir(parents=True)
    pd.DataFrame({
        "htsc_code": ["000001.SZ"] * 2,
        "time": pd.to_datetime(["2026-01-01", "2026-01-05"]),
        "open": [10.0, 12.0], "high": [10.0, 12.0],
        "low": [10.0, 12.0], "close": [10.0, 12.0], "volume": [100.0, 120.0],
    }).to_parquet(partition / "merged.parquet", index=False)
    monkeypatch.setattr(service, "get_base_path_by_interval", lambda interval: str(tmp_path))
    monkeypatch.setattr(service, "is_index_market_code", lambda code: False)
    monkeypatch.setattr(service, "is_etf_market_code", lambda code: False)
    monkeypatch.setattr(service, "_get_cached_bar_time_boundaries", lambda *args: {})
    monkeypatch.setattr(service, "_supplement_bars_from_temp_today_cache", lambda params, bars, *args: bars)
    monkeypatch.setattr(adjustment, "_load_full_xdy_series_for_code", lambda *args, **kwargs: pd.Series(
        [1.0, 2.0], index=pd.to_datetime(["2026-01-01", "2026-01-02"])))
    monkeypatch.setattr(adjustment, "_load_raw_events_for_code", lambda *args, **kwargs: pd.DataFrame({
        "event_date": pd.to_datetime(["2026-01-02"]), "interest": [1.0],
        "stockBonus": [1.0], "stockGift": [0.0], "allotNum": [0.0], "allotPrice": [0.0],
    }))
    return tmp_path


@pytest.mark.parametrize("mode", MODES)
@pytest.mark.parametrize("source", ["disk", "temp_no_partitions", "temp_empty_query"])
def test_raw_close_survives_all_adjustments_and_data_sources(daily_source, monkeypatch, mode, source):
    start, end = _ts("2026-01-01"), _ts("2026-01-05")
    if source != "disk":
        start = end = _ts("2026-01-06")
        monkeypatch.setattr(service, "_supplement_bars_from_temp_today_cache", lambda *args: [{
            "time": start, "open": 12.0, "high": 12.0, "low": 12.0, "close": 12.0, "volume": 120.0,
        }])
        if source == "temp_no_partitions":
            monkeypatch.setattr(service, "build_partition_paths", lambda *args: [])
    result = service.query_market_bars("000001.SZ", "1day", start, end, adjust=mode)
    expected_raw = [10.0, 12.0] if source == "disk" else [12.0]
    assert [bar["raw_close"] for bar in result["bars"]] == expected_raw
    expected_close = {
        "none": [10.0, 12.0], "forward_ratio": [5.0, 12.0],
        "backward_ratio": [10.0, 24.0], "forward_ordinary": [4.5, 12.0],
        "backward_ordinary": [10.0, 25.0],
    }[mode]
    assert [bar["close"] for bar in result["bars"]] == (
        expected_close if source == "disk" else expected_close[-1:])


def test_fallback_query_excludes_clicked_day_and_returns_latest_prior_bar(daily_source):
    result = service.query_market_bars(
        "000001.SZ", "1day", _ts("2026-01-01"), _ts("2026-01-05") - 1,
        limit=1, adjust="none",
    )
    assert [(bar["time"], bar["close"]) for bar in result["bars"]] == [(_ts("2026-01-01"), 10.0)]
