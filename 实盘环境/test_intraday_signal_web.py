# -*- coding: utf-8 -*-
from __future__ import annotations

import importlib.util
import json
import sqlite3
import sys
import threading
import time
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import pytest


REALTIME = Path(__file__).resolve().parent / '实时因子'
if str(REALTIME) not in sys.path:
    sys.path.append(str(REALTIME))
spec = importlib.util.spec_from_file_location('intraday_signal_web_test', REALTIME / '盘中信号网页服务.py')
web = importlib.util.module_from_spec(spec)
spec.loader.exec_module(web)
DAY = '2026-09-24'
NOW = datetime(2026, 9, 24, 9, 31)


def test_local_stock_names_refresh_and_keep_cache_when_unavailable(tmp_path, monkeypatch):
    import pyarrow as pa
    import pyarrow.parquet as pq

    path = tmp_path / 'universe.parquet'
    monkeypatch.setattr(web, 'STOCK_UNIVERSE', path)
    board = web.SignalBoard(tmp_path, clock=lambda: NOW)
    assert board._read_stock_names() == {}
    pq.write_table(pa.Table.from_pylist([
        {'htsc_code': '000001.SZ', 'name': '平安银行'},
        {'htsc_code': '000002.SZ', 'name': None},
    ]), path)
    assert board._read_stock_names() == {'000001.SZ': '平安银行'}
    pq.write_table(pa.Table.from_pylist([
        {'htsc_code': '000001.SZ', 'name': '名称已更新'},
    ]), path)
    assert board._read_stock_names()['000001.SZ'] == '名称已更新'
    path.write_bytes(b'incomplete parquet')
    assert board._read_stock_names()['000001.SZ'] == '名称已更新'
    path.unlink()
    assert board._read_stock_names()['000001.SZ'] == '名称已更新'


def create_state(root, *, day=DAY, state_day='2026-09-23'):
    path = root / 'realtime_factor_state' / 'factor_state.sqlite'
    path.parent.mkdir(parents=True)
    with closing(sqlite3.connect(path)) as conn:
        conn.executescript('CREATE TABLE state_meta(key TEXT PRIMARY KEY, value TEXT); '
                           'CREATE TABLE code_state(htsc_code TEXT PRIMARY KEY, state_date TEXT);')
        conn.execute('INSERT INTO state_meta VALUES(?,?)', ('trading_day', day))
        conn.execute('INSERT INTO code_state VALUES(?,?)', ('000001.SZ', state_day))
        conn.commit()
    market = root / 'temp_today_data' / f'market_cache_{DAY}.sqlite'
    market.parent.mkdir()
    market.touch()
    return path


@pytest.mark.parametrize('price,previous,ts,expected', [
    (11, 10, '2026-09-24 10:00:00', 10),
    (9, 10, '2026-09-24 10:00:00', -10),
    (10, 10, '2026-09-24 10:00:00', 0),
    (10, 0, '2026-09-24 10:00:00', None),
    (10, None, '2026-09-24 10:00:00', None),
    (float('inf'), 10, '2026-09-24 10:00:00', None),
    (0, 10, '2026-09-24 10:00:00', None),
    (11, 10, '2026-09-23 10:00:00', None),
])
def test_display_price_change_uses_today_latest_quote(tmp_path, price, previous, ts, expected):
    create_state(tmp_path)
    board = web.SignalBoard(tmp_path, clock=lambda: NOW)
    with closing(sqlite3.connect(board.market_db)) as conn:
        conn.execute('CREATE TABLE latest_quote(htsc_code TEXT PRIMARY KEY, ts TEXT, last_price REAL, last_close REAL)')
        conn.execute('INSERT INTO latest_quote VALUES (?,?,?,?)', ('000001.SZ', ts, price, previous))
        conn.commit()
    hits = [{'htsc_code': '000001.SZ', 'first_price': 8}, {'htsc_code': '999999.SZ'}]
    board._add_price_changes(hits)
    if expected is None:
        assert hits[0]['change_pct'] is None
    else:
        assert hits[0]['change_pct'] == pytest.approx(expected)
        assert hits[0]['change_quote_at'] == ts
    assert hits[0]['first_price'] == 8
    assert hits[1]['change_pct'] is None
    board.day = '2026-09-25'
    board._add_price_changes(hits)
    assert hits[0]['change_pct'] is None
    assert not (tmp_path / 'temp_today_data' / 'market_cache_2026-09-25.sqlite').exists()


