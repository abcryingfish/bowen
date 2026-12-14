# -*- coding: utf-8 -*-
import json
from datetime import timedelta

import numpy as np
import pandas as pd
import pytest

from test_intraday_signal_web import (web, NOW, DAY, FakeEngine, make_board, shutdown, wait_for, quote, hit)
from realtime_factor_core import (
    CodeRuntimeState, RealtimeFactorEngine, HONG_BOTTOM_WINDOWS,
    build_hong_preparation, save_hong_preparation, load_hong_preparation, hong_preparation_path,
)


def state_for(code, lows, factor=1.0):
    values = np.asarray(lows, dtype=float)
    dates = pd.bdate_range(end='2026-09-23', periods=len(values)).strftime('%Y-%m-%d').tolist()
    return CodeRuntimeState(code, '2026-09-23', dates, values + .5, values + 1,
                            values, values + .5, np.full(len(values), 1000.), 1000000., last_adj_factor=factor,
                            quote_adj_factor=factor, quote_adj_day=DAY, quote_adj_source_hash="fixture")


def hong_engine(states):
    def unexpected(*args):
        raise AssertionError('仅检测洪底时不能计算三信号依赖')
    return RealtimeFactorEngine(code_order=list(states), states=states,
                                fast_signal_provider=unexpected, chip_provider=unexpected,
                                sell_volume_provider=unexpected)


@pytest.mark.parametrize('history_count', [1, 2, 3, 6, 7, 19, 20, 199, 200, 399, 400, 999, 1000, 1300])
def test_hong_matches_original_formula_and_own_history(history_count):
    from ZXW因子.洪抄底 import build_bottom_fishing_factor_bundle
    lows = np.linspace(10., 20., history_count)
    state = state_for('000001.SZ', lows, factor=2.)
    engine = hong_engine({state.htsc_code: state})
    # 当日行情先乘同一后复权因子；重复执行不能将当天当作新增历史。
    q = {**quote(price=5), 'low': 5., 'high': 6., 'open': 5.5}
    all_lows = pd.DataFrame({'000001.SZ': [*lows, 10.]})
    reference = build_bottom_fishing_factor_bundle(O=all_lows+.5, H=all_lows+1, L=all_lows, C=all_lows+.5)['factor_dfs']
    expected = {name for name in HONG_BOTTOM_WINDOWS if bool(reference[name].iloc[-1, 0])}
    events, _ = engine.evaluate_round(quotes=[q], now=NOW, selected_signals=HONG_BOTTOM_WINDOWS)
    assert {e['signal_name'] for e in events} == expected
    again, _ = engine.evaluate_round(quotes=[q], now=NOW, selected_signals=HONG_BOTTOM_WINDOWS)
    assert [{k: v for k, v in e.items() if k != 'calc_elapsed_ms'} for e in again] == [
        {k: v for k, v in e.items() if k != 'calc_elapsed_ms'} for e in events]
    assert len(state.low_history) == history_count
    below, _ = engine.evaluate_round(quotes=[{**q, 'low': .5}], now=NOW, selected_signals=HONG_BOTTOM_WINDOWS)
    assert {e['signal_name'] for e in below} == {k for k, n in HONG_BOTTOM_WINDOWS.items() if history_count >= n}


def test_short_stock_not_warmed_by_long_stock_and_selection_is_real():
    states = {s.htsc_code: s for s in [state_for('000001.SZ', np.full(1000, 10.)), state_for('000002.SZ', [10., 10., 10.])]}
    engine = hong_engine(states)
    events, stats = engine.evaluate_round(quotes=[quote(), quote(code='000002.SZ')], now=NOW,
                                         selected_signals=['hong_historical_bottom', 'hong_ultra_mini_bottom'])
    assert {(e['htsc_code'], e['signal_name']) for e in events} == {
        ('000001.SZ', 'hong_historical_bottom'), ('000001.SZ', 'hong_ultra_mini_bottom'),
        ('000002.SZ', 'hong_ultra_mini_bottom')}
    assert stats['hong_ready_counts']['hong_historical_bottom'] == 1
    assert stats['hong_ready_counts']['hong_ultra_mini_bottom'] == 2
    with pytest.raises(ValueError):
        engine.evaluate_round(quotes=[quote()], now=NOW, selected_signals=['hong_bottom_fishing_score'])


def test_preparation_cache_unchanged_and_rebuilt_if_history_changes(tmp_path):
    states = {'000001.SZ': state_for('000001.SZ', np.full(1000, 10.))}
    db = tmp_path / 'state.sqlite'
    prepared = save_hong_preparation(db, states, trading_day=DAY)
    path = hong_preparation_path(db)
    before = path.stat().st_mtime_ns
    save_hong_preparation(db, states, trading_day=DAY)
    assert path.stat().st_mtime_ns == before
    assert load_hong_preparation(db, states) == prepared
    states['000001.SZ'].low_history[-1] = 8
    assert load_hong_preparation(db, states)['minima']['000001.SZ']['hong_historical_bottom'] == 8
    path.write_text('{bad json', encoding='utf-8')
    assert load_hong_preparation(db, states) == build_hong_preparation(states)
    assert not db.exists()  # 派生准备不改主状态库。


