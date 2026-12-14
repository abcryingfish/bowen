# -*- coding: utf-8 -*-
import json
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

import numpy as np
import pytest

sys.path.append(str(Path(__file__).parent / "实时因子"))
from web_signal_minute_history import MinuteHistory
from realtime_factor_core import CodeRuntimeState, RealtimeFactorEngine
from test_intraday_signal_web import make_board, quote, hit, shutdown, wait_for, DAY, NOW, FakeEngine


def detail(code="000001.SZ", value=0, **kwargs):
    return (code, "total_buy_signal", value, value, "evaluated", kwargs.get("score", 0),
            {"bottom_fishing_score": 2.5, "中文": "分数"})


def save(store, quotes, details, now=NOW):
    store.save_round(quotes=quotes, details=details, selected=["total_buy_signal"],
                     pool={"mode": "all", "codes": []}, started=now, finished=now)


def read(store):
    with sqlite3.connect(store.path) as conn:
        conn.row_factory = sqlite3.Row
        return [dict(r) for r in conn.execute("SELECT * FROM signal_minutes ORDER BY source_minute,htsc_code")]


def test_actual_stock_minutes_update_restart_and_day_partition(tmp_path):
    store = MinuteHistory(tmp_path, DAY)
    save(store, [quote(ts=DAY + " 09:30:59"), quote(code="000002.SZ")],
         [detail(value=1, score=3), detail("000002.SZ")])
    save(store, [quote(ts=DAY + " 09:30:59.500")], [detail()])
    store.close()
    store = MinuteHistory(tmp_path, DAY)
    # 旧时间不能覆盖较新分数；正信号仍计入曾经命中。
    save(store, [quote(ts=DAY + " 09:30:58")], [detail(value=1, score=2)])
    rows = read(store)
    assert len(rows) == 2
    assert rows[0]["source_minute"] == DAY + " 09:30"
    assert (rows[0]["signal_value"], rows[0]["ever_hit"], rows[0]["observation_count"]) == (0, 1, 3)
    assert rows[0]["score"] == 0
    assert json.loads(rows[0]["components_json"])["中文"] == "分数"
    assert rows[1]["source_minute"] == DAY + " 09:31"
    save(store, [quote(ts=DAY + " 09:35:10")], [detail()])
    assert len(read(store)) == 3  # 不补 09:32—09:34。
    store.close()
    other = MinuteHistory(tmp_path, "2026-09-25")
    save(other, [quote(ts="2026-09-25 09:31:00")], [detail()])
    other.close()
    assert len(read(store)) == 3 and len(read(other)) == 1


def test_transaction_rollback_and_wrong_day(tmp_path):
    store = MinuteHistory(tmp_path, DAY)
    save(store, [quote()], [detail()])
    conn = store.connection
    conn.execute("CREATE TRIGGER fail_update BEFORE UPDATE ON signal_minutes BEGIN SELECT RAISE(ABORT,'test'); END")
    with pytest.raises(sqlite3.IntegrityError):
        save(store, [quote()], [detail(value=1)])
    assert conn.execute("SELECT count(*) FROM rounds").fetchone()[0] == 1
    assert read(store)[0]["ever_hit"] == 0
    with pytest.raises(ValueError, match="当日"):
        save(store, [quote(ts="2026-09-25 09:31:00")], [detail()])
    store.close()