def quote(*, code='000001.SZ', ts='2026-09-24 09:31:00', price=10):
    return dict(htsc_code=code, ts=ts, last_price=price, open=10, high=11, low=9,
                last_close=9.9, amount=10000, volume=100, pvolume=10000)


def hit(*, code='000001.SZ', signal='total_buy_signal', price=10):
    return dict(htsc_code=code, signal_name=signal, signal_value=1, signal_time='2026-09-24 09:31:00',
                source_tick_ts='2026-09-24 09:31:00', last_price=price)


class FakeEngine:
    code_order = ['000001.SZ', '000002.SZ']

    def __init__(self, *, entered=None, release=None):
        self.calls = 0
        self.entered, self.release = entered, release

    def evaluate_round(self, *, quotes, now, selected_signals=None):
        self.calls += 1
        if self.entered:
            self.entered.set()
        if self.release:
            assert self.release.wait(5)
        return [hit(), hit(), hit(signal='sell_factor_1_5_120')], {}


class FakeWriter:
    def __init__(self, *args):
        self.exit_code = None
        self.is_ready = True
        self.stop_requested = False

    def poll(self):
        return self.exit_code

    def ready(self):
        return self.is_ready

    def request_stop(self):
        self.stop_requested = True

    def finish(self):
        self.request_stop()
        self.exit_code = 0


def wait_for(predicate):
    deadline = time.monotonic() + 5
    while not predicate():
        if time.monotonic() > deadline:
            pytest.fail('后台任务未按预期完成')
        time.sleep(.01)


def shutdown(board, *, market=True):
    board.stop_market() if market else board.stop()
    if board.thread:
        board.thread.join(5)
        assert not board.thread.is_alive()
    if market and board.market_thread:
        board.market_thread.join(5)
        assert not board.market_thread.is_alive()


def make_board(tmp_path, **kwargs):
    create_state(tmp_path)
    board = web.SignalBoard(tmp_path, clock=lambda: NOW, interval=.02,
                            signal_log_dir=tmp_path / '每日信号log', market_writer_factory=FakeWriter, **kwargs)
    board.start_market()
    wait_for(lambda: board.snapshot()['market_ready'])
    return board


def test_start_stop_resume_and_persistent_stock_dedup(tmp_path):
    engine = FakeEngine()
    board = make_board(tmp_path, engine_factory=lambda _: engine, quote_reader=lambda _: [quote()])
    assert board.snapshot()['enabled'] is False
    try:
        board.start()
        worker = board.thread
        board.start()
        assert board.thread is worker
        wait_for(lambda: board.snapshot()['round_count'] == 1)
        assert len(board.recent_output_times) == 1
        assert board.snapshot()['recent_output_intervals_seconds'] == []
        assert len(board.snapshot()['recent_calculation_seconds']) == 1
        assert board.snapshot()['recent_calculation_seconds'][0] >= 0
        time.sleep(.08)
        assert engine.calls == 1  # 相同行情不重复计算。
        first_log = tmp_path / '每日信号log' / f'每日信号_{DAY}.log'
        first_lines = [json.loads(line) for line in first_log.read_text(encoding='utf-8').splitlines()]
        assert len(first_lines) == 2
        assert {row['htsc_code'] + ':' + row['signal_name'] for row in first_lines} == {
            '000001.SZ:total_buy_signal', '000001.SZ:sell_factor_1_5_120'
        }
        shutdown(board, market=False)
        before = board.snapshot()['stocks']
        assert len(before) == 1 and len(before[0]['signals']) == 2
        assert before[0]['first_price'] == 10
        board.start()
        wait_for(lambda: board.snapshot()['round_count'] == 2)
        shutdown(board)
        assert list((tmp_path / '每日信号log').iterdir()) == [first_log]
        assert [json.loads(line) for line in first_log.read_text(encoding='utf-8').splitlines()] == first_lines
        assert board.snapshot()['stocks'] == before
        reopened = web.SignalBoard(tmp_path, clock=lambda: NOW, signal_log_dir=tmp_path / '每日信号log')
        assert not reopened.snapshot()['enabled']
        assert reopened.snapshot()['stocks'] == before
        reopened._sync_daily_signal_log()
        assert list((tmp_path / '每日信号log').iterdir()) == [first_log]
    finally:
        shutdown(board)


