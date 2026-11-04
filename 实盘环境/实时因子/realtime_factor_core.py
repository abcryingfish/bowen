from __future__ import annotations

import json
import hashlib
import math
import os
import sqlite3
import sys
import tempfile
import time
import zlib
from dataclasses import dataclass, field
from datetime import datetime, time as dt_time
from pathlib import Path
from typing import Any, Callable, Iterable

import numpy as np
import pandas as pd


ROOT_DIR = Path(__file__).resolve().parents[2]
FACTOR_DIR = ROOT_DIR / "实盘环境" / "实盘因子"
if str(FACTOR_DIR) not in sys.path:
    sys.path.append(str(FACTOR_DIR))

from KDJ因子 import build_kdj_factor_bundle  # noqa: E402
from MACD因子 import build_d_class_factor_bundle  # noqa: E402
from 均线因子 import build_ma_class_zxw_bundle  # noqa: E402
from 抄底因子 import build_bottom_fishing_factor_bundle  # noqa: E402
from 筹码结构因子 import (  # noqa: E402
    CHOUMA_AC,
    CHOUMA_MIN_D,
    CHOUMA_USE_VOLUME,
    _COST_PERCENTILES,
    _fill_costs_from_chip_py,
    _safe_divide,
    _score_by_threshold,
    _tdx_relative_concentration,
    _update_chip_one_day_py,
)


SIGNAL_NAMES = (
    "tdx_five_day_level6_no_concentration",
    "total_buy_signal",
    "sell_factor_1_5_120",
)
HONG_BOTTOM_WINDOWS = {
    "hong_historical_bottom": 1000,
    "hong_near_historical_bottom": 400,
    "hong_major_bottom": 200,
    "hong_small_bottom": 20,
    "hong_mini_bottom": 7,
    "hong_ultra_mini_bottom": 3,
}
TRACKABLE_SIGNAL_NAMES = (*HONG_BOTTOM_WINDOWS, *SIGNAL_NAMES)
TURNOVER_METHOD_LINEAR = "linear_time_scaled"
# Version of the盘前复权输入 contract.  It is persisted with every state so
# an older cache cannot be accepted solely because its dates still match.
ADJUSTMENT_READER_VERSION = "batch_actual_history_v1"


def elapsed_trading_ratio(now: datetime) -> float:
    """A股 240 分钟交易日进度；午休不计入，开盘瞬间给 1/240 下限。"""
    current = now.time()
    sessions = (
        (dt_time(9, 30), dt_time(11, 30)),
        (dt_time(13, 0), dt_time(15, 0)),
    )
    elapsed_minutes = 0.0
    for start_t, end_t in sessions:
        start_dt = now.replace(hour=start_t.hour, minute=start_t.minute, second=0, microsecond=0)
        end_dt = now.replace(hour=end_t.hour, minute=end_t.minute, second=0, microsecond=0)
        if current <= start_t:
            break
        if current >= end_t:
            elapsed_minutes += (end_dt - start_dt).total_seconds() / 60.0
            continue
        elapsed_minutes += (now - start_dt).total_seconds() / 60.0
        break
    return min(1.0, max(1.0 / 240.0, elapsed_minutes / 240.0))


def estimate_full_day_turnover(
    current_volume: float | None,
    float_shares: float | None,
    now: datetime,
) -> float:
    if current_volume is None or float_shares is None or float_shares <= 0:
        return 0.0
    current_turnover = max(float(current_volume), 0.0) / float(float_shares)
    return min(1.0, current_turnover / elapsed_trading_ratio(now))


def signal_db_path(trading_day: str | None = None) -> Path:
    day = trading_day or datetime.now().strftime("%Y-%m-%d")
    return Path(r"D:\database\temp_today_data") / f"realtime_signal_{day}.sqlite"


def factor_state_db_path(trading_day: str | None = None) -> Path:
    return Path(r"D:\database\realtime_factor_state\factor_state.sqlite")


def _connect_sqlite(path: str | Path, *, read_only: bool = False) -> sqlite3.Connection:
    db_path = Path(path)
    if read_only:
        conn = sqlite3.connect(f"file:{db_path.as_posix()}?mode=ro", uri=True, timeout=30.0)
    else:
        db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(db_path, timeout=30.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout = 30000")
    if not read_only:
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA synchronous = NORMAL")
        conn.execute("PRAGMA temp_store = MEMORY")
    return conn


def ensure_signal_schema(db_path: str | Path) -> None:
    conn = _connect_sqlite(db_path)
    try:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS signal_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                trading_day TEXT NOT NULL,
                calc_round_id INTEGER NOT NULL,
                signal_time TEXT NOT NULL,
                source_tick_ts TEXT,
                htsc_code TEXT NOT NULL,
                signal_name TEXT NOT NULL,
                signal_value REAL NOT NULL,
                last_price REAL,
                volume REAL,
                turnover_estimate REAL,
                turnover_method TEXT,
                is_estimated INTEGER NOT NULL DEFAULT 1,
                calc_elapsed_ms REAL
            )
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_signal_events_day_code ON signal_events(trading_day, htsc_code)"
        )
        conn.commit()
    finally:
        conn.close()


def append_signal_events(db_path: str | Path, events: Iterable[dict[str, Any]]) -> int:
    rows = list(events)
    if not rows:
        return 0
    ensure_signal_schema(db_path)
    conn = _connect_sqlite(db_path)
    try:
        conn.executemany(
            """
            INSERT INTO signal_events (
                trading_day, calc_round_id, signal_time, source_tick_ts, htsc_code,
                signal_name, signal_value, last_price, volume, turnover_estimate,
                turnover_method, is_estimated, calc_elapsed_ms
            )
            VALUES (
                :trading_day, :calc_round_id, :signal_time, :source_tick_ts, :htsc_code,
                :signal_name, :signal_value, :last_price, :volume, :turnover_estimate,
                :turnover_method, :is_estimated, :calc_elapsed_ms
            )
            """,
            rows,
        )
        conn.commit()
        return len(rows)
    finally:
        conn.close()