def test_engine_selected_zero_positive_and_unavailable_details():
    code = "000001.SZ"
    state = CodeRuntimeState(htsc_code=code, state_date="2026-09-23",
        history_dates=["2026-09-21", "2026-09-22", "2026-09-23"],
        open_history=np.ones(3)*10, high_history=np.ones(3)*11,
        low_history=np.array([8., 9., 10.]), close_history=np.ones(3)*10,
        volume_history=np.ones(3)*100, float_shares=1000000.,
        quote_adj_factor=1., quote_adj_day=DAY, quote_adj_source_hash="test_verified")
    engine = RealtimeFactorEngine(code_order=[code], states={code: state},
        fast_signal_provider=lambda q: {code: {"total_buy_base": False, "sell_base": True}},
        chip_provider=lambda *a: {}, sell_volume_provider=lambda *a: {code: False})
    selected = ["total_buy_signal", "sell_factor_1_5_120", "hong_ultra_mini_bottom", "hong_small_bottom"]
    events_before, _ = engine.evaluate_round(quotes=[quote()], now=NOW, selected_signals=selected)
    engine.capture_minute_details = True
    events, stats = engine.evaluate_round(quotes=[quote()], now=NOW, selected_signals=selected)
    assert [{k: v for k, v in e.items() if k != "calc_elapsed_ms"} for e in events] == [
        {k: v for k, v in e.items() if k != "calc_elapsed_ms"} for e in events_before]
    records = {row[1]: row for row in stats["minute_details"]}
    assert set(records) == set(selected)
    assert records["total_buy_signal"][2:6] == (0, 0, "evaluated", 0)
    assert records["sell_factor_1_5_120"][2:5] == (None, 0, "insufficient_history")
    assert records["hong_small_bottom"][2:5] == (None, 0, "insufficient_history")
    assert records["hong_ultra_mini_bottom"][2] == 0
    q = quote()
    q["low"] = 7
    _, stats = engine.evaluate_round(quotes=[q], now=NOW, selected_signals=selected)
    row = next(r for r in stats["minute_details"] if r[1] == "hong_ultra_mini_bottom")
    assert row[2] == 1 and row[6]["threshold"] == 8
    engine.fast_signal_provider = lambda q: {code: {"total_buy_base": True}}
    engine.chip_provider = lambda *a: {code: {"concentration_total_score": 2., "chip_peak_score": 3.}}
    state.chip = np.ones(10)
    state.chip_n_bins = 10
    _, stats = engine.evaluate_round(quotes=[q], now=NOW, selected_signals=["total_buy_signal"])
    row = stats["minute_details"][0]
    assert row[2:6] == (1, 1, "evaluated", 3)
    assert row[6]["chip_peak_score"] == 3.
    state.chip = np.array([])
    engine.chip_provider = lambda *a: {code: {"concentration_total_score": 0., "chip_peak_score": 0.}}
    _, stats = engine.evaluate_round(quotes=[q], now=NOW, selected_signals=["total_buy_signal"])
    assert stats["minute_details"][0][2:6] == (None, 0, "missing_chip_state", None)


class DetailEngine(FakeEngine):
    def evaluate_round(self, **kwargs):
        super().evaluate_round(**kwargs)
        return [], {"minute_details": [detail()]}


def test_board_negative_only_round_and_frontend_unchanged(tmp_path):
    board = make_board(tmp_path, engine_factory=lambda _: DetailEngine(), quote_reader=lambda _: [quote()])
    try:
        board.start()
        wait_for(lambda: board.snapshot()["round_count"] == 1)
        assert board.snapshot()["stocks"] == []
        path = board.hits_db.parent / "minute_history"
        assert read(MinuteHistory(path, DAY))[0]["signal_value"] == 0
        assert (board.signal_log_dir / f"每日信号_{DAY}.log").read_text(encoding="utf-8") == ""
    finally:
        shutdown(board)


def test_minute_signal_disappears_but_first_hit_and_log_remain(tmp_path):
    current = [quote()]
    class ChangingEngine(FakeEngine):
        def evaluate_round(self, **kwargs):
            self.calls += 1
            value = int(self.calls == 1)
            return ([hit()] if value else []), {"minute_details": [detail(value=value)]}
    engine = ChangingEngine()
    board = make_board(tmp_path, engine_factory=lambda _: engine, quote_reader=lambda _: current.copy())
    try:
        board.start()
        wait_for(lambda: board.snapshot()["round_count"] == 1)
        first_stocks = board.snapshot()["stocks"]
        log_path = board.signal_log_dir / f"每日信号_{DAY}.log"
        first_log = log_path.read_bytes()
        current[0] = quote(ts=DAY + " 09:31:01", price=10.1)
        wait_for(lambda: board.snapshot()["round_count"] == 2)
        assert board.snapshot()["stocks"] == first_stocks
        assert log_path.read_bytes() == first_log
        rows = read(MinuteHistory(board.hits_db.parent / "minute_history", DAY))
        assert len(rows) == 1 and rows[0]["signal_value"] == 0 and rows[0]["ever_hit"] == 1
    finally:
        shutdown(board)


def test_cancelled_round_has_no_minute_file(tmp_path):
    import threading
    entered, release = threading.Event(), threading.Event()
    engine = DetailEngine(entered=entered, release=release)
    board = make_board(tmp_path, engine_factory=lambda _: engine, quote_reader=lambda _: [quote()])
    try:
        board.start()
        assert entered.wait(5)
        board.stop()
        release.set()
        board.thread.join(5)
        assert not (board.hits_db.parent / "minute_history").exists()
        assert board.snapshot()["stocks"] == []
    finally:
        release.set()
        shutdown(board)


def test_storage_failure_is_visible_and_no_first_hit_published(tmp_path, monkeypatch):
    def fail(*a, **kw):
        raise OSError("disk full")
    monkeypatch.setattr(MinuteHistory, "save_round", fail)
    board = make_board(tmp_path, engine_factory=lambda _: FakeEngine(), quote_reader=lambda _: [quote()])
    try:
        board.start()
        wait_for(lambda: board.snapshot()["status"] == "error")
        assert "分钟记录保存失败" in board.snapshot()["message"]
        assert board.snapshot()["round_count"] == 0
        assert board.snapshot()["market_ready"]
        assert board.snapshot()["stocks"] == []
    finally:
        shutdown(board)