def test_recent_output_intervals_keep_three_and_reset_on_new_day(tmp_path):
    current = [NOW]
    board = web.SignalBoard(tmp_path, clock=lambda: current[0])
    assert board.snapshot()['recent_output_intervals_seconds'] == []
    for seconds, duration in zip((0, 60, 126, 191, 256), (57.2, 57.3, 63.1, 62.4, 62.2)):
        board._record_completed_output(NOW + timedelta(seconds=seconds), duration)
    state = board.snapshot()
    assert state['recent_output_intervals_seconds'] == [66, 65, 65]
    assert state['recent_calculation_seconds'] == [63.1, 62.4, 62.2]
    assert state['last_calculated_at'] == '2026-09-24 09:35:16'
    assert len(board.recent_output_times) == 4
    assert board.snapshot()['recent_output_intervals_seconds'] == [66, 65, 65]
    board._record_completed_output(NOW)  # 回拨不产生负间隔。
    assert board.snapshot()['recent_output_intervals_seconds'] == []
    current[0] += timedelta(days=1)
    state = board.snapshot()
    assert state['recent_output_intervals_seconds'] == []
    assert state['last_calculated_at'] == ''
    assert state['recent_calculation_seconds'] == []
    assert board.recent_output_times == []


def test_stop_during_calculation_discards_inflight_results(tmp_path):
    entered, release = threading.Event(), threading.Event()
    engine = FakeEngine(entered=entered, release=release)
    board = make_board(tmp_path, engine_factory=lambda _: engine, quote_reader=lambda _: [quote()])
    try:
        board.start()
        assert entered.wait(5)
        assert board.stop()['status'] == 'stopping'
        with pytest.raises(ValueError, match='当前一轮'):
            board.start()
        release.set()
        board.thread.join(5)
        assert board.snapshot()['status'] == 'paused'
        assert board.snapshot()['stocks'] == []
        assert board.round_count == 0 and not board.hits_db.exists()
        assert board.snapshot()['recent_output_intervals_seconds'] == []
        assert board.snapshot()['recent_calculation_seconds'] == []
        assert (tmp_path / '每日信号log' / f'每日信号_{DAY}.log').read_bytes() == b''
    finally:
        release.set()
        shutdown(board)


@pytest.mark.parametrize('problem', ['missing', 'old_day', 'today_in_history'])
def test_invalid_premarket_state_cannot_start(tmp_path, problem):
    if problem != 'missing':
        create_state(tmp_path, day='2026-09-23' if problem == 'old_day' else DAY,
                     state_day=DAY if problem == 'today_in_history' else '2026-09-23')
    board = web.SignalBoard(tmp_path, clock=lambda: NOW)
    with pytest.raises(ValueError):
        board.start()
    assert board.thread is None and not board.enabled


def test_freshness_rejects_previous_day_stale_future_and_invalid_prices():
    current = quote()
    boundary = quote(ts=(NOW - timedelta(seconds=180)).isoformat(sep=' '))
    expired = quote(ts=(NOW - timedelta(seconds=181)).isoformat(sep=' '))
    assert web.fresh_quotes([boundary, expired], NOW) == [boundary]
    assert web.fresh_quotes([current, quote(ts='2026-09-23 15:00:00'),
                             quote(ts='2026-09-24 09:00:00'), quote(ts='2026-09-24 10:00:00'),
                             quote(price=float('nan')), quote(price=0), quote(ts='invalid')], NOW) == [current]


def test_missing_market_waits_without_loading_engine(tmp_path):
    board = make_board(tmp_path, engine_factory=lambda _: pytest.fail('没有行情不加载引擎'))
    (tmp_path / 'temp_today_data' / f'market_cache_{DAY}.sqlite').unlink()
    try:
        board.start()
        wait_for(lambda: board.snapshot()['status'] == 'waiting_market')
        assert board.snapshot()['round_count'] == 0
    finally:
        shutdown(board)


def test_no_fresh_quote_does_not_compute(tmp_path):
    board = make_board(tmp_path, engine_factory=lambda _: pytest.fail('旧行情不计算'),
                       quote_reader=lambda _: [quote(ts='2026-09-23 15:00:00')])
    try:
        board.start()
        wait_for(lambda: board.snapshot()['status'] == 'waiting_market')
        assert not board.hits_db.exists()
    finally:
        shutdown(board)


def test_worker_exception_is_visible_and_can_restart(tmp_path):
    def fail(_):
        raise ValueError('测试计算异常')
    board = make_board(tmp_path, engine_factory=fail, quote_reader=lambda _: [quote()])
    try:
        board.start()
        wait_for(lambda: not board.thread.is_alive())
        status = board.snapshot()
        assert not status['enabled'] and status['status'] == 'error'
        assert '测试计算异常' in status['message']
        board.engine_factory = lambda _: FakeEngine()
        board.start()
        wait_for(lambda: board.snapshot()['round_count'] == 1)
    finally:
        shutdown(board)


