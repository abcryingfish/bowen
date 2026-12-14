import json
import sqlite3
from contextlib import closing
from datetime import timedelta

import pytest

from test_intraday_signal_web import web, NOW, DAY, quote
from realtime_factor_core import FACTOR_FORMULA_VERSION


def test_snapshot_publishes_latest_zero_not_ever_hit(tmp_path):
    board = web.SignalBoard(tmp_path, clock=lambda: NOW)
    name = "total_buy_signal"
    for value in (1, 0):
        board._save_factor_snapshot(quotes=[quote()], selected=[name], finished=NOW,
                                    details=[("000001.SZ", name, value, value, "evaluated", value, {"mac_total": 3.0})])
    path = board.hits_db.parent / "factor_snapshots" / f"factor_snapshot_{DAY}.sqlite"
    with sqlite3.connect(path) as conn:
        values = json.loads(conn.execute("SELECT factors_json FROM stock_snapshots").fetchone()[0])
        assert values == {name: 0.0, "mac_total": 3.0}
        assert conn.execute("SELECT round_id FROM snapshot_meta").fetchone()[0] == 2
    assert not board.hits_db.exists()


def test_snapshot_selection_missing_and_pool_preserves_previous_values(tmp_path):
    board = web.SignalBoard(tmp_path, clock=lambda: NOW)
    buy, sell = "total_buy_signal", "sell_factor_1_5_120"
    details = [("000001.SZ", buy, None, 0, "missing_chip_state", None, {"chip_peak_score": None}),
               ("000001.SZ", sell, 1, 1, "evaluated", None, {}),
               ("000002.SZ", buy, 1, 1, "evaluated", None, {})]
    board._save_factor_snapshot(quotes=[quote(), quote(code="000002.SZ")], selected=[buy, sell], finished=NOW, details=details)
    board._save_factor_snapshot(quotes=[quote()], selected=[buy], finished=NOW, details=details)
    path = board.hits_db.parent / "factor_snapshots" / f"factor_snapshot_{DAY}.sqlite"
    with sqlite3.connect(path) as conn:
        rows = conn.execute("SELECT htsc_code,factors_json FROM stock_snapshots").fetchall()
    assert len(rows) == 2
    values = {code: json.loads(payload) for code, payload in rows}
    assert values["000001.SZ"] == {buy: None, sell: 1.0, "chip_peak_score": None}
    assert values["000002.SZ"] == {buy: 1.0}


def test_snapshot_rejects_wrong_day_before_write(tmp_path):
    board = web.SignalBoard(tmp_path, clock=lambda: NOW)
    with pytest.raises(ValueError, match="当日"):
        board._save_factor_snapshot(quotes=[quote(ts="2026-09-23 15:00:00")], selected=["total_buy_signal"], finished=NOW,
                                    details=[("000001.SZ", "total_buy_signal", 1, 1, "evaluated", None, {})])
    assert not (board.hits_db.parent / "factor_snapshots").exists()


def read_snapshot(board):
    path = board.hits_db.parent / "factor_snapshots" / f"factor_snapshot_{board.day}.sqlite"
    with closing(sqlite3.connect(path)) as conn:
        return {code: {"quote_at": tick, "values": json.loads(values), "times": json.loads(times)}
                for code, tick, values, times in conn.execute(
                    "SELECT htsc_code,quote_at,factors_json,factor_meta_json FROM stock_snapshots")}


def test_expired_quote_keeps_last_value_and_original_times(tmp_path):
    board = web.SignalBoard(tmp_path, clock=lambda: NOW)
    buy = "total_buy_signal"
    quotes = [quote(), quote(code="000002.SZ", ts=f"{DAY} 09:28:01")]
    details = [(q["htsc_code"], buy, 1, 1, "evaluated", None, {}) for q in quotes]
    board._save_factor_snapshot(quotes=web.fresh_quotes(quotes, NOW), selected=[buy], details=details, finished=NOW)
    before = read_snapshot(board)["000002.SZ"]
    later = NOW + timedelta(seconds=2)
    board._save_factor_snapshot(quotes=web.fresh_quotes(quotes, later), selected=[buy], details=details, finished=later)
    assert read_snapshot(board)["000002.SZ"] == before


