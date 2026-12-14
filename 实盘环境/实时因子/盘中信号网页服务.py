# -*- coding: utf-8 -*-
"""盘中九项可选信号观察页：独立采集/计算开关、只读行情、每日首次命中持久化。"""
from __future__ import annotations

import argparse
import gc
import json
import math
import os
import re
import subprocess
import sqlite3
import sys
import tempfile
import threading
import time as time_module
import uuid
import webbrowser
from contextlib import closing
from datetime import datetime, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse


ROOT = Path(__file__).resolve().parents[2]
PAGE = ROOT / "可视化" / "盘中信号" / "index.html"
STOCK_UNIVERSE = ROOT / "全市场股票代码" / "universe.parquet"
SIGNALS = {
    "hong_historical_bottom": "洪历史大底",
    "hong_near_historical_bottom": "洪近历史大底",
    "hong_major_bottom": "洪大底",
    "hong_small_bottom": "洪小底",
    "hong_mini_bottom": "洪迷你底",
    "hong_ultra_mini_bottom": "洪超迷你底",
    "total_buy_signal": "次买入信号",
    "tdx_five_day_level6_no_concentration": "五日内六级（去掉集中总）",
    "sell_factor_1_5_120": "弱卖因子（1.5-120）",
}
DEFAULT_SIGNALS = ("total_buy_signal", "tdx_five_day_level6_no_concentration", "sell_factor_1_5_120")


def read_quotes(path: Path) -> list[dict]:
    # 独立读取协议与原实时脚本一致，不能连接行情 SDK 或写 market_cache。
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)) as conn:
        conn.row_factory = sqlite3.Row
        return [dict(row) for row in conn.execute(
            "SELECT htsc_code, ts, last_price, open, high, low, last_close, "
            "amount, volume, pvolume FROM latest_quote WHERE last_price > 0 ORDER BY htsc_code"
        )]


def fresh_quotes(quotes: list[dict], now: datetime) -> list[dict]:
    result = []
    for quote in quotes:
        try:
            tick = datetime.fromisoformat(str(quote.get("ts", "")))
            age = (now - tick).total_seconds()
            prices = [float(quote[field]) for field in ("last_price", "open", "high", "low")]
            if (tick.date() == now.date() and -5 <= age <= 180
                    and all(math.isfinite(value) and value > 0 for value in prices)):
                result.append(quote)
        except (ValueError, TypeError, KeyError):
            continue
    return result


def session_state(now: datetime) -> str:
    if now.weekday() >= 5 or now.time() >= time(15, 5):
        return "closed"
    if time(9, 30) <= now.time() <= time(11, 30) or time(13) <= now.time() < time(15, 5):
        return "open"
    return "waiting"


def make_engine(path: Path):
    # 沿用现有公共计算引擎，不改变三因子公式；延迟加载以便页面即时响应。
    from realtime_factor_core import RealtimeFactorEngine
    engine = RealtimeFactorEngine.from_state_db(path)
    engine._frame_cache.retain_inactive_columns = True
    print(f"[ENGINE] pid={os.getpid()} retain_inactive_columns="
          f"{engine._frame_cache.retain_inactive_columns}", flush=True)
    return engine


def find_market_writer(market_db: Path):
    """只识别写入同一日缓存的既有行情进程，避免重复订阅。"""
    import psutil
    script = (ROOT / "工具" / "实时行情写入SQLite.py").resolve()
    target = market_db.resolve()
    default = Path(r"D:\database\temp_today_data") / f"market_cache_{datetime.now():%Y-%m-%d}.sqlite"
    for process in psutil.process_iter(["cmdline", "cwd"]):
        try:
            command = process.info.get("cmdline") or []
            cwd = Path(process.info.get("cwd") or ROOT)
            if not any((cwd / part).resolve() == script for part in command[1:] if part.endswith(".py")):
                continue
            db_argument = None
            for index, part in enumerate(command):
                if part == "--db-path" and index + 1 < len(command):
                    db_argument = command[index + 1]
                elif part.startswith("--db-path="):
                    db_argument = part.split("=", 1)[1]
            actual = (cwd / db_argument).resolve() if db_argument else default.resolve()
            if actual == target and process.pid != os.getpid():
                return process
        except (psutil.Error, OSError):
            continue
    return None


class MarketWriter:
    """仅管理本次创建的 Popen 句柄，关闭输入管道请求提交/清空快照后退出。"""
    def __init__(self, market_db: Path, data_root: Path, day: str):
        if find_market_writer(market_db) is not None:
            raise ValueError("已有外部行情采集写入当天缓存，请先关闭它，再用本页面统一开关")
        script = ROOT / "工具" / "实时行情写入SQLite.py"
        log_dir = data_root / "intraday_signal_web"
        log_dir.mkdir(parents=True, exist_ok=True)
        self.log_path = log_dir / f"market_writer_{day}.log"
        self.ready_path = log_dir / f"market_writer_{uuid.uuid4().hex}.ready"
        self.started = time_module.monotonic()
        with self.log_path.open("ab") as log_handle:
            self.process = subprocess.Popen(
                [sys.executable, "-u", str(script), "--db-path", str(market_db),
                 "--stop-on-stdin", "--ready-file", str(self.ready_path)],
                cwd=str(ROOT), stdin=subprocess.PIPE, stdout=log_handle, stderr=subprocess.STDOUT,
                env={**os.environ, "PYTHONIOENCODING": "utf-8"},
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )

    def poll(self):
        return self.process.poll()

    def ready(self) -> bool:
        if self.ready_path.exists():
            return True
        if time_module.monotonic() - self.started > 120:
            raise RuntimeError(f"行情启动后 120 秒内未成功写入，请检查 QMT 连接。日志：{self.log_path}")
        return False

    def request_stop(self) -> None:
        if self.process.stdin and not self.process.stdin.closed:
            self.process.stdin.close()

    def finish(self) -> None:
        self.request_stop()
        try:
            self.process.wait(timeout=40)
        except subprocess.TimeoutExpired:
            # SDK 卡住时只终止本次子进程；SQLite 事务负责回滚，不能删除 WAL。
            self.process.terminate()
            self.process.wait(timeout=5)
            raise RuntimeError("行情采集超过 40 秒未正常退出，已终止本次采集；请检查采集日志")
        finally:
            if self.poll() is not None:
                self.ready_path.unlink(missing_ok=True)