def test_dedup_keeps_first_price_and_separates_days(tmp_path):
    board = web.SignalBoard(tmp_path, clock=lambda: NOW, signal_log_dir=tmp_path / '每日信号log')
    board._save_hits([hit(), hit(price=12), hit(signal='sell_factor_1_5_120')])
    assert board.snapshot()['stocks'][0]['first_price'] == 10
    yesterday = tmp_path / '每日信号log' / f'每日信号_{DAY}.log'
    original = yesterday.read_bytes()
    board.clock = lambda: NOW + timedelta(days=1)
    assert board.snapshot()['stocks'] == []
    board._save_hits([hit(price=12)])
    assert board.snapshot()['stocks'][0]['first_price'] == 12
    assert yesterday.read_bytes() == original
    today = tmp_path / '每日信号log' / '每日信号_2026-09-25.log'
    assert json.loads(today.read_text(encoding='utf-8'))['last_price'] == 12
    assert len(list(today.parent.glob('*.log'))) == 2


def test_repeated_hit_updates_latest_time_without_changing_first_hit_or_log(tmp_path):
    board = web.SignalBoard(tmp_path, clock=lambda: NOW, signal_log_dir=tmp_path / 'logs')
    first = {**hit(), 'signal_time': f'{DAY} 09:40:00'}
    board._save_hits([first, {**hit(code='000002.SZ'), 'signal_time': f'{DAY} 09:50:00'}])
    assert board.snapshot()['stocks'][0]['htsc_code'] == '000002.SZ'
    log = tmp_path / 'logs' / f'每日信号_{DAY}.log'
    log_before = (log.read_bytes(), log.stat().st_mtime_ns)
    repeated = {**hit(price=12), 'signal_time': f'{DAY} 10:00:00'}
    board._save_hits([repeated])
    stocks = board.snapshot()['stocks']
    assert stocks[0]['htsc_code'] == '000001.SZ'
    assert stocks[0]['last_signal_time'] == f'{DAY} 10:00:00'
    assert stocks[0]['first_time'] == first['signal_time']
    assert stocks[0]['first_price'] == first['last_price']
    assert stocks[0]['signals'] == [dict(key='total_buy_signal', name='次买入信号',
                                        first_time=first['signal_time'], last_time=repeated['signal_time'])]
    # 信号消失不推进时间；恢复命中继续更新，不覆盖最初价格或重复写首次日志。
    board._save_hits([{**repeated, 'signal_time': f'{DAY} 10:05:00', 'signal_value': 0}])
    assert board.snapshot()['stocks'] == stocks
    board._save_hits([{**repeated, 'signal_time': f'{DAY} 10:10:00'}])
    after = board.snapshot()['stocks']
    assert after[0]['last_signal_time'] == f'{DAY} 10:10:00'
    board._save_hits([first, repeated, {**repeated, 'signal_time': f'{DAY} 10:10:00'}])
    assert board.snapshot()['stocks'] == after  # 旧事件/相同时刻不能使最近时间倒退。
    assert (log.read_bytes(), log.stat().st_mtime_ns) == log_before
    reopened = web.SignalBoard(tmp_path, clock=lambda: NOW, signal_log_dir=tmp_path / 'logs')
    assert reopened.snapshot()['stocks'] == after
    with closing(sqlite3.connect(board.hits_db)) as conn:
        assert conn.execute('SELECT COUNT(*) FROM first_hits').fetchone()[0] == 2
        assert conn.execute('SELECT COUNT(*) FROM latest_hits').fetchone()[0] == 2