def _array_to_blob(values: np.ndarray) -> bytes:
    arr = np.ascontiguousarray(values, dtype=np.float64)
    return zlib.compress(arr.tobytes())


def _blob_to_array(blob: bytes | None) -> np.ndarray:
    if not blob:
        return np.array([], dtype=np.float64)
    raw = zlib.decompress(blob)
    return np.frombuffer(raw, dtype=np.float64).copy()


def _json_dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


@dataclass
class CodeRuntimeState:
    htsc_code: str
    state_date: str
    history_dates: list[str]
    open_history: np.ndarray
    high_history: np.ndarray
    low_history: np.ndarray
    close_history: np.ndarray
    volume_history: np.ndarray
    float_shares: float
    chip: np.ndarray = field(default_factory=lambda: np.array([], dtype=np.float64))
    chip_base_low: float = 0.0
    chip_n_bins: int = 0
    recent_abs_concentration: np.ndarray = field(default_factory=lambda: np.array([], dtype=np.float64))
    cum_high: float = math.nan
    cum_low: float = math.nan
    prior_super_strong_no_concentration: np.ndarray = field(
        default_factory=lambda: np.zeros(4, dtype=np.float64)
    )
    last_adj_factor: float = 1.0
    last_adj_factor_date: str = ""


class _HistoricalFrameCache:
    """Keep the per-round historical input frames in memory.

    The factor formulas still receive the same DataFrames as before.  During a
    running session only the synthetic ``TODAY`` row is replaced; historical
    rows are rebuilt when the quote code set changes.  This is deliberately a
    narrow first cache layer so it cannot change factor semantics.
    """

    _FIELDS = ("open", "high", "low", "close")

    def __init__(self) -> None:
        self._codes: tuple[str, ...] | None = None
        self._frames: dict[str, pd.DataFrame] = {}
        self.generation = 0
        self._history_signature: tuple[Any, ...] | None = None
        self._reference_key = None
        self._reference_index: pd.Index | None = None

    def set_reference_codes(self, states, codes) -> None:
        """Only narrow columns for a custom pool; retain the market date axis."""
        key = None if codes is None else tuple(
            (code, states[code].state_date, len(states[code].history_dates),
             states[code].history_dates[-1] if states[code].history_dates else "")
            for code in sorted(set(codes)) if code in states)
        if key == self._reference_key:
            return
        self._reference_index = None if key is None else pd.Index([
            *sorted({date for code, *_ in key for date in states[code].history_dates}), "TODAY"])
        self._reference_key = key
        self._codes = None
        self._history_signature = None
        self._frames.clear()

    @staticmethod
    def _today_value(field: str, quote: dict[str, Any], state: CodeRuntimeState) -> float:
        if field == "close":
            value = quote.get("last_price")
        else:
            value = quote.get(field)
        if value is None:
            return math.nan
        value = float(value)
        if field in {"open", "high", "low", "close"}:
            value *= float(state.last_adj_factor or 1.0)
        return value

    def get_frames(
        self,
        states: dict[str, CodeRuntimeState],
        quotes_by_code: dict[str, dict[str, Any]],
        codes: list[str],
    ) -> dict[str, pd.DataFrame]:
        code_key = tuple(sorted(codes))
        history_signature = tuple(
            (code, states[code].state_date, len(states[code].history_dates),
             states[code].history_dates[-1] if states[code].history_dates else "",
             float(states[code].last_adj_factor or 1.0),
             len(states[code].open_history), len(states[code].high_history),
             len(states[code].low_history), len(states[code].close_history))
            for code in code_key
        )
        if code_key != self._codes or history_signature != self._history_signature:
            self._frames = {
                field: _frame_for_codes(states, quotes_by_code, list(code_key), field)
                for field in self._FIELDS
            }
            if self._reference_index is not None:
                self._frames = {field: frame.reindex(self._reference_index)
                                for field, frame in self._frames.items()}
            self._codes = code_key
            self._history_signature = history_signature
            self.generation += 1
            return self._frames

        # The historical rows remain untouched.  Assignment is limited to the
        # existing final row and therefore cannot accumulate previous ticks.
        columns = list(code_key)
        for field, frame in self._frames.items():
            frame.loc["TODAY", columns] = [
                self._today_value(field, quotes_by_code[code], states[code])
                for code in columns
            ]
        return self._frames

    def clear(self) -> None:
        self._codes = None
        self._history_signature = None
        self._reference_key = None
        self._reference_index = None
        self._frames.clear()
        self.generation += 1


