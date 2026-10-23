# -*- coding: utf-8 -*-
"""隔离 QMT 的采集进程生命周期测试，不连接真实行情或生产数据库。"""
import importlib.util
import io
import json
import os
import sqlite3
import subprocess
import sys
import threading
import time
import types
from contextlib import closing
from datetime import datetime
from pathlib import Path

import pytest

SCRIPT = Path(__file__).with_name('实时行情写入SQLite.py')


@pytest.fixture
def writer(monkeypatch):
    fake = types.ModuleType('xtquant')
    fake.xtdata = types.SimpleNamespace()
    monkeypatch.setitem(sys.modules, 'xtquant', fake)
    spec = importlib.util.spec_from_file_location('realtime_writer_isolated', SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_lock_prevents_duplicate_and_releases(writer, tmp_path):
    db = tmp_path / 'cache.sqlite'
    with writer.writer_lock(db):
        with pytest.raises(RuntimeError, match='已有采集进程'):
            with writer.writer_lock(db):
                pytest.fail('同缓存同时持有两个锁')
    with writer.writer_lock(db):
        pass


@pytest.mark.parametrize('text', ['', 'stop\n', 'ignored\n'])
def test_pipe_stop_and_parent_eof(writer, monkeypatch, text):
    stop = threading.Event()
    monkeypatch.setattr(sys, 'stdin', io.StringIO(text))
    writer.watch_stdin_stop(stop)
    assert stop.is_set()


def test_stop_while_fetching_prevents_new_write(writer, monkeypatch, tmp_path):
    stop = threading.Event()
    monkeypatch.setattr(writer, 'is_after_realtime_stop_time', lambda: False)
    def fetch(_):
        stop.set()
        return {'000001.SZ': {'lastPrice': 10}}
    monkeypatch.setattr(writer, 'fetch_full_tick', fetch)
    monkeypatch.setattr(writer, 'write_tick_batch', lambda *a, **kw: pytest.fail('停止后不能写入'))
    writer.run_loop(tmp_path / 'cache.sqlite', ['000001.SZ'], .01, 60, stop_event=stop)


def test_end_of_day_is_checked_inside_loop(writer, monkeypatch, tmp_path):
    monkeypatch.setattr(writer, 'is_after_realtime_stop_time', lambda: True)
    monkeypatch.setattr(writer, 'fetch_full_tick', lambda *a: pytest.fail('收盘后不能继续取数'))
    writer.run_loop(tmp_path / 'cache.sqlite', ['000001.SZ'], .01, 60)


def test_failed_batch_preserves_original_error_instead_of_unbound_stats(writer, monkeypatch, tmp_path):
    monkeypatch.setattr(writer, 'upsert_tick_snapshots', lambda *a, **kw: (_ for _ in ()).throw(OSError('磁盘写入失败')))
    written, skipped, stats = writer.write_tick_batch(tmp_path / 'cache.sqlite',
        {'000001.SZ': {'lastPrice': 10, 'time': '2026-09-24 09:30:00'}}, {'000001.SZ'})
    assert written == 0 and skipped == 1 and stats['commit_sec'] == 0


def test_real_child_process_graceful_stop_flushes_snapshot_and_releases_lock(tmp_path):
    # 子进程执行真实采集入口，只替换数据源与时钟。
    wrapper = tmp_path / 'isolated_writer.py'
    wrapper.write_text('''import sys, types, importlib.util
from datetime import datetime
fake = types.ModuleType('xtquant')
fake.xtdata = types.SimpleNamespace()
sys.modules['xtquant'] = fake
script = sys.argv.pop(1)
spec = importlib.util.spec_from_file_location('isolated_writer', script)
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)
class Clock(datetime):
    @classmethod
    def now(cls): return cls(2026, 9, 24, 9, 31)
m.datetime = Clock
m.fetch_full_tick = lambda codes: {codes[0]: {'time':'2026-09-24 09:31:00', 'lastPrice':10, 'open':10, 'high':11, 'low':9, 'volume':100}}
m.main()
''', encoding='utf-8')
    db = tmp_path / 'cache.sqlite'
    ready = tmp_path / 'ready.txt'
    args = [sys.executable, '-u', str(wrapper), str(SCRIPT), '--codes', '000001.SZ',
            '--db-path', str(db), '--stop-on-stdin', '--ready-file', str(ready), '--interval-sec', '.1']
    child = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                             creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    try:
        deadline = time.monotonic() + 10
        while not ready.exists() and child.poll() is None and time.monotonic() < deadline:
            time.sleep(.02)
        assert ready.exists(), '子进程未完成首轮写入'
        child.stdin.close()
        assert child.wait(timeout=10) == 0
        with closing(sqlite3.connect(db)) as conn:
            assert conn.execute('SELECT COUNT(*) FROM latest_quote').fetchone()[0] == 1
            assert conn.execute('SELECT COUNT(*) FROM tick_snapshot').fetchone()[0] == 1
            assert conn.execute('PRAGMA integrity_check').fetchone()[0] == 'ok'
        before = db.stat().st_mtime_ns
        time.sleep(.15)
        assert db.stat().st_mtime_ns == before
        # 第二次进程可取得同库锁；stdin 立即关闭则不进行新的行情写入。
        again = subprocess.run(args, input=b'', stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=10)
        assert again.returncode == 0, again.stdout.decode('utf-8', errors='replace')
    finally:
        if child.poll() is None:
            child.kill()
            child.wait(timeout=5)
        child.stdout.close()