def test_legacy_hits_remain_readable_and_repeat_upgrades_only_latest_time(tmp_path):
    board = web.SignalBoard(tmp_path, clock=lambda: NOW, signal_log_dir=tmp_path / 'logs')
    board.hits_db.parent.mkdir(parents=True)
    with closing(sqlite3.connect(board.hits_db)) as conn:
        conn.execute('CREATE TABLE first_hits (trading_day TEXT, htsc_code TEXT, signal_name TEXT, '
                     'signal_time TEXT, source_tick_ts TEXT, last_price REAL, '
                     'PRIMARY KEY(trading_day,htsc_code,signal_name))')
        conn.executemany('INSERT INTO first_hits VALUES(?,?,?,?,?,?)', [
            (DAY, code, 'total_buy_signal', f'{DAY} 09:40:00', f'{DAY} 09:40:00', 10)
            for code in ['000001.SZ', '000002.SZ']
        ])
        conn.commit()
    legacy = board.snapshot()['stocks']
    assert all(stock['last_signal_time'] == f'{DAY} 09:40:00' for stock in legacy)
    board._sync_daily_signal_log()
    log = tmp_path / 'logs' / f'每日信号_{DAY}.log'
    log_before = log.read_bytes()
    # 读取旧库不能产生迁移写盘；首次真实命中时才创建最近命中表。
    with closing(sqlite3.connect(board.hits_db)) as conn:
        assert conn.execute("SELECT 1 FROM sqlite_master WHERE name='latest_hits'").fetchone() is None
    board._save_hits([{**hit(price=20), 'signal_time': f'{DAY} 10:00:00'}])
    updated = board.snapshot()['stocks']
    assert updated[0]['htsc_code'] == '000001.SZ'
    assert updated[0]['last_signal_time'] == f'{DAY} 10:00:00'
    assert updated[0]['first_time'] == f'{DAY} 09:40:00' and updated[0]['first_price'] == 10
    assert updated[1]['last_signal_time'] == f'{DAY} 09:40:00'
    assert log.read_bytes() == log_before


def test_latest_hit_aggregates_signals_and_keeps_trading_days_separate(tmp_path):
    current = [NOW]
    board = web.SignalBoard(tmp_path, clock=lambda: current[0], signal_log_dir=tmp_path / 'logs')
    board._save_hits([hit(), {**hit(signal='sell_factor_1_5_120'), 'signal_time': f'{DAY} 09:45:00'}])
    board._save_hits([{**hit(), 'signal_time': f'{DAY} 10:00:00'}])
    first_day = board.snapshot()['stocks']
    assert first_day[0]['last_signal_time'] == f'{DAY} 10:00:00'
    assert {s['key']: s['last_time'] for s in first_day[0]['signals']} == {
        'total_buy_signal': f'{DAY} 10:00:00', 'sell_factor_1_5_120': f'{DAY} 09:45:00'
    }
    current[0] += timedelta(days=1)
    assert board.snapshot()['stocks'] == []
    board._save_hits([{**hit(price=12), 'signal_time': '2026-09-25 09:31:00'}])
    assert board.snapshot()['stocks'][0]['last_signal_time'] == '2026-09-25 09:31:00'
    assert board.snapshot(DAY)['stocks'] == first_day


def test_daily_log_recovers_after_restart_and_keeps_all_signal_types(tmp_path):
    log_dir = tmp_path / '每日信号log'
    board = web.SignalBoard(tmp_path, clock=lambda: NOW, signal_log_dir=log_dir)
    board._save_hits([hit(), hit(signal='sell_factor_1_5_120')])
    reopened = web.SignalBoard(tmp_path, clock=lambda: NOW, signal_log_dir=log_dir)
    reopened._save_hits([hit(price=20), hit(signal='tdx_five_day_level6_no_concentration'), hit(code='000002.SZ')])
    path = log_dir / f'每日信号_{DAY}.log'
    rows = [json.loads(line) for line in path.read_text(encoding='utf-8').splitlines()]
    assert len(rows) == 4
    assert {r['signal_name'] for r in rows} == set(web.DEFAULT_SIGNALS)
    assert next(r for r in rows if r['htsc_code'] == '000001.SZ' and r['signal_name'] == 'total_buy_signal')['last_price'] == 10
    assert '五日内六级（去掉集中总）' in path.read_text(encoding='utf-8')
    assert list(log_dir.iterdir()) == [path]
    before = (path.stat().st_mtime_ns, path.read_bytes())
    reopened._save_hits([hit()])
    assert before == (path.stat().st_mtime_ns, path.read_bytes())


def test_daily_log_write_failure_keeps_old_file_and_recovers_from_database(tmp_path, monkeypatch):
    log_dir = tmp_path / '每日信号log'
    board = web.SignalBoard(tmp_path, clock=lambda: NOW, signal_log_dir=log_dir)
    board._save_hits([hit()])
    path = log_dir / f'每日信号_{DAY}.log'
    before = path.read_bytes()
    original_replace = web.os.replace
    def fail(*args):
        raise PermissionError('日志被占用')
    monkeypatch.setattr(web.os, 'replace', fail)
    with pytest.raises(PermissionError):
        board._save_hits([hit(signal='sell_factor_1_5_120')])
    assert path.read_bytes() == before
    assert list(log_dir.iterdir()) == [path]
    monkeypatch.setattr(web.os, 'replace', original_replace)
    restarted = web.SignalBoard(tmp_path, clock=lambda: NOW, signal_log_dir=log_dir)
    restarted._sync_daily_signal_log()
    assert len(path.read_text(encoding='utf-8').splitlines()) == 2
    path.write_text('模拟不完整日志', encoding='utf-8')
    restarted._sync_daily_signal_log()
    assert len([json.loads(line) for line in path.read_text(encoding='utf-8').splitlines()]) == 2


