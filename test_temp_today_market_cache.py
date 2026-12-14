# -*- coding: utf-8 -*-
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent
MODULE_PATH = ROOT / "可视化" / "temp_today_market_cache.py"


def load_module():
    spec = importlib.util.spec_from_file_location("temp_today_market_cache_test", MODULE_PATH)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def test_minute_volume_uses_delta_between_cumulative_minute_closes(tmp_path):
    module = load_module()
    db_path = tmp_path / "market_cache.sqlite"
    rows = []
    for ts, price, volume, pvolume, amount in (
        ("2026-07-17 09:30:10", 10.0, 10.0, 1_000.0, 10_000.0),
        ("2026-07-17 09:31:10", 10.1, 25.0, 2_500.0, 25_000.0),
        ("2026-07-17 09:32:10", 10.2, 40.0, 4_000.0, 41_000.0),
    ):
        rows.append({
            "htsc_code": "000001.SZ",
            "ts": ts,
            "last_price": price,
            "amount": amount,
            "volume": volume,
            "pvolume": pvolume,
        })
    module.upsert_tick_snapshots(db_path, rows)

    bars = module.query_today_minute_bars(
        db_path,
        "000001.SZ",
        module._ts_to_epoch("2026-07-17 09:30:00"),
        module._ts_to_epoch("2026-07-17 09:32:59"),
    )

    assert [bar["volume"] for bar in bars] == [0.0, 1_500.0, 1_500.0]
    assert [bar["amount"] for bar in bars] == [0.0, 15_000.0, 16_000.0]

    partial = module.query_today_minute_bars(
        db_path,
        "000001.SZ",
        module._ts_to_epoch("2026-07-17 09:31:00"),
        module._ts_to_epoch("2026-07-17 09:32:59"),
    )
    assert [bar["volume"] for bar in partial] == [1_500.0, 1_500.0]


@pytest.mark.parametrize("overrides", [
    {"open": 0.0, "high": 0.0, "low": 0.0},
    {"open": None},
    {"high": 0.0},
    {"low": -1.0},
    {"low": float("nan")},
    {"high": float("inf")},
    {"last_price": float("inf")},
    {"high": 19.0},
    {"low": 21.0},
])
def test_daily_bar_rejects_unformed_ohlc_without_discarding_quote(tmp_path, overrides):
    module = load_module()
    db_path = tmp_path / "market_cache.sqlite"
    quote = {"htsc_code": "300702.SZ", "ts": "2026-11-17 09:20:00",
             "open": 20.14, "high": 20.48, "low": 19.87,
             "last_price": 20.19, "pvolume": 0.0, **overrides}
    module.upsert_tick_snapshot(db_path, quote)
    start = module._day_start_epoch("2026-11-17")

    assert module.query_today_daily_bar(db_path, "300702.SZ", start, start + 86399) == []
    assert module.query_latest_quote(db_path, "300702.SZ") is not None


def test_daily_bar_appears_when_opening_quote_becomes_valid(tmp_path):
    module = load_module()
    db_path = tmp_path / "market_cache.sqlite"
    quote = {"htsc_code": "300702.SZ", "ts": "2026-11-17 09:20:00",
             "open": 0.0, "high": 0.0, "low": 0.0,
             "last_price": 20.19, "pvolume": 0.0}
    module.upsert_tick_snapshot(db_path, quote)
    start = module._day_start_epoch("2026-11-17")
    assert module.query_today_daily_bar(db_path, "300702.SZ", start, start + 86399) == []

    module.upsert_tick_snapshot(db_path, {**quote, "ts": "2026-11-17 09:30:00",
                                        "open": 20.22, "high": 20.22, "low": 20.22,
                                        "last_price": 20.22, "pvolume": 1200.0})
    bars = module.query_today_daily_bar(db_path, "300702.SZ", start, start + 86399)
    assert bars == [{"time": start, "open": 20.22, "high": 20.22, "low": 20.22,
                     "close": 20.22, "volume": 1200.0}]
    assert module.query_today_daily_bar(db_path, "300702.SZ", start - 86400, start - 1) == []
    # 只读接口不得覆盖正式日线，也不得影响昨收等原始行情字段。
    formal = {**bars[0], "close": 20.25, "high": 20.25}
    assert module.merge_bars_with_parquet_priority([formal], bars) == [formal]