class _FastSignalComponentCache:
    """Cache current factor values per stock between realtime rounds.

    The factor implementations are column-independent, but they return large
    DataFrames.  Keeping only the final values needed by the three fast signals
    avoids retaining those temporary matrices.  A stock is recomputed when its
    adjusted OHLC quote changes; a frame-generation change invalidates all
    entries because alignment can add or remove leading dates.
    """

    _COMPONENTS = (
        "mac_total", "r_condition", "j_overbought_factor",
        "bottom_fishing_score", "kline_bottom", "top_escape_score", "ma_class",
    )

    def __init__(self) -> None:
        self._entries: dict[str, dict[str, Any]] = {}
        self._generation: int | None = None
        self._bar_counts: dict[str, tuple[tuple[str, int], int]] = {}

    def bar_count(self, code: str, state: CodeRuntimeState) -> int:
        key = (state.state_date, len(state.close_history))
        cached = self._bar_counts.get(code)
        if cached is None or cached[0] != key:
            cached = (key, int(np.isfinite(state.close_history).sum()) + 1)
            self._bar_counts[code] = cached
        return cached[1]

    @staticmethod
    def _quote_key(frames: dict[str, pd.DataFrame], code: str) -> tuple[float | None, ...]:
        last = frames["close"].index[-1]
        values = []
        for field in ("open", "high", "low", "close"):
            value = frames[field].loc[last, code]
            values.append(float(value) if pd.notna(value) else None)
        return tuple(values)

    @staticmethod
    def _last_value(frame: pd.DataFrame, code: str, last: Any) -> float:
        value = frame.loc[last, code]
        return float(value or 0.0)

    def _compute_missing(
        self,
        frames: dict[str, pd.DataFrame],
        fast_missing: set[str],
        ma_missing: set[str],
        wanted: set[str],
    ) -> None:
        if fast_missing:
            codes = sorted(fast_missing)
            sub = {field: frame.loc[:, codes] for field, frame in frames.items()}
            O, H, L, C = (sub[field] for field in ("open", "high", "low", "close"))
            last = C.index[-1]
            mac = build_d_class_factor_bundle(O=O, H=H, L=L, C=C)["factor_dfs"]
            kdj = build_kdj_factor_bundle(O=O, H=H, L=L, C=C)["factor_dfs"]
            bottom = build_bottom_fishing_factor_bundle(O=O, H=H, L=L, C=C)["factor_dfs"]
            for code in codes:
                entry = self._entries.setdefault(code, {})
                entry["mac_total"] = self._last_value(mac["mac_total"], code, last)
                entry["r_condition"] = bool(kdj["r_condition"].loc[last, code])
                entry["j_overbought_factor"] = bool(kdj["j_overbought_factor"].loc[last, code])
                entry["bottom_fishing_score"] = self._last_value(bottom["bottom_fishing_score"], code, last)
                entry["kline_bottom"] = self._last_value(bottom["kline_bottom"], code, last)
                entry["top_escape_score"] = self._last_value(bottom["top_escape_score"], code, last)
            del mac, kdj, bottom, sub, O, H, L, C

        if "tdx_five_day_level6_no_concentration" in wanted and ma_missing:
            codes = sorted(ma_missing)
            sub_close = frames["close"].loc[:, codes]
            last = sub_close.index[-1]
            ma = build_ma_class_zxw_bundle(C=sub_close)["factor_dfs"]
            for code in codes:
                self._entries.setdefault(code, {})["ma_class"] = self._last_value(ma["ma_class_zxw"], code, last)
            del ma, sub_close

    def get_components(
        self,
        frames: dict[str, pd.DataFrame],
        states: dict[str, CodeRuntimeState],
        codes: list[str],
        wanted: set[str],
        generation: int,
    ) -> dict[str, dict[str, Any]]:
        if self._generation != generation:
            self._entries.clear()
            self._generation = generation
        fast_fields = {"mac_total", "r_condition", "j_overbought_factor",
                       "bottom_fishing_score", "kline_bottom", "top_escape_score"}
        fast_missing: set[str] = set()
        ma_missing: set[str] = set()
        for code in codes:
            entry = self._entries.setdefault(code, {})
            key = (self._quote_key(frames, code), states[code].state_date,
                   len(states[code].history_dates), float(states[code].last_adj_factor or 1.0))
            if entry.get("_key") != key:
                entry.clear()
                entry["_key"] = key
            if not fast_fields.issubset(entry):
                fast_missing.add(code)
            if "tdx_five_day_level6_no_concentration" in wanted and "ma_class" not in entry:
                ma_missing.add(code)
        self._compute_missing(frames, fast_missing, ma_missing, wanted)
        return {code: self._entries[code] for code in codes}

    def clear(self) -> None:
        self._entries.clear()
        self._generation = None
        self._bar_counts.clear()


def _hong_state_signature(states: dict[str, CodeRuntimeState]) -> str:
    digest = hashlib.sha256()
    for code, state in sorted(states.items()):
        digest.update(_json_dumps([code, state.state_date, state.last_adj_factor,
                                  state.history_dates[-1000:]]).encode("utf-8"))
        digest.update(np.asarray(state.low_history[-1000:], dtype="<f8").tobytes())
    return digest.hexdigest()


def build_hong_preparation(states: dict[str, CodeRuntimeState]) -> dict:
    """复制洪抄底六类新低的窗口口径；每股单独准备，不使用矩阵补齐行计数。"""
    minima = {}
    counts = {name: 0 for name in HONG_BOTTOM_WINDOWS}
    for code, state in states.items():
        lows = np.asarray(state.low_history, dtype=float)
        # 保留源数据中的有限零价，与原公式 LLV 一致；不补零或合成历史。
        lows = lows[np.isfinite(lows)]
        values = {}
        for name, window in HONG_BOTTOM_WINDOWS.items():
            value = float(np.min(lows[-window:])) if len(lows) >= window else None
            values[name] = value
            counts[name] += value is not None
        minima[code] = values
    return {"version": 1, "state_signature": _hong_state_signature(states),
            "minima_signature": hashlib.sha256(_json_dumps(minima).encode("utf-8")).hexdigest(),
            "code_count": len(states), "ready_counts": counts, "minima": minima}


def hong_preparation_path(state_db: str | Path) -> Path:
    path = Path(state_db)
    return path.with_name(path.stem + "_hong_windows.json")


def save_hong_preparation(state_db: str | Path, states: dict[str, CodeRuntimeState], *, trading_day: str) -> dict:
    payload = {**build_hong_preparation(states), "trading_day": trading_day}
    target = hong_preparation_path(state_db)
    raw = _json_dumps(payload).encode("utf-8")
    if target.exists() and target.read_bytes() == raw:
        print(f"[HONG_UNCHANGED] codes={len(states)} path={target}", flush=True)
        return payload
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=target.parent, suffix=".tmp", delete=False) as handle:
            temporary = Path(handle.name)
            handle.write(raw)
            handle.flush()
            os.fsync(handle.fileno())
        if json.loads(temporary.read_text(encoding="utf-8")) != payload:
            raise ValueError("洪底盘前窗口缓存验收失败")
        os.replace(temporary, target)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
    print(f"[HONG_PREPARED] codes={len(states)} bytes={len(raw)} ready={payload['ready_counts']}", flush=True)
    return payload