def test_historical_day_view_only_allows_days_with_saved_signals(tmp_path):
    current = [NOW]
    board = web.SignalBoard(tmp_path, clock=lambda: current[0], signal_log_dir=tmp_path / '每日信号log')
    board._save_hits([hit()])
    with closing(sqlite3.connect(board.hits_db)) as conn:
        conn.execute('INSERT INTO first_hits VALUES(?,?,?,?,?,?)',
                     ('2026-09-25', '000002.SZ', 'total_buy_signal', '2026-09-25 09:31:00',
                      '2026-09-25 09:31:00', 10.0))
        conn.commit()
    current[0] = datetime(2026, 9, 25, 9, 31)

    today = board.snapshot()
    assert today['trading_day'] == '2026-09-25'
    assert today['historical_view'] is False
    assert today['available_signal_days'] == ['2026-09-25', '2026-09-24']

    historical = board.snapshot('2026-09-24')
    assert historical['historical_view'] is True
    assert historical['trading_day'] == '2026-09-24'
    assert [row['htsc_code'] for row in historical['stocks']] == ['000001.SZ']
    assert all(row['change_pct'] is None for row in historical['stocks'])

    with pytest.raises(ValueError, match='只能查看确实产生过信号的日期'):
        board.snapshot('2026-09-23')


@pytest.mark.parametrize('at, expected', [
    (datetime(2026, 9, 24, 9), 'waiting'), (datetime(2026, 9, 24, 12), 'waiting'),
    (datetime(2026, 9, 24, 14), 'open'), (datetime(2026, 9, 24, 15, 5), 'closed'),
    (datetime(2026, 9, 26, 10), 'closed'),
])
def test_session_boundaries(at, expected):
    assert web.session_state(at) == expected


def test_same_timestamp_changed_price_still_computes(tmp_path):
    current = [quote()]
    engine = FakeEngine()
    board = make_board(tmp_path, engine_factory=lambda _: engine, quote_reader=lambda _: list(current))
    try:
        board.start()
        wait_for(lambda: board.round_count == 1)
        current[0] = quote(price=10.5)
        wait_for(lambda: board.round_count == 2)
        assert len(board.snapshot()['stocks']) == 1
    finally:
        shutdown(board)


def test_http_page_toggle_and_origin_protection(tmp_path):
    board = make_board(tmp_path, engine_factory=lambda _: FakeEngine(), quote_reader=lambda _: [quote()])
    with web.BoardServer(('127.0.0.1', 0), board) as server:
        server_thread = threading.Thread(target=server.serve_forever, daemon=True)
        server_thread.start()
        base = f'http://127.0.0.1:{server.server_port}'
        def request(path, method='GET', origin=None):
            req = Request(base + path, method=method, headers={'Origin': origin} if origin else {})
            with urlopen(req, timeout=5) as response:
                return response.read().decode('utf-8')
        try:
            assert '盘中信号' in request('/')
            assert not json.loads(request('/api/status'))['enabled']
            with pytest.raises(HTTPError) as exc:
                request('/api/start', 'POST', 'https://unrelated.example')
            assert exc.value.code == 403 and not board.enabled
            assert json.loads(request('/api/start', 'POST', base))['enabled']
            wait_for(lambda: board.round_count == 1)
            assert json.loads(request('/api/status'))['count'] == 1
            assert not json.loads(request('/api/stop', 'POST', base))['enabled']
            with pytest.raises(HTTPError) as exc:
                request('/api/start')
            assert exc.value.code == 404
        finally:
            shutdown(board)
            server.shutdown()
            server_thread.join(5)


