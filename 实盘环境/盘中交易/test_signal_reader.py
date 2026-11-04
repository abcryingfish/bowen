from __future__ import annotations

import sqlite3
from pathlib import Path

import signal_reader


def _create_signal_db(path: Path, rows: list[tuple[str, str, str, str]]) -> None:
    with sqlite3.connect(path) as con:
        con.execute(
            """
            CREATE TABLE first_hits (
                trading_day TEXT NOT NULL,
                htsc_code TEXT NOT NULL,
                signal_name TEXT NOT NULL,
                signal_time TEXT NOT NULL,
                source_tick_ts TEXT,
                last_price REAL,
                PRIMARY KEY (trading_day, htsc_code, signal_name)
            )
            """
        )
        con.executemany(
            """
            INSERT INTO first_hits
                (trading_day, htsc_code, signal_name, signal_time)
            VALUES (?, ?, ?, ?)
            """,
            rows,
        )


def test_all_signal_reads_are_limited_to_local_today(tmp_path, monkeypatch):
    today = "2026-10-26"
    db = tmp_path / "signal_hits.sqlite"
    today_rows = [
        (today, f"{600000 + i:06d}.SH", "total_buy_signal", f"{today} 10:{i % 60:02d}:00")
        for i in range(101)
    ]
    today_rows[0] = (today, "600000.SH", "total_buy_signal", f"{today} 10:01:00")
    _create_signal_db(
        db,
        today_rows + [("2026-10-23", "600000.SH", "sell_factor_1_5_120", "2026-10-23 14:30:00")],
    )
    monkeypatch.setattr(signal_reader, "SIGNAL_HITS_DB", db)
    monkeypatch.setattr(signal_reader, "_local_today", lambda: today)

    assert {row["trading_day"] for row in signal_reader.read_today_signals()} == {today}
    assert signal_reader.read_today_signals("2026-10-23") == []
    assert [row["trading_day"] for row in signal_reader.signals_for_code("600000.SH", 30)] == [today]

    summary = signal_reader.latest_signals_summary()
    assert summary["trading_day"] == today
    assert summary["total"] == 101
    assert len(summary["latest"]) == 101
    assert {row["trading_day"] for row in summary["latest"]} == {today}


def test_no_today_rows_does_not_fall_back_to_previous_day(tmp_path, monkeypatch):
    today = "2026-10-26"
    db = tmp_path / "signal_hits.sqlite"
    _create_signal_db(
        db,
        [("2026-10-23", "600000.SH", "total_buy_signal", "2026-10-23 10:01:00")],
    )
    monkeypatch.setattr(signal_reader, "SIGNAL_HITS_DB", db)
    monkeypatch.setattr(signal_reader, "_local_today", lambda: today)

    assert signal_reader.read_today_signals() == []
    assert signal_reader.signals_for_code("600000.SH", 30) == []
    assert signal_reader.latest_signals_summary() == {
        "trading_day": today,
        "total": 0,
        "by_signal": [],
        "latest": [],
    }
