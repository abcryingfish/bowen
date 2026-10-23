# -*- coding: utf-8 -*-
import json
import threading
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import numpy as np
import pandas as pd
import pytest

from test_intraday_signal_web import web, NOW, DAY, FakeEngine, make_board, shutdown, wait_for, quote, hit
from realtime_factor_core import _HistoricalFrameCache, _frame_for_codes
from test_intraday_signal_selection import state_for


def catalog(board):
    board._read_stock_names = lambda: {'000001.SZ': '平安银行', '000002.SZ': '万科A', '600519.SH': '贵州茅台'}
    return board


def selection(text, mode='custom'):
    return {'mode': mode, 'text': text}


def test_parse_preview_dedup_suffix_and_pending_new_stock(tmp_path):
    board = catalog(web.SignalBoard(tmp_path, clock=lambda: NOW))
    result = board.preview_stock_pool(selection('000001，000001.sz;600519\n000002、999999.BJ'))
    assert result['can_apply'] and result['duplicates'] == 1
    assert result['codes'] == ['000001.SZ', '000002.SZ', '600519.SH', '999999.BJ']
    assert result['stocks'][0]['name'] == '平安银行'
    assert result['unverified_codes'] == ['999999.BJ']
    assert not board.pool_path.exists()
    board.select_stock_pool(selection('000001，600519'))
    before = board.pool_path.read_bytes()
    board.select_stock_pool(selection('600519.SH,000001.SZ'))
    assert board.pool_path.read_bytes() == before
    reopened = web.SignalBoard(tmp_path, clock=lambda: NOW)
    assert reopened.stock_pool == {'mode': 'custom', 'codes': ['000001.SZ', '600519.SH']}


@pytest.mark.parametrize('text', ['', ' ', '1', '<script>', '600519.SZ', '999998', '000001,BAD'])
def test_bad_pool_never_replaces_saved_range(tmp_path, text):
    board = catalog(web.SignalBoard(tmp_path, clock=lambda: NOW))
    board.select_stock_pool(selection('000001'))
    before = board.pool_path.read_bytes()
    assert not board.preview_stock_pool(selection(text))['can_apply']
    with pytest.raises(ValueError):
        board.select_stock_pool(selection(text))
    assert board.pool_path.read_bytes() == before
    assert board.stock_pool['codes'] == ['000001.SZ']


def test_corrupt_pool_does_not_fall_back_to_all(tmp_path):
    path = tmp_path/'intraday_signal_web'/'stock_pool.json'
    path.parent.mkdir()
    path.write_text('{"mode":"custom","codes":[]}', encoding='utf-8')
    with pytest.raises(ValueError):
        web.SignalBoard(tmp_path, clock=lambda: NOW)


def test_all_mode_explicit_and_prior_hits_retained(tmp_path):
    board = catalog(web.SignalBoard(tmp_path, clock=lambda: NOW, signal_log_dir=tmp_path/'logs'))
    board._save_hits([hit(), hit(code='000002.SZ')])
    log = tmp_path/'logs'/f'每日信号_{DAY}.log'
    before = log.read_bytes()
    snap = board.select_stock_pool(selection('000001'))
    assert snap['count'] == 2
    assert {x['htsc_code']: x['in_stock_pool'] for x in snap['stocks']} == {'000001.SZ': True, '000002.SZ': False}
    snap = board.select_stock_pool(selection('', 'all'))
    assert snap['stock_pool'] == {'mode': 'all', 'codes': []}
    assert all(x['in_stock_pool'] for x in snap['stocks'])
    assert log.read_bytes() == before


def test_pool_switch_freezes_inflight_round_and_triggers_same_quote_round(tmp_path):
    entered, release = threading.Event(), threading.Event()
    calls, references = [], []
    class Engine(FakeEngine):
        def set_history_alignment(self, codes):
            references.append(codes)

        def evaluate_round(self, *, quotes, now, selected_signals=None):
            calls.append([q['htsc_code'] for q in quotes])
            if len(calls) == 1:
                entered.set()
                assert release.wait(5)
            return [hit(code=q['htsc_code']) for q in quotes], {}
    engine = Engine()
    board = catalog(make_board(tmp_path, engine_factory=lambda _: engine,
                               quote_reader=lambda _: [quote(), quote(code='000002.SZ')]))
    try:
        board.select_signals(['total_buy_signal'])
        board.select_stock_pool(selection('000001'))
        board.start()
        assert entered.wait(5)
        pending = board.select_stock_pool(selection('000002'))
        assert pending['stock_pool_pending']
        assert pending['active_stock_pool']['codes'] == ['000001.SZ']
        release.set()
        wait_for(lambda: board.round_count == 2)
        assert calls == [['000001.SZ'], ['000002.SZ']]
        assert references == [['000001.SZ', '000002.SZ']] * 2
        assert board.snapshot()['count'] == 2
        board.select_stock_pool(selection('000001'))
        wait_for(lambda: board.round_count == 3)
        assert board.snapshot()['count'] == 2
        board.select_stock_pool(selection('', 'all'))
        wait_for(lambda: board.round_count == 4)
        assert calls[-1] == ['000001.SZ', '000002.SZ']
        assert references[-1] is None
        assert len((board.signal_log_dir/f'每日信号_{DAY}.log').read_text(encoding='utf-8').splitlines()) == 2
    finally:
        release.set()
        shutdown(board)