def test_real_engine_calculation_writes_only_isolated_hits(tmp_path):
    # 使用真实三因子引擎及其五日强底尾部，验证页面接收到的不是模拟协议。
    import numpy as np
    import pandas as pd
    from realtime_factor_core import CodeRuntimeState, RealtimeFactorEngine, save_runtime_states
    state = CodeRuntimeState(
        htsc_code='000001.SZ', state_date='2026-09-23', history_dates=['2026-09-23'],
        open_history=np.array([10.]), high_history=np.array([11.]), low_history=np.array([9.]),
        close_history=np.array([10.]), volume_history=np.array([10000.]), float_shares=0.,
        prior_super_strong_no_concentration=np.array([0., 0., 0., 1.]),
    )
    state_db = tmp_path / 'realtime_factor_state' / 'factor_state.sqlite'
    save_runtime_states(state_db, [state], trading_day=DAY)
    # 隔离历史样本提供可核实的无事件来源，不调用当天实盘认证。
    raw_dir = tmp_path / 'stock_adj_daily_raw/year=2026/month=09'
    raw_dir.mkdir(parents=True)
    pd.DataFrame({'htsc_code': pd.Series(dtype=str), 'time': pd.Series(dtype='datetime64[ns]'),
                  'dr': pd.Series(dtype=float)}).to_parquet(raw_dir / 'merged.parquet')
    segments = tmp_path / 'stock_adj_daily/adj_factor_segments.parquet'
    segments.parent.mkdir()
    pd.DataFrame({'htsc_code': pd.Series(dtype=str), 'begin_date': pd.Series(dtype='datetime64[ns]'),
                  'xdy': pd.Series(dtype=float)}).to_parquet(segments)
    market = tmp_path / 'temp_today_data' / f'market_cache_{DAY}.sqlite'
    market.parent.mkdir()
    with closing(sqlite3.connect(market)) as conn:
        conn.execute('CREATE TABLE latest_quote(htsc_code TEXT, ts TEXT, last_price REAL, open REAL, '
                     'high REAL, low REAL, last_close REAL, amount REAL, volume REAL, pvolume REAL)')
        conn.execute('INSERT INTO latest_quote VALUES(?,?,?,?,?,?,?,?,?,?)', tuple(quote().values()))
        conn.commit()
    before_state, before_market = state_db.read_bytes(), market.read_bytes()
    board = web.SignalBoard(tmp_path, clock=lambda: NOW, interval=.02,
                            signal_log_dir=tmp_path / '每日信号log', market_writer_factory=FakeWriter,
                            engine_factory=lambda path: RealtimeFactorEngine.from_state_db(
                                path, adjustment_mode='historical_reconstruction', adjustment_data_root=tmp_path))
    try:
        board.start_market()
        wait_for(lambda: board.snapshot()['market_ready'])
        board.start()
        wait_for(lambda: board.round_count == 1 or board.status == 'error')
        assert board.status != 'error', board.message
        stocks = board.snapshot()['stocks']
        assert stocks[0]['htsc_code'] == '000001.SZ'
        assert any(s['key'] == 'tdx_five_day_level6_no_concentration' for s in stocks[0]['signals'])
        assert state_db.read_bytes() == before_state and market.read_bytes() == before_market
    finally:
        shutdown(board)


@pytest.mark.parametrize('legacy', [False, True])
def test_bulk_hit_read_preserves_binary_prices_and_order(tmp_path, legacy):
    import math
    import random
    board = web.SignalBoard(tmp_path, clock=lambda: NOW, signal_log_dir=tmp_path / 'logs')
    rng = random.Random(19)
    prices = [31.78, 28.29, 10.97, 69.82000000000001, None, 0., 5e-324,
              1.7976931348623157e308, -31.78]
    prices += [math.ldexp(rng.random(), rng.randrange(-1070, 1023)) for _ in range(200)]
    board._save_hits([hit(code=f'{i:06d}.SZ', price=price) for i, price in enumerate(prices)])
    if legacy:
        with closing(sqlite3.connect(board.hits_db)) as conn:
            conn.execute('DROP TABLE latest_hits')
            conn.commit()
    rows = board._read_hits()
    assert len(rows) == len(prices)
    assert [r['htsc_code'] for r in rows] == [f'{i:06d}.SZ' for i in reversed(range(len(prices)))]
    assert {r['htsc_code']: r['first_price'] for r in rows} == {f'{i:06d}.SZ': p for i, p in enumerate(prices)}
    assert board._read_hits('2026-09-23') == []