def test_new_and_repeated_signals_reorder_stock_and_survive_restart(tmp_path):
    board = web.SignalBoard(tmp_path, clock=lambda: NOW, signal_log_dir=tmp_path/'logs')
    board._save_hits([hit(), hit(code='000002.SZ')])
    assert board.snapshot()['stocks'][0]['htsc_code'] == '000002.SZ'
    second = {**hit(signal='hong_small_bottom'), 'signal_time': '2026-09-24 09:32:00'}
    board._save_hits([second])
    stock = board.snapshot()['stocks'][0]
    assert stock['htsc_code'] == '000001.SZ' and len(stock['signals']) == 2
    assert stock['first_time'] == '2026-09-24 09:31:00' and stock['last_signal_time'] == second['signal_time']
    board._save_hits([{**hit(code='000002.SZ'), 'signal_time': '2026-09-24 09:33:00'}])
    before = board.snapshot()['stocks']
    assert before[0]['htsc_code'] == '000002.SZ'
    assert before[0]['last_signal_time'] == '2026-09-24 09:33:00'
    assert before[0]['first_time'] == '2026-09-24 09:31:00'
    assert len(before[0]['signals']) == 1
    board.select_signals([])
    board.select_signals(['hong_small_bottom'])
    reopened = web.SignalBoard(tmp_path, clock=lambda: NOW, signal_log_dir=tmp_path/'logs')
    assert reopened.selected_signals == ('hong_small_bottom',)
    assert reopened.snapshot()['stocks'] == before
    assert len((tmp_path/'logs'/f'每日信号_{DAY}.log').read_text(encoding='utf-8').splitlines()) == 3
    with pytest.raises(ValueError):
        board.select_signals(['hong_bottom_fishing_score'])


def test_mid_round_selection_applies_next_round_without_quote_change(tmp_path):
    import threading
    entered, release = threading.Event(), threading.Event()
    class SelectingEngine(FakeEngine):
        def evaluate_round(self, *, quotes, now, selected_signals=None):
            self.calls += 1
            if self.calls == 1:
                entered.set()
                assert release.wait(5)
            return [hit(signal=name) for name in selected_signals], {}
    engine = SelectingEngine()
    board = make_board(tmp_path, engine_factory=lambda _: engine, quote_reader=lambda _: [quote()])
    try:
        board.select_signals(['total_buy_signal'])
        board.start()
        assert entered.wait(5)
        pending = board.select_signals(['hong_small_bottom'])
        assert pending['selection_pending'] and pending['active_signals'] == ['total_buy_signal']
        release.set()
        wait_for(lambda: board.round_count == 2)
        assert {s['key'] for s in board.snapshot()['stocks'][0]['signals']} == {'total_buy_signal', 'hong_small_bottom'}
        board.select_signals([])
        wait_for(lambda: board.status == 'waiting_selection')
        assert board.market_ready
        board.select_signals(['total_buy_signal'])
        wait_for(lambda: board.round_count == 3)
        assert len(board.snapshot()['stocks'][0]['signals']) == 2
    finally:
        release.set()
        shutdown(board)


def test_selection_http_validates_and_preserves_previous_config(tmp_path):
    import threading
    from urllib.request import Request, urlopen
    from urllib.error import HTTPError
    board = web.SignalBoard(tmp_path, clock=lambda: NOW)
    with web.BoardServer(('127.0.0.1', 0), board) as server:
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        base = f'http://127.0.0.1:{server.server_port}'
        def request(payload, origin=base):
            req = Request(base+'/api/signals/selection', data=json.dumps(payload).encode(),
                          headers={'Content-Type':'application/json','Origin':origin}, method='POST')
            with urlopen(req, timeout=5) as response:
                return json.load(response)
        try:
            assert request({'signals':['hong_small_bottom']})['selected_signals'] == ['hong_small_bottom']
            for payload in ({'signals':['hong_bottom_fishing_score']}, {'signals':['hong_small_bottom']*2},
                            {'signals':'hong_small_bottom'}, ['hong_small_bottom']):
                with pytest.raises(HTTPError) as error:
                    request(payload)
                assert error.value.code == 409
                assert board.selected_signals == ('hong_small_bottom',)
            with pytest.raises(HTTPError) as error:
                request({'signals':[]}, 'https://unrelated.example')
            assert error.value.code == 403
            assert request({'signals':[]})['selected_signals'] == []
        finally:
            server.shutdown()
            worker.join(5)