def test_factor_times_survive_selection_change_and_restart(tmp_path):
    buy, sell = "total_buy_signal", "sell_factor_1_5_120"
    board = web.SignalBoard(tmp_path, clock=lambda: NOW)
    board._save_factor_snapshot(quotes=[quote()], selected=[buy, sell], finished=NOW,
        details=[("000001.SZ", name, 1, 1, "evaluated", None, {}) for name in [buy, sell]])
    before = read_snapshot(board)["000001.SZ"]
    later = NOW + timedelta(minutes=1)
    board = web.SignalBoard(tmp_path, clock=lambda: later)
    board._save_factor_snapshot(quotes=[quote(ts=later.isoformat(" "))], selected=[buy], finished=later,
        details=[("000001.SZ", buy, 0, 0, "evaluated", None, {})])
    after = read_snapshot(board)["000001.SZ"]
    assert after["values"] == {buy: 0.0, sell: 1.0}
    assert after["times"][sell] == before["times"][sell]
    assert after["times"][buy] == {"quote_at": later.isoformat(" "), "calculated_at": later.isoformat(" "), "status": "evaluated",
                                    "formula_version": FACTOR_FORMULA_VERSION}


@pytest.mark.parametrize("missing", [None, float("nan"), float("inf")])
def test_current_missing_keeps_last_valid_only_as_timestamped_evidence(tmp_path, missing):
    board = web.SignalBoard(tmp_path, clock=lambda: NOW)
    name = "total_buy_signal"
    board._save_factor_snapshot(quotes=[quote()], selected=[name], finished=NOW,
        details=[("000001.SZ", name, 1, 1, "evaluated", None, {"mac_total": 3})])
    before = read_snapshot(board)
    later = NOW + timedelta(minutes=1)
    board._save_factor_snapshot(quotes=[quote(ts=later.isoformat(" "))], selected=[name], finished=later,
        details=[("000001.SZ", name, missing, 0, "not_evaluated", None, {"mac_total": missing})])
    after = read_snapshot(board)["000001.SZ"]
    assert after["values"] == {name: None, "mac_total": None}
    assert after["times"][name]["status"] == "missing"
    assert after["times"][name]["quote_at"] == later.isoformat(" ")
    assert after["times"][name]["last_valid"] == {
        "value": 1.0, "quote_at": NOW.isoformat(" "), "calculated_at": NOW.isoformat(" ")}
    assert before["000001.SZ"]["values"][name] == 1.0


def test_older_quote_cannot_overwrite_newer_factor(tmp_path):
    board = web.SignalBoard(tmp_path, clock=lambda: NOW)
    name = "total_buy_signal"
    later = NOW + timedelta(minutes=1)
    board._save_factor_snapshot(quotes=[quote(ts=later.isoformat(" "))], selected=[name], finished=later,
        details=[("000001.SZ", name, 0, 0, "evaluated", None, {})])
    before = read_snapshot(board)
    board._save_factor_snapshot(quotes=[quote()], selected=[name], finished=later + timedelta(seconds=1),
        details=[("000001.SZ", name, 1, 1, "evaluated", None, {})])
    assert read_snapshot(board) == before


def test_first_observation_of_another_factor_keeps_its_own_time(tmp_path):
    board = web.SignalBoard(tmp_path, clock=lambda: NOW)
    buy, sell = "total_buy_signal", "sell_factor_1_5_120"
    later = NOW + timedelta(minutes=1)
    board._save_factor_snapshot(quotes=[quote(ts=later.isoformat(" "))], selected=[buy], finished=later,
        details=[("000001.SZ", buy, 0, 0, "evaluated", None, {})])
    board._save_factor_snapshot(quotes=[quote()], selected=[sell], finished=later + timedelta(seconds=1),
        details=[("000001.SZ", sell, 1, 1, "evaluated", None, {})])
    result = read_snapshot(board)["000001.SZ"]
    assert result["values"] == {buy: 0.0, sell: 1.0}
    assert result["times"][sell]["quote_at"] == NOW.isoformat(" ")
    assert result["times"][buy]["quote_at"] == later.isoformat(" ")