class SignalBoard:
    def __init__(self, data_root: Path = Path(r"D:\database"), *, clock=datetime.now,
                 engine_factory=make_engine, quote_reader=read_quotes, interval: float = 3.0,
                 signal_log_dir: Path | None = None, market_writer_factory=MarketWriter):
        self.data_root = Path(data_root)
        self.state_db = self.data_root / "realtime_factor_state" / "factor_state.sqlite"
        self.hits_db = self.data_root / "intraday_signal_web" / "signal_hits.sqlite"
        self.signal_log_dir = Path(signal_log_dir) if signal_log_dir is not None else ROOT / "实盘环境" / "每日信号log"
        self.clock = clock
        self.engine_factory = engine_factory
        self.quote_reader = quote_reader
        self.interval = interval
        self.lock = threading.RLock()
        self.stop_event = threading.Event()
        self.thread = None
        self.day = clock().strftime("%Y-%m-%d")
        self.enabled = False
        self.status = "paused"
        self.message = "已关闭，开启后计算当日实时信号"
        self.round_count = 0
        self.last_calculated_at = ""
        self.recent_output_times = []
        self.recent_calculation_seconds = []
        self.last_quote_at = ""
        self.quote_count = 0
        self.missing_state_count = 0
        self.market_writer_factory = market_writer_factory
        self.market_process = None
        self.market_db = self.data_root / "temp_today_data" / f"market_cache_{self.day}.sqlite"
        self.market_thread = None
        self.market_stop_event = threading.Event()
        self.market_enabled = False
        self.market_ready = False
        self.market_status = "paused"
        self.market_message = "行情采集已关闭"
        self._stock_names = {}
        self._stock_names_version = None
        self.selection_path = self.hits_db.with_name("selected_signals.json")
        self.selected_signals = tuple(DEFAULT_SIGNALS)
        if self.selection_path.exists():
            self.selected_signals = self._validated_selection(json.loads(self.selection_path.read_text(encoding="utf-8")))
        self.active_signals = self.selected_signals
        self.hong_ready_counts = {}
        self.prepared_code_count = 0
        self.pool_path = self.hits_db.with_name("stock_pool.json")
        self.stock_pool = {"mode": "all", "codes": []}
        if self.pool_path.exists():
            self.stock_pool = self._validated_pool(json.loads(self.pool_path.read_text(encoding="utf-8")))
        self.active_stock_pool = self.stock_pool
        self.pool_counts = None
        self._pool_state_codes = set()
        self._pool_state_version = None

    @staticmethod
    def _validated_pool(value) -> dict:
        if (not isinstance(value, dict) or set(value) != {"mode", "codes"}
                or value["mode"] not in ("all", "custom") or not isinstance(value["codes"], list)
                or len(value["codes"]) > 10000
                or any(not isinstance(code, str) or not re.fullmatch(r"\d{6}\.(SH|SZ|BJ)", code)
                       for code in value["codes"])
                or len(set(value["codes"])) != len(value["codes"])
                or (value["mode"] == "custom" and not value["codes"])
                or (value["mode"] == "all" and value["codes"])):
            raise ValueError("股票池配置无效；自定义股票池不能为空，不能自动扩大为全市场")
        return {"mode": value["mode"], "codes": sorted(value["codes"])}

    def _pool_catalog(self) -> dict[str, str]:
        names = dict(self._read_stock_names())
        try:
            stat = self.state_db.stat()
            version = (stat.st_mtime_ns, stat.st_size)
            if version != self._pool_state_version:
                with closing(sqlite3.connect(self.state_db.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
                    self._pool_state_codes = {str(row[0]).upper() for row in conn.execute("SELECT htsc_code FROM code_state")}
                self._pool_state_version = version
        except (OSError, sqlite3.Error):
            pass
        for code in self._pool_state_codes:
            names.setdefault(code, "")
        return names

    def preview_stock_pool(self, payload) -> dict:
        if (not isinstance(payload, dict) or set(payload) != {"mode", "text"}
                or payload["mode"] not in ("all", "custom") or not isinstance(payload["text"], str)
                or len(payload["text"]) > 200000):
            raise ValueError("请提交 mode（all/custom）和股票代码文本 text")
        with self.lock:
            if payload["mode"] == "all":
                return dict(mode="all", codes=[], stocks=[], errors=[], unverified_codes=[], duplicates=0, can_apply=True)
            catalog = self._pool_catalog()
            by_number = {}
            for code in catalog:
                by_number.setdefault(code.split(".")[0], []).append(code)
            tokens = [token.upper() for token in re.split(r"[\s,，;；、]+", payload["text"].strip()) if token]
            if len(tokens) > 10000:
                raise ValueError("一次最多输入 10000 个代码")
            codes, errors, unverified = set(), [], set()
            duplicates = 0
            for token in tokens:
                if not re.fullmatch(r"\d{6}(?:\.(?:SH|SZ|BJ))?", token):
                    errors.append(f"{token[:80]}：代码格式无效")
                    continue
                candidates = by_number.get(token.split(".")[0], [])
                if "." not in token:
                    if len(candidates) != 1:
                        errors.append(f"{token}：无法唯一确认，请填写交易所后缀（如 .SH / .SZ / .BJ）")
                        continue
                    token = candidates[0]
                elif token not in catalog:
                    if candidates:
                        errors.append(f"{token}：交易所与本地记录不符（{'、'.join(candidates)}）")
                        continue
                    unverified.add(token)
                if token in codes:
                    duplicates += 1
                codes.add(token)
            if not tokens:
                errors.append("自定义股票池不能为空；清空编辑框不会改变已应用的范围")
            return dict(mode="custom", codes=sorted(codes),
                        stocks=[dict(code=code, name=catalog.get(code, ""), verified=code not in unverified) for code in sorted(codes)],
                        errors=errors, unverified_codes=sorted(unverified), duplicates=duplicates,
                        can_apply=bool(codes) and not errors)

    def select_stock_pool(self, payload) -> dict:
        with self.lock:
            preview = self.preview_stock_pool(payload)
            if not preview["can_apply"]:
                raise ValueError("；".join(preview["errors"][:12]))
            pool = self._validated_pool({"mode": preview["mode"], "codes": preview["codes"]})
            if pool != self.stock_pool:
                self.pool_path.parent.mkdir(parents=True, exist_ok=True)
                temporary = None
                try:
                    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=self.pool_path.parent,
                                                     suffix=".tmp", delete=False) as handle:
                        temporary = Path(handle.name)
                        json.dump(pool, handle, ensure_ascii=False)
                        handle.flush()
                        os.fsync(handle.fileno())
                    os.replace(temporary, self.pool_path)
                finally:
                    if temporary is not None:
                        temporary.unlink(missing_ok=True)
                self.stock_pool = pool
            return self.snapshot()

    @staticmethod
    def _validated_selection(values) -> tuple[str, ...]:
        if (not isinstance(values, list) or len(values) > len(SIGNALS)
                or any(not isinstance(value, str) or value not in SIGNALS for value in values)
                or len(set(values)) != len(values)):
            raise ValueError("请选择支持的信号，不能重复或包含洪抄底总分")
        return tuple(name for name in SIGNALS if name in values)

    def select_signals(self, values) -> dict:
        selected = self._validated_selection(values)
        with self.lock:
            if selected != self.selected_signals:
                self.selection_path.parent.mkdir(parents=True, exist_ok=True)
                temporary = None
                try:
                    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=self.selection_path.parent,
                                                     suffix=".tmp", delete=False) as handle:
                        temporary = Path(handle.name)
                        json.dump(list(selected), handle, ensure_ascii=False)
                        handle.flush()
                        os.fsync(handle.fileno())
                    os.replace(temporary, self.selection_path)
                finally:
                    if temporary is not None:
                        temporary.unlink(missing_ok=True)
                self.selected_signals = selected
            return self.snapshot()

    def _read_stock_names(self) -> dict[str, str]:
        # 仅展示元数据；文件变化才重读，缺失/更新中仍保留信号和上次可用名称。
        try:
            stat = STOCK_UNIVERSE.stat()
            version = (stat.st_mtime_ns, stat.st_size)
            if version != self._stock_names_version:
                import pyarrow.parquet as pq
                rows = pq.read_table(STOCK_UNIVERSE, columns=["htsc_code", "name"]).to_pylist()
                names = {str(row["htsc_code"]).strip().upper(): str(row["name"]).strip()
                         for row in rows if row["htsc_code"] and row["name"]}
                self._stock_names = names
                self._stock_names_version = version
        except (OSError, ValueError, ImportError):
            pass
        return self._stock_names

    def _check_state(self, day: str) -> None:
        if not self.state_db.exists():
            raise ValueError("缺少盘前状态，请先完成每日信号更新和盘前准备")
        with closing(sqlite3.connect(self.state_db.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
            meta = dict(conn.execute("SELECT key, value FROM state_meta"))
            count, latest = conn.execute("SELECT COUNT(*), MAX(state_date) FROM code_state").fetchone()
        if meta.get("trading_day") != day:
            raise ValueError(f"盘前状态用于 {meta.get('trading_day', '未知日期')}，请先准备 {day} 的状态")
        if not count or not latest or latest >= day:
            raise ValueError("盘前历史为空或已包含今天行情，请检查盘前准备结果")

    def _reset_day(self) -> None:
        today = self.clock().strftime("%Y-%m-%d")
        if (today != self.day and not (self.thread and self.thread.is_alive())
                and not (self.market_thread and self.market_thread.is_alive())):
            self.day = today
            self.enabled = False
            self.status = "paused"
            self.message = "新交易日，请完成盘前准备后开启"
            self.round_count = self.quote_count = self.missing_state_count = 0
            self.last_calculated_at = self.last_quote_at = ""
            self.recent_output_times = []
            self.recent_calculation_seconds = []
            self.hong_ready_counts = {}
            self.prepared_code_count = 0
            self.pool_counts = None

    def _market_available(self) -> bool:
        return (self.market_enabled and self.market_ready and self.market_process is not None
                and self.market_process.poll() is None and self.clock().strftime("%Y-%m-%d") == self.day)

    def start_market(self) -> dict:
        with self.lock:
            self._reset_day()
            if self.market_enabled:
                return self.snapshot()
            if self.market_thread and self.market_thread.is_alive():
                raise ValueError("行情采集正在关闭，请稍后重试")
            if self.market_process is not None and self.market_process.poll() is None:
                raise ValueError("上一采集进程尚未退出，请检查采集日志")
            if session_state(self.clock()) == "closed":
                raise ValueError("当前已收盘或为周末，请在交易日 15:05 前开启采集")
            self.market_db = self.data_root / "temp_today_data" / f"market_cache_{self.day}.sqlite"
            self.market_stop_event.clear()
            self.market_enabled = True
            self.market_ready = False
            self.market_status, self.market_message = "starting", "正在启动行情采集，等待首次写入"
            self.market_thread = threading.Thread(target=self._monitor_market, name="market-writer-monitor", daemon=True)
            try:
                self.market_thread.start()
            except Exception:
                self.market_enabled = False
                self.market_status = "error"
                raise
            return self.snapshot()

    def stop_market(self) -> dict:
        with self.lock:
            self.stop()  # 先冻结信号发布，之后请求采集正常退出。
            self.market_enabled = self.market_ready = False
            self.market_stop_event.set()
            if self.market_process is not None:
                self.market_process.request_stop()
            alive = self.market_thread is not None and self.market_thread.is_alive()
            self.market_status = "stopping" if alive else "paused"
            self.market_message = "正在关闭行情采集" if alive else "行情采集已关闭"
            return self.snapshot()

    def _monitor_market(self) -> None:
        failure = None
        closed = False
        try:
            with self.lock:
                if self.market_stop_event.is_set():
                    return
                self.market_process = self.market_writer_factory(self.market_db, self.data_root, self.day)
            while not self.market_stop_event.is_set():
                now = self.clock()
                if now.strftime("%Y-%m-%d") != self.day or session_state(now) == "closed":
                    closed = True
                    break
                if self.market_process.poll() is not None:
                    raise RuntimeError(f"采集进程已退出（退出码 {self.market_process.poll()}），请检查 QMT 连接及采集日志")
                ready = self.market_process.ready()
                with self.lock:
                    if self.market_stop_event.is_set():
                        break
                    self.market_ready = ready
                    self.market_status = "running" if ready else "starting"
                    self.market_message = "行情采集中，可以开启信号计算" if ready else "采集已启动，等待首次成功写入"
                self.market_stop_event.wait(min(self.interval, 1.0))
        except Exception as exc:
            failure = str(exc)
        finally:
            with self.lock:
                self.market_enabled = self.market_ready = False
                self.stop()
                self.market_status, self.market_message = "stopping", "正在结束行情采集"
            try:
                if self.market_process is not None:
                    self.market_process.finish()
            except Exception as exc:
                failure = f"{failure or ''} 关闭异常：{exc}".strip()
            with self.lock:
                self.market_status = "error" if failure else "closed" if closed else "paused"
                self.market_message = failure or ("收盘或跨日，行情采集已结束" if closed else "行情采集已关闭")

    def start(self) -> dict:
        with self.lock:
            self._reset_day()
            if self.enabled:
                return self.snapshot()
            if self.thread and self.thread.is_alive():
                raise ValueError("正在结束当前一轮，请稍后再开启")
            if session_state(self.clock()) == "closed":
                raise ValueError("当前已收盘或为周末，请在交易日 15:05 前开启")
            if not self._market_available():
                raise ValueError("请先开启行情采集，等待首次写入成功后再开启信号计算")
            self._check_state(self.day)
            self.market_db = self.data_root / "temp_today_data" / f"market_cache_{self.day}.sqlite"
            self._sync_daily_signal_log()
            self.stop_event.clear()
            self.enabled = True
            self.status = "waiting"
            self.message = "计算已开启，等待交易时段及新行情"
            self.thread = threading.Thread(target=self._run, name="intraday-signal-board", daemon=True)
            self.thread.start()
            return self.snapshot()

    def stop(self) -> dict:
        with self.lock:
            self.enabled = False
            self.stop_event.set()
            alive = self.thread is not None and self.thread.is_alive()
            self.status = "stopping" if alive else "paused"
            self.message = "正在结束当前一轮，列表已冻结" if alive else "计算已关闭，保留今日股票"
            return self.snapshot()

    def _set_status(self, status: str, message: str) -> None:
        with self.lock:
            if not self.stop_event.is_set():
                self.status, self.message = status, message

    def _save_hits(self, events: list[dict]) -> None:
        if not events:
            return
        self.hits_db.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.hits_db, timeout=5)) as conn:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("""CREATE TABLE IF NOT EXISTS first_hits (
                trading_day TEXT NOT NULL, htsc_code TEXT NOT NULL, signal_name TEXT NOT NULL,
                signal_time TEXT NOT NULL, source_tick_ts TEXT, last_price REAL,
                PRIMARY KEY(trading_day, htsc_code, signal_name)
            )""")
            # 首次命中与每日日志保留原口径，最近命中单独更新，避免重复信号停止刷新排序。
            conn.execute("""CREATE TABLE IF NOT EXISTS latest_hits (
                trading_day TEXT NOT NULL, htsc_code TEXT NOT NULL, signal_name TEXT NOT NULL,
                last_signal_time TEXT NOT NULL,
                PRIMARY KEY(trading_day, htsc_code, signal_name)
            )""")
            rows = [
                (self.day, str(e["htsc_code"]), str(e["signal_name"]), str(e["signal_time"]),
                 e.get("source_tick_ts"), e.get("last_price"))
                for e in events if e.get("signal_name") in SIGNALS and float(e.get("signal_value", 0)) > 0
            ]
            conn.executemany("INSERT OR IGNORE INTO first_hits VALUES(?,?,?,?,?,?)", rows)
            conn.executemany(
                "INSERT INTO latest_hits VALUES(?,?,?,?) "
                "ON CONFLICT(trading_day,htsc_code,signal_name) DO UPDATE SET "
                "last_signal_time=excluded.last_signal_time "
                "WHERE excluded.last_signal_time > latest_hits.last_signal_time",
                [row[:4] for row in rows],
            )
            conn.commit()
        self._sync_daily_signal_log()

    def _save_factor_snapshot(self, *, quotes, details, selected, finished) -> None:
        """发布已计算的末值供量化因子页读取，不使用首次命中记录推导当前值。"""
        if not details:
            return
        from realtime_factor_core import FACTOR_FORMULA_VERSION
        selected = set(selected)
        quote_map = {q["htsc_code"]: q for q in quotes}
        components_allowed = {
            "mac_total", "r_condition", "j_overbought_factor", "bottom_fishing_score",
            "kline_bottom", "top_escape_score", "concentration_total_score", "chip_peak_score",
        }
        stocks = {}
        for code, name, value, _engine_value, _status, _score, components in details:
            if code not in quote_map or name not in selected:
                continue
            values = stocks.setdefault(code, {})
            values[name] = value
            for key in components_allowed.intersection(components):
                # 某信号没有执行筹码确认时，不覆盖另一信号已经计算的有效分量。
                if components[key] is not None or key not in values:
                    values[key] = components[key]
        if not stocks:
            return
        rows = []
        for code, values in stocks.items():
            tick = datetime.fromisoformat(str(quote_map[code]["ts"]))
            if tick.tzinfo is not None or tick.strftime("%Y-%m-%d") != self.day:
                raise ValueError("因子快照只接受当日北京时间行情")
            quote_at = tick.isoformat(" ")
            clean = {}
            for name, value in values.items():
                number = float(value) if value is not None else None
                clean[name] = number if number is not None and math.isfinite(number) else None
            rows.append((code, quote_at, clean))
        root = self.hits_db.parent / "factor_snapshots"
        root.mkdir(parents=True, exist_ok=True)
        path = root / f"factor_snapshot_{self.day}.sqlite"
        with closing(sqlite3.connect(path, timeout=5)) as conn:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=FULL")
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS snapshot_meta (
                    id INTEGER PRIMARY KEY CHECK(id=1), trading_day TEXT NOT NULL,
                    round_id INTEGER NOT NULL, quote_cutoff_time TEXT NOT NULL,
                    calc_finished_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS stock_snapshots (
                    htsc_code TEXT PRIMARY KEY, quote_at TEXT NOT NULL, factors_json TEXT NOT NULL,
                    factor_meta_json TEXT NOT NULL DEFAULT '{}'
                ) WITHOUT ROWID;
            """)
            with conn:
                # 按同股、同日、同因子增量更新，未参与本轮计算的末值及其时间继续保留。
                conn.execute("BEGIN IMMEDIATE")
                dump = lambda value: json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
                meta = conn.execute("SELECT trading_day,calc_finished_at FROM snapshot_meta WHERE id=1").fetchone()
                if meta is not None and meta[0] != self.day:
                    raise ValueError("因子快照元信息交易日不匹配")
                columns = {row[1] for row in conn.execute("PRAGMA table_info(stock_snapshots)")}
                if "factor_meta_json" not in columns:
                    conn.execute("ALTER TABLE stock_snapshots ADD COLUMN factor_meta_json TEXT NOT NULL DEFAULT '{}'")
                    # 旧版本整轮替换的库可用原始轮次时间补齐；迁移和本轮提交属于同一事务。
                    migrated = []
                    for old_code, old_quote, old_json in conn.execute("SELECT htsc_code,quote_at,factors_json FROM stock_snapshots"):
                        old_quote = datetime.fromisoformat(old_quote).isoformat(" ")
                        old_times = {name: {"quote_at": old_quote, "calculated_at": meta[1] if meta else None}
                                     for name in json.loads(old_json)}
                        migrated.append((dump(old_times), old_code))
                    conn.executemany("UPDATE stock_snapshots SET factor_meta_json=? WHERE htsc_code=?", migrated)
                previous = {}
                codes = [row[0] for row in rows]
                for start in range(0, len(codes), 500):
                    batch = codes[start:start + 500]
                    placeholders = ",".join("?" for _ in batch)
                    previous.update((row[0], row[1:]) for row in conn.execute(
                        f"SELECT htsc_code,quote_at,factors_json,factor_meta_json FROM stock_snapshots WHERE htsc_code IN ({placeholders})", batch))
                updates = []
                finished_at = finished.isoformat(" ")
                for code, quote_at, incoming in rows:
                    old = previous.get(code)
                    values = json.loads(old[1]) if old else {}
                    times = json.loads(old[2]) if old else {}
                    changed = False
                    for name, value in incoming.items():
                        prior = times.get(name, {})
                        prior_quote = prior.get("quote_at", old[0] if old and name in values else "")
                        prior_calculated = prior.get("calculated_at") or ""
                        if quote_at < prior_quote or (quote_at == prior_quote and finished_at < prior_calculated):
                            continue
                        # 当前缺失就是缺失；旧有效值只作为有明确时间的历史参考。
                        last_valid = prior.get("last_valid")
                        if values.get(name) is not None:
                            last_valid = {"value": values[name], "quote_at": prior_quote,
                                          "calculated_at": prior_calculated}
                        values[name] = value
                        times[name] = {"quote_at": quote_at, "calculated_at": finished_at,
                                       "status": "missing" if value is None else "evaluated",
                                       "formula_version": FACTOR_FORMULA_VERSION}
                        if value is None and last_valid is not None:
                            times[name]["last_valid"] = last_valid
                        changed = True
                    if changed:
                        updates.append((code, max(item["quote_at"] for item in times.values()), dump(values), dump(times)))
                conn.executemany(
                    "INSERT INTO stock_snapshots(htsc_code,quote_at,factors_json,factor_meta_json) VALUES(?,?,?,?) "
                    "ON CONFLICT(htsc_code) DO UPDATE SET quote_at=excluded.quote_at,"
                    "factors_json=excluded.factors_json,factor_meta_json=excluded.factor_meta_json", updates)
                conn.execute(
                    "INSERT INTO snapshot_meta VALUES(1,?,1,?,?) ON CONFLICT(id) DO UPDATE SET "
                    "round_id=snapshot_meta.round_id+1,quote_cutoff_time=MAX(snapshot_meta.quote_cutoff_time,excluded.quote_cutoff_time),"
                    "calc_finished_at=MAX(snapshot_meta.calc_finished_at,excluded.calc_finished_at)",
                    (self.day, max(row[1] for row in rows), finished_at),
                )

    def _sync_daily_signal_log(self) -> None:
        """由已提交的首次命中表生成每日唯一日志，重启/写失败后也不漏记或重复。"""
        rows = []
        if self.hits_db.exists():
            with closing(sqlite3.connect(self.hits_db.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)) as conn:
                conn.row_factory = sqlite3.Row
                rows = [dict(row) for row in conn.execute(
                    "SELECT * FROM first_hits WHERE trading_day=? ORDER BY signal_time, htsc_code, signal_name",
                    (self.day,),
                )]
        for row in rows:
            row["signal_label"] = SIGNALS.get(row["signal_name"], row["signal_name"])
            row["signal_value"] = 1.0
        payload = "".join(json.dumps(row, ensure_ascii=False, allow_nan=False) + "\n" for row in rows).encode("utf-8")
        self.signal_log_dir.mkdir(parents=True, exist_ok=True)
        target = self.signal_log_dir / f"每日信号_{self.day}.log"
        if target.exists() and target.read_bytes() == payload:
            return
        # 先写同目录临时文件再原子替换，失败不截断旧日志；SQLite 保留补写依据。
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(mode="wb", dir=self.signal_log_dir, suffix=".tmp", delete=False) as handle:
                temporary = Path(handle.name)
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, target)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)

    def _available_signal_days(self) -> list[str]:
        """返回确实有首条命中的交易日，供历史查看下拉框使用。"""
        if not self.hits_db.exists():
            return []
        with closing(sqlite3.connect(self.hits_db.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)) as conn:
            rows = conn.execute(
                "SELECT trading_day FROM first_hits GROUP BY trading_day "
                "HAVING COUNT(*) > 0 ORDER BY trading_day DESC"
            ).fetchall()
        return [str(row[0]) for row in rows]

    def _read_hits(self, day: str | None = None) -> list[dict]:
        day = day or self.day
        if not self.hits_db.exists():
            return []
        with closing(sqlite3.connect(self.hits_db.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)) as conn:
            conn.row_factory = sqlite3.Row
            # 旧库只存首次命中，升级后尚未再次命中的信号继续显示已知首次时间。
            has_latest = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='latest_hits'"
            ).fetchone() is not None
            latest_time = "MAX(f.signal_time, COALESCE(l.last_signal_time, f.signal_time))" if has_latest else "f.signal_time"
            latest_join = (" LEFT JOIN latest_hits l ON l.trading_day=f.trading_day "
                           "AND l.htsc_code=f.htsc_code AND l.signal_name=f.signal_name") if has_latest else ""
            # 一次返回JSON，避免数千行fetchall在计算线程繁忙时逐行争抢GIL，
            # 使状态请求超过主站10秒超时。排序和首次/最近命中语义不变。
            # SQLite十进制JSON/printf不能保证double精确往返；用二进制尾数和
            # 指数传输原价格；多留一位避免log2在2的幂边界向上舍入，
            # 尾数仍可被double精确表示，不进入逐行Python回调。
            raw = conn.execute(
                "WITH hit_rows AS ("
                f"SELECT f.rowid AS hit_order, f.*, {latest_time} AS last_signal_time FROM first_hits f"
                f"{latest_join} WHERE f.trading_day=? ORDER BY f.signal_time, f.htsc_code, f.signal_name),"
                "scaled AS (SELECT *, CASE WHEN last_price=0 THEN 0 ELSE "
                "MAX(-1074, CAST(floor(log2(abs(last_price))) AS INTEGER)-53) END AS price_exp FROM hit_rows) "
                "SELECT json_group_array(json_object("
                "'hit_order',hit_order,'htsc_code',htsc_code,'signal_time',signal_time,"
                "'last_signal_time',last_signal_time,'last_price',"
                "CAST(last_price / pow(2,price_exp) AS INTEGER),'price_exp',price_exp,"
                "'signal_name',signal_name)) FROM scaled",
                (day,),
            ).fetchone()[0]
            rows = json.loads(raw)
            for row in rows:
                if row["last_price"] is not None:
                    row["last_price"] = math.ldexp(row["last_price"], row["price_exp"])
        codes = {}
        names = self._read_stock_names() if rows else {}
        for row in rows:
            code = row["htsc_code"]
            item = codes.setdefault(code, dict(htsc_code=code, stock_name=names.get(code, ""), first_time=row["signal_time"],
                                              first_price=row["last_price"], last_signal_time=row["signal_time"], signals=[]))
            item["last_signal_time"] = max(item["last_signal_time"], row["last_signal_time"])
            item["_hit_order"] = max(item.get("_hit_order", 0), row["hit_order"])
            item["signals"].append(dict(key=row["signal_name"], name=SIGNALS.get(row["signal_name"], row["signal_name"]),
                                        first_time=row["signal_time"], last_time=row["last_signal_time"]))
        ordered = sorted(codes.values(), key=lambda item: (item["last_signal_time"], item["_hit_order"]), reverse=True)
        for item in ordered:
            item.pop("_hit_order")
        return ordered

    def _add_price_changes(self, hits: list[dict], day: str | None = None) -> None:
        # 展示读取独立于因子计算，只查询已命中的代码，不写行情或信号库。
        day = day or self.day
        for hit in hits:
            hit.update(change_pct=None, change_quote_at="")
        if day != self.day:
            # 历史日只展示已保存的信号，不能用今天的行情覆盖历史记录。
            return
        by_code = {hit["htsc_code"]: hit for hit in hits}
        if not hits:
            return
        path = self.data_root / "temp_today_data" / f"market_cache_{self.day}.sqlite"
        try:
            with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=.2)) as conn:
                codes = list(by_code)
                for offset in range(0, len(codes), 800):
                    batch = codes[offset:offset + 800]
                    placeholders = ",".join("?" for _ in batch)
                    raw = conn.execute(
                        "WITH quotes AS (SELECT htsc_code,ts,last_price,last_close,"
                        "CASE WHEN last_price=0 THEN 0 ELSE MAX(-1074,CAST(floor(log2(abs(last_price))) AS INTEGER)-53) END pe,"
                        "CASE WHEN last_close=0 THEN 0 ELSE MAX(-1074,CAST(floor(log2(abs(last_close))) AS INTEGER)-53) END ce "
                        f"FROM latest_quote WHERE htsc_code IN ({placeholders})) "
                        "SELECT json_group_array(json_array(htsc_code,ts,"
                        "CAST(last_price/pow(2,pe) AS INTEGER),pe,"
                        "CAST(last_close/pow(2,ce) AS INTEGER),ce)) FROM quotes", batch,
                    ).fetchone()[0]
                    for code, ts, price, pe, previous, ce in json.loads(raw):
                        try:
                            tick = datetime.fromisoformat(str(ts))
                            price, previous = math.ldexp(price, pe), math.ldexp(previous, ce)
                            if (tick.strftime("%Y-%m-%d") != self.day or price <= 0 or previous <= 0
                                    or not math.isfinite(price) or not math.isfinite(previous)):
                                continue
                            change = (price / previous - 1) * 100
                            if math.isfinite(change):
                                by_code[code].update(change_pct=change, change_quote_at=str(ts))
                        except (ValueError, TypeError, OverflowError):
                            continue
        except sqlite3.Error:
            # 缓存尚未创建或暂时不可读时显示空值，不影响控制开关和首次命中。
            pass

    def _record_completed_output(self, finished: datetime, calculation_seconds: float | None = None) -> None:
        # 仅由成功保存结果的分支调用；保留四个输出时刻，供任意浏览器读取三次间隔。
        stamp = finished.replace(microsecond=0)
        if self.recent_output_times and stamp < self.recent_output_times[-1]:
            self.recent_output_times = []  # 系统时间回拨时不能显示负间隔。
        self.recent_output_times = (self.recent_output_times + [stamp])[-4:]
        if calculation_seconds is not None:
            self.recent_calculation_seconds = (self.recent_calculation_seconds + [round(calculation_seconds, 1)])[-3:]
        self.round_count += 1
        self.last_calculated_at = stamp.strftime("%Y-%m-%d %H:%M:%S")

    def snapshot(self, view_day: str | None = None) -> dict:
        with self.lock:
            self._reset_day()
            current_day = self.day
            if view_day is None or view_day == current_day:
                selected_day = current_day
            else:
                if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(view_day)):
                    raise ValueError("日期格式无效，请使用 YYYY-MM-DD")
                if view_day not in self._available_signal_days():
                    raise ValueError("只能查看确实产生过信号的日期")
                selected_day = str(view_day)
            historical = selected_day != current_day
            hits = self._read_hits(selected_day)
            self._add_price_changes(hits, selected_day)
            active_pool = self.active_stock_pool if self.enabled else self.stock_pool
            active_codes = set(active_pool["codes"])
            for hit in hits:
                hit["in_stock_pool"] = active_pool["mode"] == "all" or hit["htsc_code"] in active_codes
            return dict(service="intraday-signal-board", trading_day=selected_day,
                        current_trading_day=current_day, historical_view=historical,
                        available_signal_days=self._available_signal_days(), enabled=self.enabled,
                        market_collection_managed=True,
                        market_running=self.market_process is not None and self.market_process.poll() is None,
                        market_enabled=self.market_enabled, market_ready=self._market_available(),
                        market_status=self.market_status, market_message=self.market_message,
                        running=bool(self.thread and self.thread.is_alive()), status=self.status,
                        message=self.message, round_count=self.round_count, last_calculated_at=self.last_calculated_at,
                        recent_output_intervals_seconds=[
                            int((end - start).total_seconds())
                            for start, end in zip(self.recent_output_times, self.recent_output_times[1:])
                        ],
                        recent_calculation_seconds=list(self.recent_calculation_seconds),
                        available_signals=[dict(key=key, name=name) for key, name in SIGNALS.items()],
                        selected_signals=list(self.selected_signals),
                        active_signals=list(self.active_signals if self.enabled else self.selected_signals),
                        selection_pending=bool(self.enabled and self.active_signals != self.selected_signals),
                        stock_pool_supported=True, stock_pool=self.stock_pool,
                        active_stock_pool=active_pool,
                        stock_pool_pending=bool(self.enabled and self.active_stock_pool != self.stock_pool),
                        pool_counts=self.pool_counts,
                        hong_ready_counts=self.hong_ready_counts, prepared_code_count=self.prepared_code_count,
                        last_quote_at=self.last_quote_at, quote_count=self.quote_count,
                        missing_state_count=self.missing_state_count, count=len(hits), stocks=hits)

    def _run(self) -> None:
        from web_signal_minute_history import MinuteHistory

        minute_history = None
        engine = None
        last_quotes = None
        last_selection = None
        last_pool = None
        last_reference_codes = None
        try:
            minute_history = MinuteHistory(self.hits_db.parent / "minute_history", self.day)
            while not self.stop_event.is_set():
                now = self.clock()
                if now.strftime("%Y-%m-%d") != self.day or session_state(now) == "closed":
                    self._set_status("closed", "当日计算已结束，保留已出现的股票")
                    break
                if not self._market_available():
                    raise RuntimeError("行情采集不可用，信号计算已停止")
                if session_state(now) != "open":
                    self._set_status("waiting_session", "已开启，等待开盘或午后交易时段")
                    self.stop_event.wait(self.interval)
                    continue
                with self.lock:
                    selected = self.selected_signals
                    self.active_signals = selected
                    pool = self.stock_pool
                    self.active_stock_pool = pool
                pool_key = (pool["mode"], tuple(pool["codes"]))
                pool_codes = set(pool["codes"]) if pool["mode"] == "custom" else None
                if not selected:
                    self._set_status("waiting_selection", "尚未选择检测信号，行情采集继续")
                    self.stop_event.wait(self.interval)
                    continue
                market_db = self.market_db
                if not market_db.exists():
                    self._set_status("waiting_market", "行情采集已启动，等待当天行情缓存")
                    self.stop_event.wait(self.interval)
                    continue
                quotes = fresh_quotes(self.quote_reader(market_db), now)
                if not quotes:
                    with self.lock:
                        self.pool_counts = dict(mode=pool["mode"], selected_count=len(pool_codes) if pool_codes is not None else 0,
                                                calculated_count=0, missing_state_count=None,
                                                missing_quote_count=len(pool_codes) if pool_codes is not None else None,
                                                checked_at=now.strftime("%Y-%m-%d %H:%M:%S"))
                    self._set_status("waiting_market", "尚无当日新鲜行情，等待行情更新")
                    self.stop_event.wait(self.interval)
                    continue
                if engine is None:
                    self._check_state(self.day)
                    self._set_status("loading", "正在加载盘前状态，首次开启稍需等待")
                    engine = self.engine_factory(self.state_db)
                    engine.capture_minute_details = True
                    with self.lock:
                        self.prepared_code_count = len(engine.code_order)
                        prepared = getattr(engine, "hong_preparation", None)
                        self.hong_ready_counts = prepared["ready_counts"] if prepared else {}
                    # 首次加载可能耗时，下一轮重新取时间/行情，不能计算加载前的旧快照。
                    continue
                if self.stop_event.is_set():
                    break
                known = set(engine.code_order)
                fresh_codes = {q["htsc_code"] for q in quotes}
                reference_codes = sorted(fresh_codes & known) if pool_codes is not None else None
                target_codes = (known | fresh_codes) if pool_codes is None else pool_codes
                missing = len(target_codes - known)
                missing_quote = len((target_codes & known) - fresh_codes)
                quotes = [q for q in quotes if q["htsc_code"] in known and q["htsc_code"] in target_codes]
                with self.lock:
                    self.missing_state_count = missing
                    self.pool_counts = dict(mode=pool["mode"], selected_count=len(target_codes),
                                            calculated_count=len(quotes), missing_state_count=missing,
                                            missing_quote_count=missing_quote, checked_at=now.strftime("%Y-%m-%d %H:%M:%S"))
                if not quotes:
                    if pool_codes is None:
                        raise ValueError("行情股票均缺少盘前状态，请先补充盘前数据")
                    self._set_status("waiting_market", "股票池暂无可计算行情；缺盘前状态的股票请准备后重新开启计算")
                    self.stop_event.wait(self.interval)
                    continue
                if (quotes == last_quotes and selected == last_selection and pool_key == last_pool
                        and reference_codes == last_reference_codes):
                    self._set_status("watching", "计算已开启，等待下一批新行情")
                    self.stop_event.wait(self.interval)
                    continue
                self._set_status("calculating", "正在计算实时信号")
                calculation_started = time_module.perf_counter()
                alignment = getattr(engine, "set_history_alignment", None)
                if callable(alignment):
                    alignment(reference_codes)
                events, _stats = engine.evaluate_round(quotes=quotes, now=now, selected_signals=selected)
                calculation_seconds = time_module.perf_counter() - calculation_started
                with self.lock:
                    # 关闭与保存共用锁：关闭返回后，未完成计算的结果不会再写入或展示。
                    if self.stop_event.is_set():
                        break
                    if not self._market_available():
                        raise RuntimeError("行情采集已退出，本轮信号不发布")
                    finished = self.clock()
                    if finished.strftime("%Y-%m-%d") != self.day or session_state(finished) == "closed":
                        self.status, self.message = "closed", "当日计算已结束，未发布跨日或收盘后的结果"
                        break
                    round_codes = {q["htsc_code"] for q in quotes}
                    try:
                        minute_history.save_round(
                            quotes=quotes, details=_stats.get("minute_details", []), selected=selected,
                            pool=pool, started=now, finished=finished)
                    except Exception as exc:
                        raise RuntimeError(f"分钟记录保存失败：{exc}") from exc
                    self._save_factor_snapshot(
                        quotes=quotes, details=_stats.get("minute_details", []),
                        selected=selected, finished=finished)
                    self._save_hits([event for event in events if event.get("signal_name") in selected
                                     and event.get("htsc_code") in round_codes])
                    self._record_completed_output(finished, calculation_seconds)
                    self.last_quote_at = max(str(q["ts"]) for q in quotes)
                    self.quote_count = len(quotes)
                    self.status, self.message = "watching", "计算已开启，等待下一批新行情"
                last_quotes = quotes
                last_selection = selected
                last_pool = pool_key
                last_reference_codes = reference_codes
                self.stop_event.wait(self.interval)
        except Exception as exc:
            self._set_status("error", f"计算已停止：{exc}")
        finally:
            if minute_history is not None:
                minute_history.close()
            with self.lock:
                self.enabled = False
                if self.stop_event.is_set():
                    self.status, self.message = "paused", "计算已关闭，保留今日已出现的股票"
            release_memory = getattr(engine, "release_memory", None) if engine is not None else None
            if callable(release_memory):
                release_memory()
            engine = None
            # 释放历史 DataFrame、NumPy 数组及因子临时结果；不影响行情采集线程。
            gc.collect()


class BoardServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, address, board: SignalBoard):
        self.board = board
        super().__init__(address, BoardHandler)


class BoardHandler(BaseHTTPRequestHandler):
    def _send(self, status: int, data: bytes, content_type: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        try:
            self.wfile.write(data)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            pass

    def _json(self, status: int, payload: dict) -> None:
        self._send(status, json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8"),
                   "application/json; charset=utf-8")

    def _local_request(self) -> bool:
        authority = f"127.0.0.1:{self.server.server_port}"
        host = self.headers.get("Host", "")
        allowed = {authority, f"localhost:{self.server.server_port}"}
        origin = self.headers.get("Origin")
        return host in allowed and (not origin or origin == f"http://{host}")

    def do_GET(self) -> None:  # noqa: N802
        if not self._local_request():
            self._json(403, {"error": "请从本机信号页面访问"})
            return
        path = urlparse(self.path).path
        if path in ("/", "/index.html"):
            self._send(200, PAGE.read_bytes(), "text/html; charset=utf-8")
        elif path == "/favicon.ico":
            self._send(204, b"", "image/x-icon")
        elif path == "/api/status":
            try:
                requested_day = parse_qs(urlparse(self.path).query).get("day", [None])[0]
                self._json(200, self.server.board.snapshot(requested_day))
            except ValueError as exc:
                self._json(400, {"error": str(exc)})
            except Exception as exc:
                self._json(500, {"error": f"读取信号失败：{exc}"})
        else:
            self._json(404, {"error": "页面或接口不存在"})

    def do_POST(self) -> None:  # noqa: N802
        if not self._local_request():
            self._json(403, {"error": "只允许本机同源页面控制计算"})
            return
        path = urlparse(self.path).path
        actions = {"/api/start": self.server.board.start, "/api/stop": self.server.board.stop,
                   "/api/market/start": self.server.board.start_market, "/api/market/stop": self.server.board.stop_market}
        pool_actions = {"/api/stocks/preview": self.server.board.preview_stock_pool,
                        "/api/stocks/selection": self.server.board.select_stock_pool}
        if path not in actions and path != "/api/signals/selection" and path not in pool_actions:
            self._json(404, {"error": "接口不存在"})
            return
        try:
            if path == "/api/signals/selection" or path in pool_actions:
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 < length <= (262144 if path in pool_actions else 4096) or self.headers.get("Transfer-Encoding"):
                    raise ValueError("选择请求长度无效")
                self.connection.settimeout(5)
                raw = self.rfile.read(length)
                if len(raw) != length:
                    raise ValueError("请求内容不完整")
                payload = json.loads(raw.decode("utf-8"))
                if path in pool_actions:
                    self._json(200, pool_actions[path](payload))
                    return
                if not isinstance(payload, dict) or set(payload) != {"signals"}:
                    raise ValueError("请提交 signals 列表")
                self._json(200, self.server.board.select_signals(payload["signals"]))
            else:
                self._json(200, actions[path]())
        except (ValueError, sqlite3.Error) as exc:
            self._json(409, {"error": str(exc)})
        except Exception as exc:
            self._json(500, {"error": f"操作失败：{exc}"})

    def log_message(self, format: str, *args) -> None:
        # 页面每两秒轮询，不为正常状态请求持续写日志。
        if len(args) > 1 and str(args[1]) != "200":
            super().log_message(format, *args)


def main() -> None:
    parser = argparse.ArgumentParser(description="盘中实时信号网页开关（默认关闭计算）")
    parser.add_argument("--port", type=int, default=8091)
    parser.add_argument("--data-root", type=Path, default=Path(r"D:\database"))
    parser.add_argument("--open-browser", action="store_true")
    args = parser.parse_args()
    board = SignalBoard(args.data_root)
    with BoardServer(("127.0.0.1", args.port), board) as server:
        url = f"http://127.0.0.1:{server.server_port}/"
        print(f"[READY] {url} 计算默认关闭，请在页面开启。", flush=True)
        if args.open_browser:
            webbrowser.open(url)
        try:
            server.serve_forever(poll_interval=0.5)
        except KeyboardInterrupt:
            pass
        finally:
            board.stop_market()
            if board.thread:
                board.thread.join(timeout=30)
            if board.market_thread:
                board.market_thread.join(timeout=50)


if __name__ == "__main__":
    main()
