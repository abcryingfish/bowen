# -*- coding: utf-8 -*-
"""网页专用分钟归档；不读取或写入旧实时入口的 snapshot/event 库。"""
from __future__ import annotations

import json
import hashlib
import math
import sqlite3
from datetime import datetime
from pathlib import Path


def _json(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


class MinuteHistory:
    def __init__(self, root: Path, day: str):
        datetime.strptime(day, "%Y-%m-%d")
        self.day = day
        self.path = Path(root) / f"signal_minutes_{day}.sqlite"
        self.connection = None
        self.engine_revision = hashlib.sha256(
            Path(__file__).with_name("realtime_factor_core.py").read_bytes()).hexdigest()

    def _connect(self):
        if self.connection is None:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(self.path, timeout=5)
            try:
                conn.execute("PRAGMA journal_mode=WAL")
                conn.execute("PRAGMA synchronous=FULL")
                conn.execute("PRAGMA foreign_keys=ON")
                conn.executescript("""
                    CREATE TABLE IF NOT EXISTS rounds (
                        id INTEGER PRIMARY KEY, started_at TEXT NOT NULL, finished_at TEXT NOT NULL,
                        selection_json TEXT NOT NULL, pool_json TEXT NOT NULL,
                        quote_count INTEGER NOT NULL, detail_count INTEGER NOT NULL,
                        engine_revision TEXT NOT NULL,
                        format_version INTEGER NOT NULL DEFAULT 1
                    );
                    CREATE TABLE IF NOT EXISTS signal_minutes (
                        source_minute TEXT NOT NULL, htsc_code TEXT NOT NULL, signal_name TEXT NOT NULL,
                        source_tick_ts TEXT NOT NULL, round_id INTEGER NOT NULL REFERENCES rounds(id),
                        signal_value INTEGER, engine_value INTEGER NOT NULL,
                        status TEXT NOT NULL, score REAL, components_json TEXT NOT NULL,
                        last_price REAL, ever_hit INTEGER NOT NULL, observation_count INTEGER NOT NULL,
                        PRIMARY KEY(source_minute, htsc_code, signal_name)
                    ) WITHOUT ROWID;
                    CREATE INDEX IF NOT EXISTS signal_minutes_stock ON signal_minutes(htsc_code, source_minute);
                    PRAGMA user_version=1;
                """)
            except Exception:
                conn.close()
                raise
            self.connection = conn
        return self.connection

    def save_round(self, *, quotes, details, selected, pool, started, finished):
        # 旧的测试/扩展引擎没有明细协议时，不根据正信号列表臆造负信号。
        if not details:
            return
        quote_map = {q["htsc_code"]: q for q in quotes}
        selected = set(selected)
        rows = []
        timestamps = {}
        for code, name, value, engine_value, status, score, components in details:
            if code not in quote_map or name not in selected:
                continue
            quote = quote_map[code]
            if code not in timestamps:
                tick = datetime.fromisoformat(str(quote["ts"]))
                if tick.tzinfo is not None or tick.strftime("%Y-%m-%d") != self.day:
                    raise ValueError("分钟归档只接受当日北京时间行情")
                timestamps[code] = (tick.strftime("%Y-%m-%d %H:%M"), tick.isoformat(" ", timespec="microseconds"))
            minute, tick_ts = timestamps[code]
            # JSON 不写 NaN/Infinity；原计算输出仍单独按 engine_value 保存。
            clean = {key: (None if isinstance(v, float) and not math.isfinite(v) else v)
                     for key, v in components.items()}
            rows.append((minute, code, name, tick_ts, value, engine_value, status,
                         score, _json(clean), quote.get("last_price"), engine_value))
        if not rows:
            return
        conn = self._connect()
        # 每轮原子提交；崩溃/写盘失败不会留下半轮。数据库编号跨重启连续分配。
        with conn:
            round_id = conn.execute(
                "INSERT INTO rounds(started_at,finished_at,selection_json,pool_json,quote_count,detail_count,engine_revision) "
                "VALUES(?,?,?,?,?,?,?)", (started.isoformat(" "), finished.isoformat(" "),
                                         _json(sorted(selected)), _json(pool), len(quotes), len(rows),
                                         self.engine_revision)).lastrowid
            fields = ("source_tick_ts", "round_id", "signal_value", "engine_value", "status",
                      "score", "components_json", "last_price")
            update = ",".join(f"{field}=CASE WHEN excluded.source_tick_ts >= signal_minutes.source_tick_ts "
                              f"THEN excluded.{field} ELSE signal_minutes.{field} END" for field in fields)
            conn.executemany(
                "INSERT INTO signal_minutes(source_minute,htsc_code,signal_name,source_tick_ts,"
                "signal_value,engine_value,status,score,components_json,last_price,ever_hit,round_id,observation_count) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,1) ON CONFLICT(source_minute,htsc_code,signal_name) DO UPDATE SET "
                + update + ",ever_hit=MAX(signal_minutes.ever_hit,excluded.ever_hit),"
                "observation_count=signal_minutes.observation_count+1",
                (row + (round_id,) for row in rows))

    def close(self):
        if self.connection is not None:
            self.connection.close()
            self.connection = None