def test_old_snapshot_migration_preserves_untouched_stock_and_factor_times(tmp_path):
    board = web.SignalBoard(tmp_path, clock=lambda: NOW)
    buy, sell = "total_buy_signal", "sell_factor_1_5_120"
    path = board.hits_db.parent / "factor_snapshots" / f"factor_snapshot_{DAY}.sqlite"
    path.parent.mkdir(parents=True)
    old_time = NOW.isoformat(" ")
    with closing(sqlite3.connect(path)) as conn:
        conn.executescript("CREATE TABLE snapshot_meta(id INTEGER PRIMARY KEY,trading_day TEXT,round_id INTEGER,quote_cutoff_time TEXT,calc_finished_at TEXT);"
                           "CREATE TABLE stock_snapshots(htsc_code TEXT PRIMARY KEY,quote_at TEXT,factors_json TEXT) WITHOUT ROWID;")
        conn.execute("INSERT INTO snapshot_meta VALUES(1,?,1,?,?)", (DAY, old_time, old_time))
        conn.executemany("INSERT INTO stock_snapshots VALUES(?,?,?)", [
            (code, old_time, json.dumps({buy: 1, sell: 1})) for code in ["000001.SZ", "000002.SZ"]])
        conn.commit()
    later = NOW + timedelta(minutes=1)
    board._save_factor_snapshot(quotes=[quote(ts=later.isoformat(" "))], selected=[buy], finished=later,
        details=[("000001.SZ", buy, 0, 0, "evaluated", None, {})])
    result = read_snapshot(board)
    assert result["000001.SZ"]["values"] == {buy: 0.0, sell: 1}
    assert result["000001.SZ"]["times"][sell] == {"quote_at": old_time, "calculated_at": old_time}
    assert result["000002.SZ"]["values"] == {buy: 1, sell: 1}
    assert result["000002.SZ"]["times"][buy] == {"quote_at": old_time, "calculated_at": old_time}


def test_next_day_never_inherits_prior_day_values(tmp_path):
    name = "total_buy_signal"
    board = web.SignalBoard(tmp_path, clock=lambda: NOW)
    board._save_factor_snapshot(quotes=[quote()], selected=[name], finished=NOW,
        details=[("000001.SZ", name, 1, 1, "evaluated", None, {})])
    tomorrow = NOW + timedelta(days=1)
    next_board = web.SignalBoard(tmp_path, clock=lambda: tomorrow)
    next_board._save_factor_snapshot(quotes=[quote(code="000002.SZ", ts=tomorrow.isoformat(" "))], selected=[name], finished=tomorrow,
        details=[("000002.SZ", name, 0, 0, "evaluated", None, {})])
    assert set(read_snapshot(board)) == {"000001.SZ"}
    assert set(read_snapshot(next_board)) == {"000002.SZ"}


def test_web_snapshot_uses_engine_version_and_passes_after_close_gate(tmp_path):
    import pandas as pd
    import realtime_factor_core as rt
    close_time = NOW.replace(year=2026, month=11, day=16, hour=15, minute=0, second=0)
    board = web.SignalBoard(tmp_path, clock=lambda: close_time)
    name = "total_buy_signal"
    board._save_factor_snapshot(quotes=[quote(ts=close_time.isoformat(" "))], selected=[name], finished=close_time,
        details=[("000001.SZ", name, 0, 0, "evaluated", None, {})])
    frame = pd.DataFrame([[0.]], index=[pd.Timestamp(board.day)], columns=["000001.SZ"])
    result = rt.verify_close_factor_snapshot(board.day, {name: frame}, board.hits_db.parent / "factor_snapshots",
                                             release_manifest=tmp_path / "not_published.json")
    assert result["status"] == "matched" and result["compared"] == 1