def test_counts_and_no_quotes_in_pool_wait_instead_of_expanding(tmp_path):
    class Engine(FakeEngine):
        def evaluate_round(self, *, quotes, now, selected_signals=None):
            assert [q['htsc_code'] for q in quotes] == ['000001.SZ']
            return [hit()], {}
    board = catalog(make_board(tmp_path, engine_factory=lambda _: Engine(), quote_reader=lambda _: [quote()]))
    try:
        board.select_stock_pool(selection('000001,000002,999999.BJ'))
        board.start()
        wait_for(lambda: board.round_count == 1)
        counts = board.snapshot()['pool_counts']
        assert (counts['selected_count'], counts['calculated_count'], counts['missing_state_count'], counts['missing_quote_count']) == (3, 1, 1, 1)
        board.select_stock_pool(selection('000002'))
        wait_for(lambda: board.pool_counts['calculated_count'] == 0)
        assert board.enabled and board.round_count == 1
        board.select_stock_pool(selection('000001'))
        # Same effective input as the previous successful round: no duplicate write is needed.
        wait_for(lambda: board.active_stock_pool['codes'] == ['000001.SZ'])
        assert board.snapshot()['count'] == 1
    finally:
        shutdown(board)


def test_history_axis_matches_full_market_and_releases_memory():
    states = {c: state_for(c, np.arange(20.) + 10) for c in ['000001.SZ', '000002.SZ']}
    states['000002.SZ'].history_dates[0] = '2000-01-01'
    quotes = {'000001.SZ': quote(), '000002.SZ': quote(code='000002.SZ')}
    expected = _frame_for_codes(states, quotes, list(states), 'close')[['000001.SZ']]
    cache = _HistoricalFrameCache()
    cache.set_reference_codes(states, list(states))
    actual = cache.get_frames(states, quotes, ['000001.SZ'])['close']
    pd.testing.assert_frame_equal(actual, expected)
    generation = cache.generation
    cache.set_reference_codes(states, list(reversed(states)))
    cache.get_frames(states, quotes, ['000001.SZ'])
    assert cache.generation == generation
    cache.set_reference_codes(states, None)
    restored = cache.get_frames(states, quotes, list(states))['close']
    pd.testing.assert_frame_equal(restored, _frame_for_codes(states, quotes, list(states), 'close'))
    cache.clear()
    assert cache._reference_index is None and not cache._frames


def test_pool_http_preview_no_write_and_invalid_preserves_config(tmp_path):
    board = catalog(web.SignalBoard(tmp_path, clock=lambda: NOW))
    with web.BoardServer(('127.0.0.1', 0), board) as server:
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        base = f'http://127.0.0.1:{server.server_port}'
        def post(route, payload, **headers):
            request = Request(base+route, data=json.dumps(payload).encode(), headers={'Content-Type':'application/json', **headers})
            with urlopen(request) as response:
                return json.load(response)
        try:
            assert post('/api/stocks/preview', selection('000001'))['can_apply']
            assert not board.pool_path.exists()
            post('/api/stocks/selection', selection('000001'))
            with pytest.raises(HTTPError) as error:
                post('/api/stocks/selection', selection(''))
            assert error.value.code == 409
            with pytest.raises(HTTPError) as error:
                post('/api/stocks/selection', selection('600519'), Origin='http://untrusted.invalid')
            assert error.value.code == 403
            assert board.stock_pool['codes'] == ['000001.SZ']
            # A practical large pasted list passes the dedicated request-size limit.
            assert post('/api/stocks/preview', selection(('000001 ' * 1000)))['duplicates'] == 999
        finally:
            server.shutdown()
            thread.join(5)