def test_two_switches_require_collection_and_stop_independently(tmp_path):
    create_state(tmp_path)
    writer = FakeWriter()
    writer.is_ready = False
    launches = []
    def factory(*args):
        launches.append(args)
        return writer
    board = web.SignalBoard(tmp_path, clock=lambda: NOW, interval=.01,
                            signal_log_dir=tmp_path / 'logs', market_writer_factory=factory,
                            engine_factory=lambda _: FakeEngine(), quote_reader=lambda _: [quote()])
    try:
        with pytest.raises(ValueError, match='先开启行情采集'):
            board.start()
        board.start_market()
        board.start_market()
        wait_for(lambda: len(launches) == 1)
        with pytest.raises(ValueError, match='首次写入'):
            board.start()
        assert board.round_count == 0 and not board.enabled
        writer.is_ready = True
        wait_for(lambda: board.snapshot()['market_ready'])
        board.start()
        wait_for(lambda: board.round_count == 1)
        shutdown(board, market=False)
        assert board.snapshot()['market_running'] and board.snapshot()['market_ready']
        assert not writer.stop_requested
        board.start()
        wait_for(lambda: board.round_count == 2)
        shutdown(board)
        assert writer.stop_requested and not board.snapshot()['market_running']
        with pytest.raises(ValueError, match='先开启行情采集'):
            board.start()
    finally:
        shutdown(board)


@pytest.mark.parametrize('crash', [False, True])
def test_collector_stop_or_crash_discards_inflight_signal(tmp_path, crash):
    entered, release = threading.Event(), threading.Event()
    engine = FakeEngine(entered=entered, release=release)
    board = make_board(tmp_path, engine_factory=lambda _: engine, quote_reader=lambda _: [quote()])
    try:
        board.start()
        assert entered.wait(5)
        if crash:
            board.market_process.exit_code = 7
            wait_for(lambda: board.market_status == 'error')
        else:
            board.stop_market()
        release.set()
        wait_for(lambda: not board.thread.is_alive())
        assert board.round_count == 0 and not board.snapshot()['enabled']
        assert board.snapshot()['stocks'] == []
        if crash:
            assert '7' in board.snapshot()['market_message']
    finally:
        release.set()
        shutdown(board)


def test_collection_start_failure_never_allows_calculation(tmp_path):
    def fail(*args):
        raise OSError('模拟启动失败')
    board = web.SignalBoard(tmp_path, clock=lambda: NOW, interval=.01, market_writer_factory=fail)
    try:
        board.start_market()
        wait_for(lambda: not board.market_thread.is_alive())
        assert board.snapshot()['market_status'] == 'error'
        assert '模拟启动失败' in board.snapshot()['market_message']
        with pytest.raises(ValueError, match='先开启行情采集'):
            board.start()
    finally:
        shutdown(board)


def test_collection_without_premarket_state_is_allowed(tmp_path):
    board = web.SignalBoard(tmp_path, clock=lambda: NOW, interval=.01, market_writer_factory=FakeWriter)
    try:
        board.start_market()
        wait_for(lambda: board.snapshot()['market_ready'])
        with pytest.raises(ValueError, match='缺少盘前状态'):
            board.start()
        assert board.snapshot()['market_running'] and not board.enabled
    finally:
        shutdown(board)


def test_market_closes_at_end_of_day_without_computation(tmp_path):
    board = make_board(tmp_path)
    try:
        board.clock = lambda: NOW.replace(hour=15, minute=5)
        wait_for(lambda: not board.market_thread.is_alive())
        assert board.snapshot()['market_status'] == 'closed'
        assert not board.snapshot()['market_running']
        assert not board.hits_db.exists()
    finally:
        shutdown(board)


def test_http_market_controls_are_independent_and_required(tmp_path):
    create_state(tmp_path)
    board = web.SignalBoard(tmp_path, clock=lambda: NOW, interval=.01, market_writer_factory=FakeWriter)
    with web.BoardServer(('127.0.0.1', 0), board) as server:
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        base = f'http://127.0.0.1:{server.server_port}'
        def post(path, origin=None):
            req = Request(base + path, method='POST', headers={'Origin': origin or base})
            with urlopen(req, timeout=5) as response:
                return json.load(response)
        try:
            with pytest.raises(HTTPError) as exc:
                post('/api/start')
            assert exc.value.code == 409
            with pytest.raises(HTTPError) as exc:
                post('/api/market/start', 'http://foreign.example')
            assert exc.value.code == 403
            assert post('/api/market/start')['market_enabled']
            wait_for(lambda: board.snapshot()['market_ready'])
            assert not board.enabled
            assert post('/api/stop')['market_running']
            assert not post('/api/market/stop')['market_enabled']
            wait_for(lambda: not board.market_thread.is_alive())
        finally:
            shutdown(board)
            server.shutdown()
            worker.join(5)