def load_hong_preparation(state_db: str | Path, states: dict[str, CodeRuntimeState]) -> dict:
    try:
        payload = json.loads(hong_preparation_path(state_db).read_text(encoding="utf-8"))
        if (payload.get("version") == 1 and payload.get("state_signature") == _hong_state_signature(states)
                and payload.get("minima_signature") == hashlib.sha256(_json_dumps(payload["minima"]).encode("utf-8")).hexdigest()
                and set(payload["minima"]) == set(states)
                and all(set(values) == set(HONG_BOTTOM_WINDOWS)
                        and all(v is None or (isinstance(v, (float, int)) and math.isfinite(v) and v >= 0)
                                for v in values.values()) for values in payload["minima"].values())):
            # 覆盖数重新从窗口结果统计，不信任独立计数字段。
            payload["ready_counts"] = {name: sum(v[name] is not None for v in payload["minima"].values())
                                       for name in HONG_BOTTOM_WINDOWS}
            return payload
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        pass
    # 兼容旧状态库；仅在加载时从已验收历史构建内存窗口，不在盘中改写主状态库。
    return build_hong_preparation(states)


def ensure_state_schema(db_path: str | Path) -> None:
    conn = _connect_sqlite(db_path)
    try:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS state_meta (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS code_state (
                htsc_code TEXT PRIMARY KEY,
                state_date TEXT NOT NULL,
                history_dates_json TEXT NOT NULL,
                open_blob BLOB NOT NULL,
                high_blob BLOB NOT NULL,
                low_blob BLOB NOT NULL,
                close_blob BLOB NOT NULL,
                volume_blob BLOB NOT NULL,
                float_shares REAL NOT NULL,
                chip_blob BLOB,
                chip_base_low REAL,
                chip_n_bins INTEGER,
                recent_abs_concentration_blob BLOB,
                cum_high REAL,
                cum_low REAL,
                prior_super_strong_no_concentration_blob BLOB
                ,last_adj_factor REAL NOT NULL DEFAULT 1.0
                ,last_adj_factor_date TEXT NOT NULL DEFAULT ''
            );
            """
        )
        conn.commit()
    finally:
        conn.close()


def save_runtime_states(
    db_path: str | Path,
    states: Iterable[CodeRuntimeState],
    *,
    trading_day: str,
    algorithm_version: str = "realtime_factor_v1",
) -> int:
    ensure_state_schema(db_path)
    rows = []
    for state in states:
        rows.append(
            {
                "htsc_code": state.htsc_code,
                "state_date": state.state_date,
                "history_dates_json": _json_dumps(state.history_dates),
                "open_blob": _array_to_blob(state.open_history),
                "high_blob": _array_to_blob(state.high_history),
                "low_blob": _array_to_blob(state.low_history),
                "close_blob": _array_to_blob(state.close_history),
                "volume_blob": _array_to_blob(state.volume_history),
                "float_shares": float(state.float_shares),
                "chip_blob": _array_to_blob(state.chip),
                "chip_base_low": float(state.chip_base_low),
                "chip_n_bins": int(state.chip_n_bins),
                "recent_abs_concentration_blob": _array_to_blob(state.recent_abs_concentration),
                "cum_high": float(state.cum_high) if np.isfinite(state.cum_high) else None,
                "cum_low": float(state.cum_low) if np.isfinite(state.cum_low) else None,
                "prior_super_strong_no_concentration_blob": _array_to_blob(
                    state.prior_super_strong_no_concentration
                ),
                "last_adj_factor": float(state.last_adj_factor),
                "last_adj_factor_date": str(state.last_adj_factor_date or ""),
            }
        )
    conn = _connect_sqlite(db_path)
    try:
        state_dates = [str(row["state_date"]) for row in rows if str(row["state_date"]).strip()]
        meta_values = {
            "schema_version": "2",
            "algorithm_version": algorithm_version,
            "trading_day": trading_day,
            "state_date": max(state_dates) if state_dates else "",
            "adjust_mode": "backward",
            "adjustment_reader_version": ADJUSTMENT_READER_VERSION,
            "code_count": str(len(rows)),
            "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        }
        conn.executemany(
            "INSERT OR REPLACE INTO state_meta(key, value) VALUES(?, ?)",
            list(meta_values.items()),
        )
        conn.executemany(
            """
            INSERT OR REPLACE INTO code_state (
                htsc_code, state_date, history_dates_json, open_blob, high_blob,
                low_blob, close_blob, volume_blob, float_shares, chip_blob,
                chip_base_low, chip_n_bins, recent_abs_concentration_blob,
                cum_high, cum_low, prior_super_strong_no_concentration_blob
                ,last_adj_factor, last_adj_factor_date
            )
            VALUES (
                :htsc_code, :state_date, :history_dates_json, :open_blob, :high_blob,
                :low_blob, :close_blob, :volume_blob, :float_shares, :chip_blob,
                :chip_base_low, :chip_n_bins, :recent_abs_concentration_blob,
                :cum_high, :cum_low, :prior_super_strong_no_concentration_blob
                ,:last_adj_factor, :last_adj_factor_date
            )
            """,
            rows,
        )
        conn.commit()
        return len(rows)
    finally:
        conn.close()


def load_runtime_states(db_path: str | Path) -> dict[str, CodeRuntimeState]:
    conn = _connect_sqlite(db_path, read_only=True)
    try:
        rows = conn.execute("SELECT * FROM code_state").fetchall()
    finally:
        conn.close()
    states: dict[str, CodeRuntimeState] = {}
    for row in rows:
        code = str(row["htsc_code"])
        states[code] = CodeRuntimeState(
            htsc_code=code,
            state_date=str(row["state_date"]),
            history_dates=list(json.loads(row["history_dates_json"])),
            open_history=_blob_to_array(row["open_blob"]),
            high_history=_blob_to_array(row["high_blob"]),
            low_history=_blob_to_array(row["low_blob"]),
            close_history=_blob_to_array(row["close_blob"]),
            volume_history=_blob_to_array(row["volume_blob"]),
            float_shares=float(row["float_shares"] or 0.0),
            chip=_blob_to_array(row["chip_blob"]),
            chip_base_low=float(row["chip_base_low"] or 0.0),
            chip_n_bins=int(row["chip_n_bins"] or 0),
            recent_abs_concentration=_blob_to_array(row["recent_abs_concentration_blob"]),
            cum_high=float(row["cum_high"]) if row["cum_high"] is not None else math.nan,
            cum_low=float(row["cum_low"]) if row["cum_low"] is not None else math.nan,
            prior_super_strong_no_concentration=_blob_to_array(
                row["prior_super_strong_no_concentration_blob"]
            ),
            last_adj_factor=float(row["last_adj_factor"] or 1.0),
            last_adj_factor_date=str(row["last_adj_factor_date"] or ""),
        )
    return states


def quote_rows_from_market_db(db_path: str | Path) -> list[dict[str, Any]]:
    conn = _connect_sqlite(db_path, read_only=True)
    try:
        rows = conn.execute(
            """
            SELECT htsc_code, ts, last_price, open, high, low, last_close,
                   amount, volume, pvolume
            FROM latest_quote
            WHERE last_price IS NOT NULL AND last_price > 0
            """
        ).fetchall()
        return [dict(row) for row in rows]
    finally:
        conn.close()


def _frame_for_codes(
    states: dict[str, CodeRuntimeState],
    quotes_by_code: dict[str, dict[str, Any]],
    codes: list[str],
    field: str,
) -> pd.DataFrame:
    series_by_code: dict[str, pd.Series] = {}
    all_dates: set[str] = set()
    for code in codes:
        state = states[code]
        history = np.asarray(getattr(state, f"{field}_history"), dtype=float)
        history_length = min(len(history), len(state.history_dates))
        dates = list(state.history_dates[-history_length:]) if history_length else []
        values = list(history[-history_length:]) if history_length else []
        quote = quotes_by_code.get(code, {})
        if field == "close":
            current = quote.get("last_price")
        elif field == "volume":
            current = quote.get("pvolume", quote.get("volume"))
        else:
            current = quote.get(field)
        if field in {"open", "high", "low", "close"} and current is not None:
            current = float(current) * float(state.last_adj_factor or 1.0)
        values.append(float(current) if current is not None else math.nan)
        dates.append("TODAY")
        all_dates.update(dates[:-1])
        series_by_code[code] = pd.Series(values, index=dates, dtype=float)
    index = pd.Index([*sorted(all_dates), "TODAY"])
    return pd.DataFrame(series_by_code).reindex(index)


def _positive(frame: pd.DataFrame) -> pd.DataFrame:
    return frame.fillna(0.0).astype(float) > 0.0


def default_fast_signal_provider_factory(
    states: dict[str, CodeRuntimeState],
    selected_signals=None,
    *,
    frame_cache: _HistoricalFrameCache | None = None,
    component_cache: _FastSignalComponentCache | None = None,
) -> Callable[[list[dict[str, Any]]], dict[str, dict[str, bool]]]:
    wanted = set(SIGNAL_NAMES if selected_signals is None else selected_signals)
    cache = frame_cache or _HistoricalFrameCache()
    _fast_components = component_cache or _FastSignalComponentCache()
    def provider(quotes: list[dict[str, Any]]) -> dict[str, dict[str, bool]]:
        quotes_by_code = {str(q.get("htsc_code", "")).upper(): q for q in quotes}
        codes = [code for code in quotes_by_code if code in states]
        if not codes:
            return {}
        frames = cache.get_frames(states, quotes_by_code, codes)
        O, H, L, C = (frames[field] for field in ("open", "high", "low", "close"))
        components = _fast_components.get_components(
            frames, states, codes, wanted, cache.generation
        )
        out: dict[str, dict[str, bool]] = {}
        for code in codes:
            values = components[code]
            mac_total = float(values.get("mac_total", 0.0))
            r_condition = bool(values.get("r_condition", False))
            j_overbought = bool(values.get("j_overbought_factor", False))
            bottom_score = float(values.get("bottom_fishing_score", 0.0))
            kline_bottom = float(values.get("kline_bottom", 0.0))
            top_escape = float(values.get("top_escape_score", 0.0))
            ma_class = float(values.get("ma_class", 0.0))
            bar_count = _fast_components.bar_count(code, states[code])
            out[code] = {
                "total_buy_base": "total_buy_signal" in wanted and mac_total > 0.0 and r_condition and bottom_score > 0.0,
                "tdx_base": (
                    "tdx_five_day_level6_no_concentration" in wanted and mac_total > 0.0
                    and kline_bottom > 0.0
                    and ma_class > 0.0
                    and r_condition
                    and bar_count >= 250
                ),
                "sell_base": "sell_factor_1_5_120" in wanted and mac_total > 0.0 and top_escape > 0.0 and j_overbought,
            }
        return out

    def clear_cache() -> None:
        cache.clear()
        _fast_components.clear()

    provider.clear_cache = clear_cache  # type: ignore[attr-defined]
    return provider


def _compute_selected_chip_outputs(
    state: CodeRuntimeState,
    quote: dict[str, Any],
    now: datetime,
) -> dict[str, float]:
    # 新股行情可先入状态；股本/筹码尚未就绪时不伪造筹码确认信号。
    if not state.chip.size or state.chip_n_bins <= 0 or not np.isfinite(state.float_shares) or state.float_shares <= 0:
        return {"concentration_total_score": 0.0, "chip_peak_score": 0.0, "turnover_estimate": 0.0}
    adj_factor = float(state.last_adj_factor or 1.0)
    high = float(quote.get("high") or quote.get("last_price") or math.nan) * adj_factor
    low = float(quote.get("low") or quote.get("last_price") or math.nan) * adj_factor
    close = float(quote.get("last_price") or math.nan) * adj_factor
    if not all(np.isfinite(value) and value > 0 for value in (high, low, close)):
        return {"concentration_total_score": 0.0, "chip_peak_score": 0.0, "turnover_estimate": 0.0}
    volume = float(quote.get("pvolume", quote.get("volume")) or 0.0)
    turnover = estimate_full_day_turnover(volume, state.float_shares, now)
    chip, base_low, n_bins = _update_chip_one_day_py(
        state.chip.copy(),
        float(state.chip_base_low),
        int(state.chip_n_bins),
        high,
        low,
        volume,
        turnover,
        CHOUMA_MIN_D,
        CHOUMA_AC,
        CHOUMA_USE_VOLUME,
    )
    cost_out = np.zeros((len(_COST_PERCENTILES), 1), dtype=np.float64)
    _fill_costs_from_chip_py(
        chip,
        base_low,
        CHOUMA_MIN_D,
        n_bins,
        _COST_PERCENTILES / 100.0,
        cost_out,
        0,
    )
    cost = {int(p): float(cost_out[i, 0]) for i, p in enumerate(_COST_PERCENTILES)}
    cum_high = np.nanmax([state.cum_high, high])
    cum_low = np.nanmin([state.cum_low, low])
    abs_conc = float(_safe_divide(
        np.array([(cost[95] - cost[5]) * 100.0]),
        np.array([cum_high - cum_low]),
    )[0])
    recent = np.append(state.recent_abs_concentration, abs_conc)[-1200:]
    rel_conc = float(_tdx_relative_concentration(recent.reshape(-1, 1))[-1, 0])
    rel_score = float(_score_by_threshold(np.array([rel_conc]))[0])
    abs_score = float(_score_by_threshold(np.array([abs_conc]))[0])
    if rel_score > 0 and abs_score > 0:
        concentration_total = min(rel_score, abs_score)
    else:
        concentration_total = max(rel_score, abs_score)

    single_peak_density = _safe_divide(
        np.array([(cost[85] - cost[15]) * 200.0]),
        np.array([cost[85] + cost[15]]),
    )[0]
    core_ratio = _safe_divide(
        np.array([(cost[85] - cost[15]) * 100.0]),
        np.array([cost[99] - cost[1]]),
    )[0]
    single_peak_state = single_peak_density < 20.0 and core_ratio < 50.0
    above_c33 = close >= cost[33] * 0.98
    center = (cost[85] + cost[15]) / 2.0
    single_peak_best = bool(single_peak_state and above_c33)
    bounds = [
        (1, 10), (10, 20), (20, 30), (30, 40), (40, 50),
        (50, 60), (60, 70), (70, 80), (80, 90), (90, 99),
    ]
    k_list = [
        float(_safe_divide(np.array([10.0]), np.array([cost[hi_p] - cost[lo_p]]))[0])
        for lo_p, hi_p in bounds
    ]
    k_avg = float(_safe_divide(np.array([100.0]), np.array([cost[99] - cost[1]]))[0])
    peaks = []
    if k_avg > 0:
        for i in range(9):
            peaks.append((k_list[i] / k_avg > 1.5) and (k_list[i + 1] / k_avg < 0.67))
        peaks.append((k_list[9] / k_avg > 1.5) and (k_list[8] / k_avg < 0.67))
    peak_count = sum(1 for p in peaks if p)
    double_peak = (not single_peak_state) and peak_count == 2
    multi_peak = (not single_peak_state) and (not double_peak)
    chip_peak_score = 0.0
    if single_peak_best:
        chip_peak_score = 1.0
    elif double_peak and above_c33:
        chip_peak_score = 2.0
    elif multi_peak and above_c33:
        chip_peak_score = 3.0
    return {
        "concentration_total_score": float(concentration_total),
        "chip_peak_score": float(chip_peak_score),
        "turnover_estimate": float(turnover),
    }


def default_chip_provider_factory(states: dict[str, CodeRuntimeState]) -> Callable[[list[str], list[dict[str, Any]], datetime], dict[str, dict[str, float]]]:
    def provider(codes: list[str], quotes: list[dict[str, Any]], now: datetime) -> dict[str, dict[str, float]]:
        quotes_by_code = {str(q.get("htsc_code", "")).upper(): q for q in quotes}
        out: dict[str, dict[str, float]] = {}
        for code in codes:
            state = states.get(code)
            quote = quotes_by_code.get(code)
            if state is None or quote is None:
                continue
            out[code] = _compute_selected_chip_outputs(state, quote, now)
        return out

    return provider


def default_sell_volume_provider_factory(states: dict[str, CodeRuntimeState]) -> Callable[[list[str], list[dict[str, Any]]], dict[str, bool]]:
    # The prior-volume average is historical-only.  Keep it per stock; only the
    # current five-bar window changes with each quote.
    history_cache: dict[str, tuple[tuple[str, int], float, np.ndarray]] = {}

    def provider(codes: list[str], quotes: list[dict[str, Any]]) -> dict[str, bool]:
        quotes_by_code = {str(q.get("htsc_code", "")).upper(): q for q in quotes}
        out: dict[str, bool] = {}
        for code in codes:
            state = states.get(code)
            quote = quotes_by_code.get(code, {})
            if state is None or len(state.volume_history) < 124:
                out[code] = False
                continue
            current_volume = float(quote.get("pvolume", quote.get("volume")) or 0.0)
            cache_key = (state.state_date, len(state.volume_history))
            cached = history_cache.get(code)
            if cached is None or cached[0] != cache_key:
                history = np.asarray(state.volume_history[-124:], dtype=float)
                cached = (cache_key, float(np.nanmean(history[:-4])), history[-4:].copy())
                history_cache[code] = cached
            _, prior_avg, recent_tail = cached
            recent_avg = float(np.nanmean(np.append(recent_tail, current_volume)))
            out[code] = bool(np.isfinite(prior_avg) and prior_avg > 0 and recent_avg > prior_avg * 1.5)
        return out

    provider.clear_cache = history_cache.clear  # type: ignore[attr-defined]
    return provider


class RealtimeFactorEngine:
    def __init__(
        self,
        *,
        code_order: list[str],
        fast_signal_provider: Callable[[list[dict[str, Any]]], dict[str, dict[str, bool]]],
        chip_provider: Callable[[list[str], list[dict[str, Any]], datetime], dict[str, dict[str, float]]],
        sell_volume_provider: Callable[[list[str], list[dict[str, Any]]], dict[str, bool]],
        states: dict[str, CodeRuntimeState] | None = None,
    ) -> None:
        self.code_order = code_order
        self.fast_signal_provider = fast_signal_provider
        self.chip_provider = chip_provider
        self.sell_volume_provider = sell_volume_provider
        self.states = states or {}
        self.hong_preparation = None
        self.selectable_fast_provider = False
        # 仅网页分钟归档启用；旧入口不构造额外明细。
        self.capture_minute_details = False
        self._frame_cache = _HistoricalFrameCache()
        self._fast_provider_cache: dict[tuple[str, ...], Callable] = {}
        self._fast_components = _FastSignalComponentCache()

    def _minute_details(self, code, selected, quote, flags, chip, sell_volume, values, prior_hit):
        """记录已有计算值；不为归档额外计算因子或改变发布判断。"""
        state = self.states.get(code)
        cached = self._fast_components._entries.get(code, {})
        common = {key: cached[key] for key in (
            "mac_total", "r_condition", "j_overbought_factor", "bottom_fishing_score",
            "kline_bottom", "top_escape_score") if key in cached}
        chip_ready = bool(state is not None and state.chip.size and state.chip_n_bins > 0
                          and math.isfinite(state.float_shares) and state.float_shares > 0)
        records = []
        for name in selected:
            status, score, components = "evaluated", None, {}
            engine_value = int(bool(values.get(name)))
            if name in HONG_BOTTOM_WINDOWS:
                threshold = self.hong_preparation["minima"][code][name]
                components = {"adjusted_low": float(quote["low"]) * state.last_adj_factor,
                              "threshold": threshold, "window": HONG_BOTTOM_WINDOWS[name]}
                if threshold is None:
                    status = "insufficient_history"
            else:
                components = dict(common)
                if not flags:
                    status = "not_evaluated"
                if name == "total_buy_signal":
                    base = bool(flags.get("total_buy_base"))
                    components["total_buy_base"] = base
                    if base:
                        components.update(chip)
                        if not chip_ready or not chip:
                            status = "missing_chip_state"
                            components.update(concentration_total_score=None, chip_peak_score=None,
                                              turnover_estimate=None)
                        else:
                            score = 1 + int(chip.get("concentration_total_score", 0) > 0) + int(chip.get("chip_peak_score", 0) > 0)
                    else:
                        score = 0
                elif name == "tdx_five_day_level6_no_concentration":
                    base = bool(flags.get("tdx_base"))
                    components.update(tdx_base=base, prior_four_day_hit=prior_hit,
                                      today_hit=bool(base and chip.get("chip_peak_score", 0) > 0))
                    if "ma_class" in cached:
                        components["ma_class"] = cached["ma_class"]
                    if base:
                        components.update(chip)
                    if not prior_hit:
                        if state is None or self._fast_components.bar_count(code, state) < 250:
                            status = "insufficient_history"
                        elif base and (not chip_ready or not chip):
                            status = "missing_chip_state"
                            components.update(concentration_total_score=None, chip_peak_score=None,
                                              turnover_estimate=None)
                else:
                    base = bool(flags.get("sell_base"))
                    components.update(sell_base=base, sell_volume_confirm=sell_volume if base else None)
                    if base and (state is None or len(state.volume_history) < 124):
                        status = "insufficient_history"
            records.append((code, name, engine_value if status == "evaluated" else None,
                            engine_value, status, score if status == "evaluated" else None, components))
        return records

    @classmethod
    def from_state_db(cls, state_db_path: str | Path) -> "RealtimeFactorEngine":
        states = load_runtime_states(state_db_path)
        codes = sorted(states)
        engine = cls(
            code_order=codes,
            fast_signal_provider=default_fast_signal_provider_factory(states),
            chip_provider=default_chip_provider_factory(states),
            sell_volume_provider=default_sell_volume_provider_factory(states),
            states=states,
        )
        engine.hong_preparation = load_hong_preparation(state_db_path, states)
        engine.selectable_fast_provider = True
        return engine

    def release_memory(self) -> None:
        """Release session-only input/provider caches when calculation stops."""
        self._frame_cache.clear()
        self._fast_provider_cache.clear()
        self._fast_components.clear()
        clear_sell_cache = getattr(self.sell_volume_provider, "clear_cache", None)
        if callable(clear_sell_cache):
            clear_sell_cache()
        self.hong_preparation = None
        self.states.clear()
        self.code_order.clear()

    def set_history_alignment(self, reference_codes: list[str] | None) -> None:
        self._frame_cache.set_reference_codes(self.states, reference_codes)

    def _get_fast_provider(self, selected: set[str]) -> Callable:
        key = tuple(sorted(selected))
        provider = self._fast_provider_cache.get(key)
        if provider is None:
            provider = default_fast_signal_provider_factory(
                self.states,
                selected,
                frame_cache=self._frame_cache,
                component_cache=self._fast_components,
            )
            self._fast_provider_cache[key] = provider
        return provider

    def evaluate_round(
        self,
        *,
        quotes: list[dict[str, Any]],
        now: datetime,
        selected_signals: Iterable[str] | None = None,
    ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        start = time.perf_counter()
        quotes_by_code = {str(q.get("htsc_code", "")).upper(): q for q in quotes}
        selected = set(SIGNAL_NAMES if selected_signals is None else selected_signals)
        if selected - set(TRACKABLE_SIGNAL_NAMES):
            raise ValueError("存在未支持的盘中信号")
        if selected.intersection(SIGNAL_NAMES):
            provider = (self._get_fast_provider(selected)
                        if self.selectable_fast_provider else self.fast_signal_provider)
            fast = provider(quotes)
        else:
            fast = {}
        hong_selected = selected.intersection(HONG_BOTTOM_WINDOWS)
        if hong_selected and self.hong_preparation is None:
            self.hong_preparation = build_hong_preparation(self.states)
        total_buy_candidates = [code for code, flags in fast.items() if "total_buy_signal" in selected and flags.get("total_buy_base")]
        tdx_candidates = [code for code, flags in fast.items() if "tdx_five_day_level6_no_concentration" in selected and flags.get("tdx_base")]
        sell_candidates = [code for code, flags in fast.items() if "sell_factor_1_5_120" in selected and flags.get("sell_base")]
        chip_candidates = sorted(set(total_buy_candidates) | set(tdx_candidates))
        chip = self.chip_provider(chip_candidates, quotes, now) if chip_candidates else {}
        sell_volume = self.sell_volume_provider(sell_candidates, quotes) if sell_candidates else {}
        events: list[dict[str, Any]] = []
        snapshot_values: dict[tuple[str, str], float] = {}
        minute_details = []
        minute_selected = sorted(selected) if self.capture_minute_details else ()
        for code in sorted(set(fast) | (set(quotes_by_code).intersection(self.states) if hong_selected else set())):
            quote = quotes_by_code.get(code, {})
            source_ts = quote.get("ts")
            last_price = quote.get("last_price")
            volume = quote.get("pvolume", quote.get("volume"))
            turnover_estimate = chip.get(code, {}).get("turnover_estimate")
            flags = fast.get(code, {})
            chip_values = chip.get(code, {})
            total_buy = False
            if flags.get("total_buy_base"):
                raw = 1.0
                raw += 1.0 if chip_values.get("concentration_total_score", 0.0) > 0.0 else 0.0
                raw += 1.0 if chip_values.get("chip_peak_score", 0.0) > 0.0 else 0.0
                total_buy = raw >= 2.0
            tdx_today = bool(flags.get("tdx_base") and chip_values.get("chip_peak_score", 0.0) > 0.0)
            prior = self.states.get(code).prior_super_strong_no_concentration if code in self.states else []
            prior_hit = bool(np.nanmax(np.append(prior, 0.0)) >= 1.0) if not tdx_today or self.capture_minute_details else False
            tdx_five = bool(tdx_today or prior_hit)
            sell_signal = bool(flags.get("sell_base") and sell_volume.get(code, False))
            for name, value in {
                "total_buy_base": float(bool(flags.get("total_buy_base"))),
                "tdx_base": float(bool(flags.get("tdx_base"))),
                "sell_base": float(bool(flags.get("sell_base"))),
                "concentration_total_score": float(chip_values.get("concentration_total_score", 0.0)),
                "chip_peak_score": float(chip_values.get("chip_peak_score", 0.0)),
                "turnover_estimate": float(turnover_estimate or 0.0),
                "sell_volume_confirm": float(bool(sell_volume.get(code, False))),
                "tdx_five_day_level6_no_concentration": float(tdx_five),
                "total_buy_signal": float(total_buy),
                "sell_factor_1_5_120": float(sell_signal),
            }.items():
                snapshot_values[(code, name)] = value
            signal_values = dict((
                ("tdx_five_day_level6_no_concentration", tdx_five),
                ("total_buy_signal", total_buy),
                ("sell_factor_1_5_120", sell_signal),
            ))
            if hong_selected:
                state = self.states[code]
                low = float(quote.get("low") or math.nan) * float(state.last_adj_factor)
                for name in hong_selected:
                    threshold = self.hong_preparation["minima"][code][name]
                    value = bool(threshold is not None and math.isfinite(low) and low > 0 and low <= threshold)
                    signal_values[name] = value
                    snapshot_values[(code, name)] = float(value)
            if self.capture_minute_details:
                minute_details.extend(self._minute_details(
                    code, minute_selected, quote, flags, chip_values, sell_volume.get(code), signal_values, prior_hit))
            for signal_name, signal_value in signal_values.items():
                if signal_name not in selected or not signal_value:
                    continue
                events.append(
                    {
                        "trading_day": now.strftime("%Y-%m-%d"),
                        "calc_round_id": 0,
                        "signal_time": now.strftime("%Y-%m-%d %H:%M:%S"),
                        "source_tick_ts": source_ts,
                        "htsc_code": code,
                        "signal_name": signal_name,
                        "signal_value": 1.0,
                        "last_price": float(last_price) if last_price is not None else None,
                        "volume": float(volume) if volume is not None else None,
                        "turnover_estimate": turnover_estimate,
                        "turnover_method": TURNOVER_METHOD_LINEAR,
                        "is_estimated": 1,
                        "calc_elapsed_ms": 0.0,
                    }
                )
        elapsed_ms = (time.perf_counter() - start) * 1000.0
        for event in events:
            event["calc_elapsed_ms"] = elapsed_ms
        return events, {
            "quote_count": len(quotes),
            "fast_signal_count": len(fast),
            "total_buy_candidate_count": len(total_buy_candidates),
            "tdx_candidate_count": len(tdx_candidates),
            "sell_candidate_count": len(sell_candidates),
            "chip_candidate_count": len(chip_candidates),
            "signal_count": len(events),
            "snapshot_values": snapshot_values,
            "minute_details": minute_details,
            "calc_elapsed_ms": elapsed_ms,
            "hong_ready_counts": self.hong_preparation["ready_counts"] if self.hong_preparation else {},
        }
