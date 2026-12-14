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
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo
from typing import Any, Callable, Iterable

import numpy as np
import pandas as pd


ROOT_DIR = Path(__file__).resolve().parents[2]
FACTOR_DIR = ROOT_DIR / "实盘环境" / "实盘因子"
if str(FACTOR_DIR) not in sys.path:
    sys.path.append(str(FACTOR_DIR))
if str(ROOT_DIR) not in sys.path:
    sys.path.append(str(ROOT_DIR))

from 实盘环境.实盘因子.KDJ因子 import build_kdj_factor_bundle  # noqa: E402
from 实盘环境.实盘因子.MACD因子 import build_d_class_factor_bundle  # noqa: E402
from 实盘环境.实盘因子.均线因子 import build_ma_class_zxw_bundle  # noqa: E402
from 实盘环境.实盘因子.抄底因子 import build_bottom_fishing_factor_bundle  # noqa: E402
from 实盘环境.实盘因子.筹码结构因子 import (  # noqa: E402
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
ADJUSTMENT_READER_VERSION = "effective_day_adjustment_v4_state_bound_20261116"
FACTOR_FORMULA_VERSION = "canonical_close_v6_real_bar_axis_20261118"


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
    chip_origin_date: str = ""
    chip_invalid_since: str = ""
    quote_adj_factor: float = math.nan
    quote_adj_day: str = ""
    quote_adj_source_hash: str = ""
    history_adj_source_hash: str = ""


def _quote_adjustment_factor(state: CodeRuntimeState, day: str | None = None) -> float:
    """当日行情只用已绑定该交易日的倍率，缺失时不回退前日或1。"""
    value = float(state.quote_adj_factor)
    if (not state.quote_adj_day or not state.quote_adj_source_hash
            or (day is not None and state.quote_adj_day != day)
            or not math.isfinite(value) or value <= 0):
        return math.nan
    return value


def _effective_adjustment_events(frame: pd.DataFrame, day: str) -> list[list[Any]]:
    """QMT毫秒时间戳先转北京时间再取日，不能UTC截日后无条件加自然日。"""
    if frame is None:
        raise ValueError("复权来源未返回数据")
    if frame.empty:
        return []
    table = frame.copy()
    if "time" not in table:
        table = table.reset_index()
        table["time"] = table.iloc[:, 0]
    if "dr" not in table:
        raise ValueError("复权来源缺少dr字段")
    def effective_date(value):
        text = str(value).strip().removesuffix(".0")
        if text.isdigit() and 11 <= len(text) <= 13:
            return pd.to_datetime(int(text), unit="ms", utc=True).tz_convert("Asia/Shanghai").normalize().tz_localize(None)
        if text.isdigit() and len(text) == 8:
            return pd.to_datetime(text, format="%Y%m%d").normalize()
        result = pd.Timestamp(value)
        if result.tzinfo is not None:
            result = result.tz_convert("Asia/Shanghai").tz_localize(None)
        return result.normalize()
    table["effective_date"] = table.time.map(effective_date)
    table["dr"] = pd.to_numeric(table.dr, errors="coerce")
    if table.effective_date.isna().any() or not (np.isfinite(table.dr) & table.dr.gt(0)).all():
        raise ValueError("复权事件日期或倍率非法")
    table = table[table.effective_date.le(pd.Timestamp(day))].sort_values("effective_date")
    if table.effective_date.duplicated().any():
        raise ValueError("同股同生效日存在重复复权事件，须先核实")
    return [[str(row.effective_date.date()), float(row.dr)] for row in table.itertuples()]


def _adjustment_record(code: str, day: str, events: list[list[Any]]) -> dict:
    factor = float(np.cumprod(np.array([row[1] for row in events], dtype=float))[-1]) if events else 1.0
    if not math.isfinite(factor) or factor <= 0:
        raise ValueError("累计复权倍率非法")
    content = dict(code=code, trading_day=day, events=events)
    digest = hashlib.sha256(json.dumps(content, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    return dict(factor=factor, events=events, source_hash=digest)


ANNOUNCEMENT_ADJUSTMENT_POLICY = Path(__file__).resolve().parents[2] / "工具/复权公告修正.json"


def _read_announcement_adjustment_policy():
    """盘中独立校验公告记录；不导入下载模块或改写QMT原始数据。"""
    payload = json.loads(ANNOUNCEMENT_ADJUSTMENT_POLICY.read_text(encoding="utf-8"))
    if payload.get("schema_version") != 1 or not isinstance(payload.get("records"), list):
        raise ValueError("公告复权修正表格式不正确")
    policy = {}
    for item in payload["records"]:
        code = str(item["htsc_code"]).strip().upper()
        day = str(pd.Timestamp(item["effective_date"]).date())
        value = float(item["previous_close"])
        kind = item.get("reference_kind", "official_reference_price")
        if kind == "cash_dividend_theoretical_unrounded":
            price = Decimal(str(item["previous_close"]))
            cash = Decimal(str(item["cash_dividend_per_share"]))
            expected = Decimal(str(item["calculated_reference_price"]))
            if (not all(v.is_finite() for v in (price, cash, expected))
                    or not 0 < cash < price or expected != price - cash):
                raise ValueError(f"现金分红理论参考价不正确: {code} {day}")
            reference = float(expected)
            corrected = float(price / expected)
        elif kind == "official_reference_price":
            reference = float(item["official_reference_price"])
            corrected = value / reference if reference > 0 else math.nan
        else:
            raise ValueError(f"未知公告复权参考价类型: {code} {kind}")
        vendor = float(item["known_vendor_dr"])
        decimals = int(item["source_decimal_places"])
        if (not all(math.isfinite(x) and x > 0 for x in (value, reference, vendor))
                or not 0 <= decimals <= 15 or not item.get("approved_at")
                or not item.get("source_url") or not item.get("source_sha256")):
            raise ValueError(f"公告复权修正记录不完整: {code} {day}")
        if day in policy.setdefault(code, {}):
            raise ValueError(f"公告复权修正重复事件: {code} {day}")
        policy[code][day] = dict(item, corrected_dr=corrected)
    return policy


def _apply_announcement_adjustment_events(code, events, policy, source_frame=None):
    rules = policy.get(code, {})
    if not rules:
        return events, []
    cash_days = {day for day, _ in events if rules.get(day, {}).get("reference_kind")
                 == "cash_dividend_theoretical_unrounded"}
    cash_sources = {}
    if cash_days:
        fields = ["interest", "stockBonus", "stockGift", "allotNum", "gugai"]
        if source_frame is None or any(f not in source_frame for f in fields):
            raise ValueError(f"现金分红公告来源条款冲突或缺失: {code}")
        for index in range(len(source_frame)):
            one = source_frame.iloc[[index]]
            decoded = _effective_adjustment_events(one, max(cash_days))
            if decoded and decoded[0][0] in cash_days:
                cash_sources[decoded[0][0]] = one.iloc[0]
        for day in cash_days:
            row = cash_sources.get(day)
            expected_terms = {"interest": float(rules[day]["cash_dividend_per_share"]),
                              "stockBonus": 0.0, "stockGift": 0.0, "allotNum": 0.0, "gugai": 0.0}
            if row is None or any(pd.isna(row[f]) or float(row[f]) != v
                                  for f, v in expected_terms.items()):
                raise ValueError(f"现金分红公告来源条款冲突或缺失: {code} {day}")
    result, evidence = [], []
    for day, value in events:
        rule = rules.get(day)
        if rule is None:
            result.append([day, value])
            continue
        corrected = rule["corrected_dr"]
        tolerance = 10.0 ** (-int(rule["source_decimal_places"]))
        if not (math.isfinite(value) and
                (math.isclose(value, float(rule["known_vendor_dr"]), rel_tol=0.0, abs_tol=tolerance)
                 or math.isclose(value, corrected, rel_tol=0.0, abs_tol=tolerance))):
            raise ValueError(f"公告复权事件出现新的来源冲突: {code} {day} dr={value}")
        result.append([day, corrected])
        evidence.append(dict(effective_date=day, vendor_dr=value, effective_dr=corrected,
                             source_url=rule["source_url"], source_sha256=rule["source_sha256"],
                             approved_at=rule["approved_at"],
                             reference_kind=rule.get("reference_kind", "official_reference_price")))
    return result, evidence


def read_effective_adjustments(codes, trading_day, *, data_root=r"D:\database") -> dict:
    """本地原始事件与分段逐项核对；批量解析同一时间戳，保留逐股异常与缺失语义。"""
    import duckdb
    root = Path(data_root)
    paths = sorted((root / "stock_adj_daily_raw").glob("year=*/month=*/merged.parquet"))
    segment_path = root / "stock_adj_daily/adj_factor_segments.parquet"
    if not paths or not segment_path.is_file():
        raise ValueError("缺少复权原始事件或分段来源，不能核实无事件股票")
    watched = [*paths, segment_path, ANNOUNCEMENT_ADJUSTMENT_POLICY]
    before = {str(p): (p.stat().st_size,p.stat().st_mtime_ns) for p in watched}
    announcement_policy = _read_announcement_adjustment_policy()
    cash_codes = {code for code in codes if any(rule.get("reference_kind") ==
                  "cash_dividend_theoretical_unrounded" for rule in announcement_policy.get(code, {}).values())}
    with duckdb.connect(config={"threads":1}) as con:
        query_tail = " FROM read_parquet(?, union_by_name=true) WHERE htsc_code IN (SELECT unnest(?))"
        columns = "htsc_code,time,dr" + (",interest,stockBonus,stockGift,allotNum,gugai" if cash_codes else "")
        try:
            raw = con.execute("SELECT " + columns + query_tail, [[str(p) for p in paths], sorted(codes)]).df()
        except duckdb.BinderException:
            # 特定源缺条款只阻断适用股票；其他股票仍按原核验流程处理。
            raw = con.execute("SELECT htsc_code,time,dr" + query_tail,
                              [[str(p) for p in paths], sorted(codes)]).df()
    cash_source_frames = {str(code): frame for code, frame in
                          raw.loc[raw.htsc_code.isin(cash_codes)].groupby("htsc_code")}
    segments = pd.read_parquet(segment_path, columns=["htsc_code","begin_date","xdy"])
    segments["begin_date"] = pd.to_datetime(segments.begin_date).dt.normalize()
    cutoff = pd.Timestamp(trading_day)
    segments = segments[segments.htsc_code.isin(codes) & segments.begin_date.le(cutoff)]
    segment_groups = {}
    for code, date, value in segments.sort_values('begin_date').itertuples(index=False, name=None):
        segment_groups.setdefault(str(code), []).append([str(date.date()), float(value)])
    raw['dr'] = pd.to_numeric(raw.dr, errors='coerce')
    date_cache, date_errors, parsed, parse_errors, invalid = {}, {}, {}, {}, set()
    for code, value, ratio in raw[['htsc_code','time','dr']].itertuples(index=False, name=None):
        code = str(code)
        # 原始time同列同类型；带类型键避免数字与日期字符串被误认为同一输入。
        key = (type(value).__name__, str(value))
        if key not in date_cache and key not in date_errors:
            try:
                text = str(value).strip().removesuffix('.0')
                if text.isdigit() and 11 <= len(text) <= 13:
                    date = pd.to_datetime(int(text), unit='ms', utc=True).tz_convert('Asia/Shanghai').normalize().tz_localize(None)
                elif text.isdigit() and len(text) == 8:
                    date = pd.to_datetime(text, format='%Y%m%d').normalize()
                else:
                    date = pd.Timestamp(value)
                    if date.tzinfo is not None:
                        date = date.tz_convert('Asia/Shanghai').tz_localize(None)
                    date = date.normalize()
                date_cache[key] = date
            except (ValueError, TypeError, OverflowError) as error:
                date_errors[key] = str(error)
        if key in date_errors:
            parse_errors.setdefault(code, date_errors[key])
            continue
        date = date_cache[key]
        if pd.isna(date) or not np.isfinite(ratio) or ratio <= 0:
            invalid.add(code)
        elif date <= cutoff:
            parsed.setdefault(code, []).append((date, float(ratio)))
    records, errors = {}, {}
    for code in sorted(codes):
        try:
            if code in parse_errors:
                raise ValueError(parse_errors[code])
            if code in invalid:
                raise ValueError('复权事件日期或倍率非法')
            rows = sorted(parsed.get(code, []), key=lambda row: row[0])
            if len({row[0] for row in rows}) != len(rows):
                raise ValueError('同股同生效日存在重复复权事件，须先核实')
            events = [[str(date.date()), ratio] for date, ratio in rows]
            vendor_events = events
            events, corrections = _apply_announcement_adjustment_events(
                code, events, announcement_policy, cash_source_frames.get(code))
            if events != segment_groups.get(code, []):
                raise ValueError('北京时间生效事件与已有分段不一致')
            records[code] = _adjustment_record(code, trading_day, events)
            if corrections:
                records[code].update(vendor_events=vendor_events, announcement_corrections=corrections)
        except (ValueError, TypeError, OverflowError) as error:
            errors[code] = str(error)
    if (paths != sorted((root / "stock_adj_daily_raw").glob("year=*/month=*/merged.parquet"))
            or before != {str(p):(p.stat().st_size,p.stat().st_mtime_ns) for p in watched}):
        raise ValueError('核验期间复权来源变化')
    return dict(trading_day=trading_day, records=records, errors=errors, source_files=before,
                evidence='local_historical_reconstruction')



def bind_effective_adjustments(states, evidence, *, history_verified=False):
    """只绑定当日报价倍率；历史倍率、历史OHLC及筹码种子不因此改变。"""
    day = evidence["trading_day"]
    for code,state in states.items():
        record = evidence["records"].get(code)
        state.quote_adj_factor = float(record["factor"]) if record else math.nan
        state.quote_adj_day = day
        state.quote_adj_source_hash = str(record["source_hash"]) if record else ""
        if history_verified:
            # 只认证历史价格所用事件源；筹码递推来源由独立seed_lineage保存，
            # 不把源修订等同于获得用户授权重置真实盘中筹码。
            history = [row for row in record["events"] if row[0] <= state.state_date] if record else None
            state.history_adj_source_hash = (_adjustment_record(code,state.state_date,history)["source_hash"]
                                             if history is not None else "")


def verify_bound_adjustments(states, trading_day, *, data_root=r"D:\database", frozen_evidence=None):
    evidence = read_effective_adjustments(states, trading_day, data_root=data_root)
    if frozen_evidence is not None and (
            frozen_evidence.get("evidence") != "live_qmt_query"
            or frozen_evidence.get("trading_day") != trading_day
            or frozen_evidence.get("formula_version") != FACTOR_FORMULA_VERSION):
        raise ValueError("冻结复权证据来源、日期或公式版本不匹配")
    conflicts = []
    for code,state in states.items():
        bound = _quote_adjustment_factor(state, trading_day)
        current = evidence["records"].get(code)
        # 未取得输入的原盘中状态仍为缺失，不能在盘后偷偷补成已计算值。
        if not math.isfinite(bound):
            continue
        history = [row for row in current["events"] if row[0] <= state.state_date] if current else None
        history_hash = _adjustment_record(code,state.state_date,history)["source_hash"] if history is not None else ""
        if current is not None and frozen_evidence is not None:
            frozen = frozen_evidence.get("records", {}).get(code)
            if frozen is not None:
                events = frozen["events"]
                # 当天QMT冻结事件可领先于昨日收盘的本地库；只允许补当天事件。
                # 历史修订、本地已存在但冲突的当天事件、伪造倍率/摘要仍拒绝。
                recalculated = _adjustment_record(code, trading_day, events)
                local_today = [row for row in current["events"] if row[0] == trading_day]
                if (all(row[0] <= trading_day for row in events)
                        and [row for row in events if row[0] < trading_day] ==
                            [row for row in current["events"] if row[0] < trading_day]
                        and (not local_today or local_today == [row for row in events if row[0] == trading_day])
                        and all(frozen.get(key) == recalculated[key] for key in ("factor", "source_hash"))):
                    current = frozen
        if (not state.history_adj_source_hash or history_hash != state.history_adj_source_hash
                or current is None or current["source_hash"] != state.quote_adj_source_hash or current["factor"] != bound):
            conflicts.append(code)
    if conflicts:
        raise ValueError(f"当日复权输入版本与盘中冻结版本冲突，停止发布: {conflicts[:20]}")
    return evidence


def capture_live_adjustments(state_db, states, trading_day, *, provider=None, data_root=r"D:\database"):
    """启动时核验一次QMT事件并保存不可改写的当日证据；不逐tick查询。"""
    if trading_day != datetime.now(ZoneInfo("Asia/Shanghai")).strftime("%Y-%m-%d"):
        raise ValueError("真实盘前复权采集只能认证当天；历史重算须明确标记为重建证据")
    snapshot = Path(state_db).with_name(f"quote_adjustment_{trading_day}.json")
    if snapshot.exists():
        evidence = json.loads(snapshot.read_text(encoding="utf-8"))
        if (evidence.get("formula_version") != FACTOR_FORMULA_VERSION
                or evidence.get("trading_day") != trading_day or evidence.get("evidence") != "live_qmt_query"
                or set(evidence["records"]) | set(evidence["errors"]) != set(states)):
            raise ValueError("当日已冻结复权证据的公式或股票池不同，不能覆盖")
        bind_effective_adjustments(states,evidence)
        verify_bound_adjustments(states,trading_day,data_root=data_root,frozen_evidence=evidence)
        return evidence
    local = read_effective_adjustments(states,trading_day,data_root=data_root)
    announcement_policy = _read_announcement_adjustment_policy()
    if provider is None:
        from xtquant import xtdata
        # 本库复权基准从2010年开始；查询更早事件会给历史价格多乘一段旧倍率。
        provider = lambda code: xtdata.get_divid_factors(code, "20100101", trading_day.replace("-",""))
    records, errors = {}, dict(local["errors"])
    for code,state in states.items():
        if code in errors:
            continue
        try:
            source_frame = provider(code)
            events = [event for event in _effective_adjustment_events(source_frame,trading_day)
                      if event[0] >= "2010-01-01"]
            vendor_events = events
            events, corrections = _apply_announcement_adjustment_events(
                code, events, announcement_policy, source_frame)
            known = local["records"][code]["events"]
            known_history = [row for row in known if row[0] <= state.state_date]
            if (not state.history_adj_source_hash or state.history_adj_source_hash !=
                    _adjustment_record(code,state.state_date,known_history)["source_hash"]):
                raise ValueError("盘前历史价格未绑定当前复权来源，须重新准备并保留已登记筹码来源")
            if [row for row in events if row[0]<=state.state_date] != [row for row in known if row[0]<=state.state_date]:
                raise ValueError("QMT历史事件修订，需核验历史价格；不得自动重置已登记筹码")
            records[code] = _adjustment_record(code,trading_day,events)
            if corrections:
                records[code].update(vendor_events=vendor_events, announcement_corrections=corrections)
        except Exception as error:
            errors[code] = f"{type(error).__name__}: {error}"
    evidence = dict(trading_day=trading_day, formula_version=FACTOR_FORMULA_VERSION,
        records=records,errors=errors,captured_at=datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(),
        evidence="live_qmt_query",source_files=local["source_files"])
    raw_paths = {str(p) for p in (Path(data_root)/"stock_adj_daily_raw").glob("year=*/month=*/merged.parquet")}
    expected_raw_paths = set(local["source_files"]) - {
        str(Path(data_root)/"stock_adj_daily/adj_factor_segments.parquet"),
        str(ANNOUNCEMENT_ADJUSTMENT_POLICY),
    }
    if (raw_paths != expected_raw_paths or local["source_files"] !=
            {name:(Path(name).stat().st_size,Path(name).stat().st_mtime_ns) for name in local["source_files"]}):
        raise ValueError("盘前认证期间本地复权来源变化，须重新准备")
    # 完整写入临时文件后，用独占硬链接发布；并发者不能覆盖已冻结证据。
    snapshot.parent.mkdir(parents=True,exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w",encoding="utf-8",dir=snapshot.parent,
                                         prefix=snapshot.name+".",suffix=".tmp",delete=False) as stream:
            temporary = Path(stream.name)
            json.dump(evidence,stream,ensure_ascii=False,indent=2)
            stream.flush()
            os.fsync(stream.fileno())
        os.link(temporary,snapshot)
    finally:
        if temporary is not None and temporary.exists():
            temporary.unlink()
    bind_effective_adjustments(states,evidence)
    return evidence


class _HistoricalFrameCache:
    """Keep the per-round historical input frames in memory.

    The factor formulas still receive the same DataFrames as before.  During a
    running session only the synthetic ``TODAY`` row is replaced. The intraday
    board may retain inactive columns when the active history axis is unchanged.
    """

    _FIELDS = ("open", "high", "low", "close")

    def __init__(self) -> None:
        self.retain_inactive_columns = False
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
            value *= _quote_adjustment_factor(state)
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
             float(states[code].quote_adj_factor), states[code].quote_adj_day,
             states[code].quote_adj_source_hash,
             len(states[code].open_history), len(states[code].high_history),
             len(states[code].low_history), len(states[code].close_history))
            for code in code_key
        )
        reuse = code_key == self._codes and history_signature == self._history_signature
        if (not reuse and self.retain_inactive_columns and self._frames
                and self._reference_index is None and self._history_signature is not None
                and set(history_signature).issubset(self._history_signature)):
            # 缓存可保留暂时无报价的列。只有当轮有有效报价的代码参与指标计算。
            # 活动股票的四个价格字段均覆盖原日期轴，才能复用组件缓存。
            remaining_dates = set()
            for frame in self._frames.values():
                remaining_dates.update(frame.index[:-1])
            for code in sorted(code_key, key=lambda c: len(states[c].history_dates),
                               reverse=True):
                state = states[code]
                length = min(len(state.history_dates),
                             *(len(getattr(state, f"{field}_history"))
                               for field in self._FIELDS))
                if length:
                    remaining_dates.difference_update(state.history_dates[-length:])
                if not remaining_dates:
                    break
            reuse = not remaining_dates

        if not reuse:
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
        self._history_validity: dict[str, tuple[tuple, bool]] = {}

    def history_valid(self, code: str, state: CodeRuntimeState) -> bool:
        arrays = tuple(getattr(state, field + "_history") for field in ("open", "high", "low", "close"))
        key = (state.state_date, len(state.history_dates), *(id(a) for a in arrays))
        cached = self._history_validity.get(code)
        if cached is None or cached[0] != key:
            cached = (key, all(np.isfinite(a).all() and (a > 0).all() for a in arrays)
                       and bool(np.all(arrays[1] >= arrays[2])))
            self._history_validity[code] = cached
        return cached[1]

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
        real_dates: dict[str, list[str]] | None = None,
    ) -> None:
        if fast_missing:
            codes = sorted(fast_missing)
            sub = {field: frame.loc[:, codes] for field, frame in frames.items()}
            values = _real_bar_price_last_values(sub, real_dates=real_dates)
            for code in codes:
                entry = self._entries.setdefault(code, {})
                for name in self._COMPONENTS[:-1]:
                    entry[name] = float(values.loc[code, name])
            del values, sub

        if "tdx_five_day_level6_no_concentration" in wanted and ma_missing:
            codes = sorted(ma_missing)
            sub_close = frames["close"].loc[:, codes]
            last = sub_close.index[-1]
            ma = build_ma_class_zxw_bundle(C=sub_close, selected_factors={"ma_class_zxw"}, compact_real_bars=True)["factor_dfs"]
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
                   len(states[code].history_dates), float(states[code].quote_adj_factor),
                   states[code].quote_adj_day, states[code].quote_adj_source_hash)
            if entry.get("_key") != key:
                entry.clear()
                entry["_key"] = key
            if not fast_fields.issubset(entry):
                fast_missing.add(code)
            if "tdx_five_day_level6_no_concentration" in wanted and "ma_class" not in entry:
                ma_missing.add(code)
        self._compute_missing(frames, fast_missing, ma_missing, wanted,
                              real_dates={code: states[code].history_dates for code in fast_missing})
        return {code: self._entries[code] for code in codes}

    def clear(self) -> None:
        self._entries.clear()
        self._generation = None
        self._bar_counts.clear()
        self._history_validity.clear()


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
        values = {}
        for name, window in HONG_BOTTOM_WINDOWS.items():
            window_values = lows[-window:]
            value = (float(np.min(window_values)) if len(lows) >= window
                     and np.isfinite(window_values).all() and (window_values > 0).all() else None)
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
                ,last_adj_factor REAL
                ,last_adj_factor_date TEXT NOT NULL DEFAULT ''
                ,chip_origin_date TEXT NOT NULL DEFAULT ''
                ,chip_invalid_since TEXT NOT NULL DEFAULT ''
                ,quote_adj_factor REAL
                ,quote_adj_day TEXT NOT NULL DEFAULT ''
                ,quote_adj_source_hash TEXT NOT NULL DEFAULT ''
                ,history_adj_source_hash TEXT NOT NULL DEFAULT ''
            );
            """
        )
        existing = {row[1] for row in conn.execute("PRAGMA table_info(code_state)")}
        historical_multiplier = next(row for row in conn.execute("PRAGMA table_info(code_state)")
                                     if row[1] == "last_adj_factor")
        if historical_multiplier[3]:
            # 保留旧表作为库内原件；新表允许真正未知的历史倍率，不写1冒充有效。
            import re
            statement = conn.execute("SELECT sql FROM sqlite_master WHERE name='code_state'").fetchone()[0]
            statement, replaced = re.subn(r"last_adj_factor\s+REAL\s+NOT\s+NULL\s+DEFAULT\s+1(?:\.0)?",
                                           "last_adj_factor REAL", statement, flags=re.IGNORECASE)
            if replaced != 1:
                raise ValueError("未知旧状态倍率列定义，不能自动迁移")
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("ALTER TABLE code_state RENAME TO code_state_before_nullable_v5")
            conn.execute(statement)
            names = ','.join('"'+name.replace('"','""')+'"' for name in sorted(existing))
            conn.execute(f"INSERT INTO code_state ({names}) SELECT {names} FROM code_state_before_nullable_v5")
        for column in ("chip_origin_date", "chip_invalid_since"):
            if column not in existing:
                conn.execute(f"ALTER TABLE code_state ADD COLUMN {column} TEXT NOT NULL DEFAULT ''")
        for column, definition in (("quote_adj_factor", "REAL"), ("quote_adj_day", "TEXT NOT NULL DEFAULT ''"),
                                   ("quote_adj_source_hash", "TEXT NOT NULL DEFAULT ''"),
                                   ("history_adj_source_hash", "TEXT NOT NULL DEFAULT ''")):
            if column not in existing:
                conn.execute(f"ALTER TABLE code_state ADD COLUMN {column} {definition}")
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
                "last_adj_factor": float(state.last_adj_factor) if math.isfinite(state.last_adj_factor) else None,
                "last_adj_factor_date": str(state.last_adj_factor_date or ""),
                "chip_origin_date": str(state.chip_origin_date or ""),
                "chip_invalid_since": str(state.chip_invalid_since or ""),
                "quote_adj_factor": float(state.quote_adj_factor) if math.isfinite(state.quote_adj_factor) else None,
                "quote_adj_day": state.quote_adj_day,
                "quote_adj_source_hash": state.quote_adj_source_hash,
                "history_adj_source_hash": state.history_adj_source_hash,
            }
        )
    conn = _connect_sqlite(db_path)
    try:
        state_dates = [str(row["state_date"]) for row in rows if str(row["state_date"]).strip()]
        meta_values = {
            "schema_version": "6",
            "algorithm_version": algorithm_version,
            "trading_day": trading_day,
            "state_date": max(state_dates) if state_dates else "",
            "adjust_mode": "backward",
            "adjustment_reader_version": ADJUSTMENT_READER_VERSION,
            "formula_version": FACTOR_FORMULA_VERSION,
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
                ,chip_origin_date, chip_invalid_since
                ,quote_adj_factor, quote_adj_day, quote_adj_source_hash
                ,history_adj_source_hash
            )
            VALUES (
                :htsc_code, :state_date, :history_dates_json, :open_blob, :high_blob,
                :low_blob, :close_blob, :volume_blob, :float_shares, :chip_blob,
                :chip_base_low, :chip_n_bins, :recent_abs_concentration_blob,
                :cum_high, :cum_low, :prior_super_strong_no_concentration_blob
                ,:last_adj_factor, :last_adj_factor_date
                ,:chip_origin_date, :chip_invalid_since
                ,:quote_adj_factor, :quote_adj_day, :quote_adj_source_hash
                ,:history_adj_source_hash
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
            last_adj_factor=float(row["last_adj_factor"]) if row["last_adj_factor"] is not None else math.nan,
            last_adj_factor_date=str(row["last_adj_factor_date"] or ""),
            chip_origin_date=str(row["chip_origin_date"] or "") if "chip_origin_date" in row.keys() else "",
            chip_invalid_since=str(row["chip_invalid_since"] or "") if "chip_invalid_since" in row.keys() else "",
            quote_adj_factor=float(row["quote_adj_factor"]) if "quote_adj_factor" in row.keys() and row["quote_adj_factor"] is not None else math.nan,
            quote_adj_day=str(row["quote_adj_day"] or "") if "quote_adj_day" in row.keys() else "",
            quote_adj_source_hash=str(row["quote_adj_source_hash"] or "") if "quote_adj_source_hash" in row.keys() else "",
            history_adj_source_hash=str(row["history_adj_source_hash"] or "") if "history_adj_source_hash" in row.keys() else "",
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


def _daily_seed_root(state_db: str | Path) -> Path:
    primary = Path(state_db).resolve()
    return primary.with_name(primary.stem + "_daily_seeds")


def _seed_identity(conn: sqlite3.Connection) -> tuple[dict, str, set[str]]:
    """按实际状态内容标识种子，忽略更新时间；在同一SQLite读事务中调用。"""
    meta = dict(conn.execute("SELECT key,value FROM state_meta"))
    day = meta.get("trading_day", "")
    if pd.Timestamp(day).strftime("%Y-%m-%d") != day:
        raise ValueError("盘后种子交易日无效")
    digest = hashlib.sha256()
    # 动态月文件来源清单不是种子身份；正常追加未来行情不能使旧日种子失效。
    stable_keys = ("schema_version", "algorithm_version", "trading_day", "state_date", "adjust_mode",
                   "adjustment_reader_version", "formula_version", "code_count")
    stable_meta = {key: meta.get(key) for key in stable_keys}
    digest.update(json.dumps(stable_meta, sort_keys=True, ensure_ascii=False).encode("utf-8"))
    cursor = conn.execute("SELECT * FROM code_state ORDER BY htsc_code")
    columns = [item[0] for item in cursor.description]
    digest.update(json.dumps(columns).encode("utf-8"))
    codes, dates = set(), []
    for row in cursor:
        item = dict(zip(columns, row))
        if not item["htsc_code"] or not item["state_date"] or item["state_date"] >= day:
            raise ValueError("盘后种子逐股日期必须早于使用日")
        codes.add(item["htsc_code"])
        dates.append(item["state_date"])
        for value in row:
            encoded = value if isinstance(value, bytes) else json.dumps(value, ensure_ascii=False).encode("utf-8")
            digest.update(b"B" if isinstance(value, bytes) else b"J")
            digest.update(len(encoded).to_bytes(8, "big"))
            digest.update(encoded)
    if not codes or int(meta.get("code_count", "-1")) != len(codes) or max(dates) != meta.get("state_date"):
        raise ValueError("盘后种子代码数量或状态截止日不一致")
    return meta, digest.hexdigest(), codes


def _seed_registry(root: Path) -> sqlite3.Connection:
    root.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(root / "registry.sqlite", timeout=30)
    conn.execute("PRAGMA synchronous=FULL")
    conn.execute("CREATE TABLE IF NOT EXISTS seeds (trading_day TEXT PRIMARY KEY, payload TEXT NOT NULL, completed INTEGER NOT NULL DEFAULT 0)")
    conn.commit()
    conn.execute("BEGIN IMMEDIATE")
    return conn


def _validate_seed_record(root: Path, record: dict, *, current_version: bool = False) -> Path:
    path = root / record["path"]
    if not path.resolve().is_relative_to(root.resolve()) or not path.is_file():
        raise ValueError("固定盘后种子路径不存在或越界")
    if _file_sha256(path) != record["sha256"]:
        raise ValueError("固定盘后种子内容已改变")
    if current_version and (record["formula_version"] != FACTOR_FORMULA_VERSION
                            or record["adjustment_reader_version"] != ADJUSTMENT_READER_VERSION):
        raise ValueError("固定盘后种子公式或复权版本不一致")
    frozen = record.get("adjustment_sha256")
    if frozen:
        snapshot = path.with_name(f"quote_adjustment_{record['trading_day']}.json")
        if not snapshot.is_file() or _file_sha256(snapshot) != frozen:
            raise ValueError("固定盘后种子的冻结输入已改变或缺失")
    return path


def preserve_close_preopen_seed(state_db: str | Path) -> Path:
    """在推进主库前固定交易日种子；SQLite一致快照与冻结输入成套保存。"""
    primary = Path(state_db).resolve()
    root = _daily_seed_root(primary)
    registry = _seed_registry(root)
    source = None
    temporary = None
    try:
        source = _connect_sqlite(primary, read_only=True)
        source.execute("BEGIN")
        meta, identity, codes = _seed_identity(source)
        day = meta["trading_day"]
        row = registry.execute("SELECT payload,completed FROM seeds WHERE trading_day=?", (day,)).fetchone()
        if row:
            if row[1] == 2:
                raise ValueError(f"{day} 种子已按完成日保留规则清理，不能自动重建")
            record = json.loads(row[0])
            if record["identity"] != identity:
                raise ValueError(f"{day} 已固定盘后种子与当前状态不同，不能静默替换")
            path = _validate_seed_record(root, record)
        else:
            folder = root / day / identity
            folder.mkdir(parents=True, exist_ok=True)
            path = folder / "state.sqlite"
            fd, name = tempfile.mkstemp(prefix="state_", suffix=".partial", dir=folder)
            os.close(fd)
            temporary = Path(name)
            target = sqlite3.connect(temporary)
            try:
                source.backup(target)
                if target.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                    raise ValueError("固定盘后种子SQLite完整性检查失败")
                target.execute("PRAGMA journal_mode=DELETE")
            finally:
                target.close()
            with temporary.open("r+b") as stream:
                os.fsync(stream.fileno())
            os.replace(temporary, path)
            temporary = None
            record = {"contract": "trading_day_seed_v1", "trading_day": day,
                      "state_date": meta["state_date"], "formula_version": meta["formula_version"],
                      "adjustment_reader_version": meta["adjustment_reader_version"], "code_count": len(codes),
                      "identity": identity, "path": path.relative_to(root).as_posix(),
                      "sha256": _file_sha256(path), "source": str(primary), "adjustment_sha256": None}
        frozen = primary.with_name(f"quote_adjustment_{day}.json")
        if frozen.is_file():
            content = frozen.read_bytes()
            payload = json.loads(content.decode("utf-8"))
            if (payload.get("trading_day") != day or payload.get("formula_version") != meta["formula_version"]
                    or payload.get("evidence") != "live_qmt_query"
                    or set(payload.get("records", {})) & set(payload.get("errors", {}))
                    or set(payload.get("records", {})) | set(payload.get("errors", {})) != codes):
                raise ValueError("盘后种子的冻结输入日期、版本、来源或股票池不一致")
            digest = hashlib.sha256(content).hexdigest()
            if record["adjustment_sha256"] and record["adjustment_sha256"] != digest:
                raise ValueError("已固定交易日的冻结输入发生变化，不能替换")
            if not record["adjustment_sha256"]:
                destination = path.with_name(frozen.name)
                fd, name = tempfile.mkstemp(prefix="adjustment_", suffix=".partial", dir=path.parent)
                temporary = Path(name)
                with os.fdopen(fd, "wb") as stream:
                    stream.write(content)
                    stream.flush()
                    os.fsync(stream.fileno())
                os.replace(temporary, destination)
                temporary = None
                record["adjustment_sha256"] = digest
        # 缺真实冻结输入仍保存旧状态；盘后live入口沿用原缺失保护，不阻断下一日准备。
        registry.execute("INSERT INTO seeds(trading_day,payload) VALUES(?,?) ON CONFLICT(trading_day) DO UPDATE SET payload=excluded.payload",
                         (day, json.dumps(record, ensure_ascii=False, sort_keys=True)))
        registry.commit()
        return path
    finally:
        if source is not None:
            source.close()
        registry.close()
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def complete_close_preopen_seed(trading_day: str, state_db: str | Path, *, keep: int = 5) -> None:
    """仅完整因子批次和正式状态提交后调用；未完成种子永不按日期轮转。"""
    if keep < 1:
        raise ValueError("至少保留一个成功交易日种子")
    root = _daily_seed_root(state_db)
    if not (root / "registry.sqlite").is_file():
        return
    registry = _seed_registry(root)
    try:
        registry.execute("UPDATE seeds SET completed=1 WHERE trading_day=? AND completed<>2", (trading_day,))
        rows = registry.execute("SELECT trading_day,payload FROM seeds WHERE completed=1 ORDER BY trading_day DESC").fetchall()
        # 验证保留项后才清理；普通备份和人工历史证据均不在此目录。
        for _, payload in rows[:keep]:
            _validate_seed_record(root, json.loads(payload))
        for day, payload in rows[keep:]:
            record = json.loads(payload)
            path = _validate_seed_record(root, record)
            # 先记录已清理资格；崩溃/并行读取不能将待删目录重新激活。
            registry.execute("UPDATE seeds SET completed=2 WHERE trading_day=? AND completed=1", (day,))
            registry.commit()
            registry.execute("BEGIN IMMEDIATE")
            for item in (path.with_name(f"quote_adjustment_{day}.json"), path):
                try:
                    item.unlink(missing_ok=True)
                except OSError as exc:
                    print(f"[SEED_PRUNE_DEFERRED] {item}: {exc}", flush=True)
        registry.commit()
    finally:
        registry.close()


def find_close_preopen_state(trading_day: str, state_db: str | Path) -> Path:
    """按交易日固定并取得盘后种子，保护消费期；旧历史仍按原规则只读查找。"""
    day = pd.Timestamp(trading_day).strftime("%Y-%m-%d")
    primary = Path(state_db)
    root = _daily_seed_root(primary)
    if (root / "registry.sqlite").is_file():
        registry = _seed_registry(root)
        try:
            row = registry.execute("SELECT payload,completed FROM seeds WHERE trading_day=?", (day,)).fetchone()
            if row:
                if row[1] == 2:
                    raise ValueError(f"{day} 固定盘后种子已清理，不能用其它日期替代")
                record = json.loads(row[0])
                if record.get("trading_day") != day:
                    raise ValueError("固定盘后种子索引交易日不一致")
                selected = _validate_seed_record(root, record, current_version=True)
                # 失败恢复/再次消费须重新保护，不能被另一个已完成日的轮转删掉。
                registry.execute("UPDATE seeds SET completed=0 WHERE trading_day=?", (day,))
                registry.commit()
                return selected
        finally:
            registry.close()
    candidates = [primary, *sorted(primary.parent.glob(f"{primary.stem}_before_*.sqlite"), reverse=True)]
    for path in candidates:
        if not path.is_file():
            continue
        conn = _connect_sqlite(path, read_only=True)
        try:
            meta = dict(conn.execute("SELECT key, value FROM state_meta").fetchall())
        finally:
            conn.close()
        if (meta.get("trading_day") == day and bool(meta.get("state_date")) and meta["state_date"] < day
                and meta.get("adjustment_reader_version") == ADJUSTMENT_READER_VERSION
                and meta.get("formula_version") == FACTOR_FORMULA_VERSION):
            # 主状态仍停在目标日时先固定，防止并行的下一日准备改变盘后输入。
            return preserve_close_preopen_seed(primary) if path == primary else path
    raise RuntimeError(f"{day} 缺少对应盘前状态，停止盘后信号发布；不能用较新的状态或零信号替代")


def _file_sha256(path: str | Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(8 * 1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _accepted_close_replay(trading_day, state_db):
    """仅对登记且已验收的历史日启用真实盘前输入，不能兜底未来缺失状态。"""
    registry = Path(state_db).with_name("close_replay_registry.json")
    if not registry.is_file():
        return None
    document = json.loads(registry.read_text(encoding="utf-8"))
    record = document.get("days", {}).get(trading_day)
    if record is None:
        return None
    if (document.get("formula_version") != FACTOR_FORMULA_VERSION
            or record.get("status") != "validated"
            or record.get("trading_day") != trading_day):
        raise ValueError("历史收盘输入登记未通过当前版本验收，拒绝发布")
    for key in ("preopen_state", "quotes", "snapshot"):
        if _file_sha256(record[key]) != record[key + "_sha256"]:
            raise ValueError(f"历史收盘输入证据变化: {key}")
    conn = _connect_sqlite(record["preopen_state"], read_only=True)
    try:
        meta = dict(conn.execute("SELECT key,value FROM state_meta").fetchall())
    finally:
        conn.close()
    if meta.get("trading_day") != trading_day or not meta.get("state_date") or meta["state_date"] >= trading_day:
        raise ValueError("历史收盘登记与真实盘前日期不一致")
    return record


def _real_bar_price_last_values(frames: dict[str, pd.DataFrame], *, builders=None,
                                real_dates: dict[str, list[str]] | None = None) -> pd.DataFrame:
    """逐股真实K线压紧计算；尾部填充不参与该股最后一根结果的提取。

    历史日期由缓存记录，不能用价格是否完整来删除一根实际存在的K线。
    无日期元信息的独立调用，仅将OHLC全空的对齐槽视作空行。
    """
    close = frames["close"]
    # 日期单独传递，不放进DataFrame.attrs，避免每次切列都深拷贝整池历史。
    dates = real_dates
    observed = (pd.DataFrame({code: close.index.isin([*dates[code], "TODAY"])
                             for code in close.columns}, index=close.index)
                if dates is not None else
                frames["open"].notna() | frames["high"].notna() |
                frames["low"].notna() | close.notna())
    counts = observed.sum().to_numpy(dtype=int)
    width = int(counts.max()) if len(counts) else 0
    if not width:
        return pd.DataFrame(index=close.columns)
    packed = {}
    valid = counts > 0
    for name, field in zip("OHLC", ("open", "high", "low", "close")):
        source = frames[field].to_numpy(dtype=float)
        array = np.full((width, len(counts)), np.nan)
        for column, count in enumerate(counts):
            array[:count, column] = source[observed.iloc[:, column].to_numpy(), column]
            valid[column] &= bool(np.isfinite(array[:count, column]).all() and (array[:count, column] > 0).all())
        packed[name] = pd.DataFrame(array, columns=close.columns)
    if builders is None:
        builders = (build_d_class_factor_bundle, build_kdj_factor_bundle, build_bottom_fishing_factor_bundle)
    result = {}
    for builder in builders:
        bundle = builder(**packed)
        for key in bundle.get("factor_name_map", {key: key for key in bundle["factor_dfs"]}).values():
            if key not in result:
                values = bundle["factor_dfs"][key].to_numpy(dtype=float)
                result[key] = np.where(counts > 0, values[np.maximum(counts-1, 0), np.arange(len(counts))], np.nan)
    valid &= (packed["H"].ge(packed["L"]) | packed["H"].isna()).all().to_numpy()
    output = pd.DataFrame(result, index=close.columns)
    output.loc[~valid, :] = np.nan
    return output


def evaluate_close_price_scenarios(scenarios: list[dict[str, Any]]) -> pd.DataFrame:
    """批算独立历史收盘窗口；每列按该股真实K线计算。

    positions 指向市场交易日期轴，OHLC 含前1300根真实行情及当日盘前倍率报价。
    不合格行情由调用方排除或标记，不能用填0/前向填充掩盖输入缺失。
    """
    if not scenarios:
        return pd.DataFrame()
    # 各股从第0根起压紧，短历史只在尾部填充；提取各自最后真实位置。
    # 不按历史长度拆成数百次调用，保持多股票向量化计算效率。
    counts = np.asarray([len(item["positions"]) for item in scenarios], dtype=int)
    width = max(len(item["positions"]) for item in scenarios)
    arrays = {field: np.full((width, len(scenarios)), np.nan) for field in "OHLC"}
    valid = np.ones(len(scenarios), dtype=bool)
    for column, item in enumerate(scenarios):
        positions = np.asarray(item["positions"], dtype=int)
        if len(positions) < 2 or len(positions) > 1301 or np.any(np.diff(positions) <= 0):
            raise ValueError("收盘场景必须包含前日历史与当日，最多1301根且顺序唯一")
        if positions[0] < 0 or positions[-1] >= int(item["length"]):
            raise ValueError("场景日期位置越界")
        for field in "OHLC":
            values = np.asarray(item[field], dtype=float)
            if len(values) != len(positions):
                raise ValueError("场景行情长度不一致")
            valid[column] &= np.isfinite(values).all() and (values > 0).all()
            arrays[field][:len(values), column] = values
        valid[column] &= np.all(np.asarray(item["H"]) >= np.asarray(item["L"]))
    frames = {name: pd.DataFrame(values) for name, values in arrays.items()}
    result = {}
    for bundle in (build_d_class_factor_bundle(**frames), build_kdj_factor_bundle(**frames),
                   build_bottom_fishing_factor_bundle(**frames)):
        for key in set(bundle["factor_name_map"].values()):
            # MAC与抄底模块存在同名辅助字段，公开MAC字段以MAC bundle为准。
            # 下游抄底总分/K线底仍由自身bundle独立计算，不替换内部公式。
            if key not in result:
                result[key] = bundle["factor_dfs"][key].to_numpy(dtype=float)[counts-1, np.arange(len(counts))]
    # 实盘只直接使用均线类；其余均线字段由日频入口按各自窗口计算。
    result["ma_class_zxw"] = build_ma_class_zxw_bundle(C=frames["C"], selected_factors={"ma_class_zxw"}, compact_real_bars=True)["factor_dfs"]["ma_class_zxw"].to_numpy(dtype=float)[counts-1, np.arange(len(counts))]
    output = pd.DataFrame(result)
    output.loc[~valid, :] = np.nan
    return output


def recompute_close_factors(
    *, states: dict[str, CodeRuntimeState], quotes: list[dict[str, Any]],
    trading_day: str, reference_codes: list[str] | None = None,
    include_mac: bool = True, hong_preparation: dict | None = None,
    include_components: bool = False,
    chip_factor_dfs: dict[str, pd.DataFrame] | None = None,
) -> dict[str, Any]:
    """从盘前种子和最终 OHLCV 重算收盘值，不读取盘中信号输出。

    与盘中使用相同的逐股 1300 根真实历史、前日股本、复权倍率、
    筹码种子及前四日强底状态。调用不推进种子、不写任何生产数据。
    """
    day = pd.Timestamp(trading_day).normalize()
    now = datetime.combine(day.date(), dt_time(15, 0))
    codes = [str(q["htsc_code"]).upper() for q in quotes]
    if len(codes) != len(set(codes)):
        raise ValueError("收盘行情存在重复股票")
    missing = sorted(set(codes) - set(states))
    if missing:
        raise ValueError(f"收盘行情缺少盘前状态: {missing[:10]}")
    if chip_factor_dfs is not None:
        from 筹码结构因子 import get_factor_lookback_config as chip_config
        required = set(chip_config()["factor_lookback_days"])
        if not required.issubset(chip_factor_dfs):
            raise ValueError("盘后复用筹码结果缺少必要字段")
        for name in required:
            frame = chip_factor_dfs[name]
            if (not frame.index.equals(pd.DatetimeIndex([day])) or not frame.columns.is_unique
                    or set(codes) - set(frame.columns)
                    or np.isinf(frame.loc[day, codes].to_numpy(dtype=float)).any()):
                raise ValueError(f"盘后复用筹码结果日期、股票集合或数值非法: {name}")
    invalid_quotes = set()
    for code, quote in zip(codes, quotes):
        state = states[code]
        if not state.history_dates or pd.Timestamp(state.history_dates[-1]) >= day:
            raise ValueError(f"{code} 盘前历史包含当日或未来行情")
        dates = pd.DatetimeIndex(state.history_dates)
        if not dates.is_unique or not dates.is_monotonic_increasing or str(dates[-1].date()) != state.state_date:
            raise ValueError(f"{code} 盘前历史日期未排序、重复或水位不一致")
        if not 0 < len(state.history_dates) <= 1300:
            raise ValueError(f"{code} 盘前历史根数不符合 1300 根契约")
        if any(len(getattr(state, f"{field}_history")) != len(state.history_dates)
               for field in ("open", "high", "low", "close")):
            raise ValueError(f"{code} 历史日期和价格长度不一致")
        try:
            valid_price = (math.isfinite(_quote_adjustment_factor(state, str(day.date())))
                           and all(math.isfinite(float(quote.get(field, math.nan))) and float(quote[field]) > 0
                               for field in ("open", "high", "low", "last_price"))
                           and float(quote["high"]) >= float(quote["low"]))
        except (TypeError,ValueError):
            valid_price = False
        if not valid_price:
            invalid_quotes.add(code)
    if invalid_quotes:
        valid_quotes = [q for q in quotes if str(q["htsc_code"]).upper() not in invalid_quotes]
        if valid_quotes:
            result = recompute_close_factors(states=states, quotes=valid_quotes,trading_day=trading_day,
                reference_codes=reference_codes,include_mac=include_mac,hong_preparation=hong_preparation,
                include_components=include_components,chip_factor_dfs=chip_factor_dfs)
            result["factor_dfs"] = {key:frame.reindex(columns=codes) for key,frame in result["factor_dfs"].items()}
        else:
            keys = set(TRACKABLE_SIGNAL_NAMES)
            builders = [build_d_class_factor_bundle] if include_mac else []
            if include_components:
                from 筹码结构因子 import get_factor_lookback_config as chip_config
                keys.update(chip_config()["factor_lookback_days"])
                keys.update(sys.modules[build_ma_class_zxw_bundle.__module__]._ZXW_MA_CLASS_FACTOR_KEYS)
                builders.extend([build_kdj_factor_bundle,build_bottom_fishing_factor_bundle])
            for builder in builders:
                keys.update(sys.modules[builder.__module__].get_factor_lookback_config()["factor_lookback_days"])
            result = {"factor_dfs":{key:pd.DataFrame(np.nan,index=[day],columns=codes) for key in keys},
                      "factor_name_map":{key:key for key in keys}}
        result["invalid_quote_codes"] = sorted(invalid_quotes)
        return result
    frame_cache = _HistoricalFrameCache()
    frame_cache.set_reference_codes(states, reference_codes or codes)
    components = _FastSignalComponentCache()
    fast = default_fast_signal_provider_factory(
        states, TRACKABLE_SIGNAL_NAMES, frame_cache=frame_cache, component_cache=components)
    chip_provider = default_chip_provider_factory(states) if chip_factor_dfs is None else None

    def checked_chip(candidates, close_quotes, close_time):
        # 缺失种子由逐项资格状态返回 null，不阻断其他股票，也不回退成 0。
        if chip_factor_dfs is not None:
            quotes_by_code = {str(q['htsc_code']).upper(): q for q in close_quotes}
            result = {}
            for code in candidates:
                values = {name: float(chip_factor_dfs[name].at[day, code])
                          for name in ('concentration_total_score', 'chip_peak_score')}
                if not all(math.isfinite(value) for value in values.values()):
                    result[code] = {}
                    continue
                quote = quotes_by_code[code]
                values['turnover_estimate'] = estimate_full_day_turnover(
                    quote.get('pvolume', quote.get('volume')), states[code].float_shares, close_time)
                result[code] = values
            return result
        return chip_provider(candidates, close_quotes, close_time)

    engine = RealtimeFactorEngine(
        code_order=sorted(codes), states=states, fast_signal_provider=fast,
        chip_provider=checked_chip, sell_volume_provider=default_sell_volume_provider_factory(states))
    engine._frame_cache = frame_cache
    engine._fast_components = components
    engine.hong_preparation = hong_preparation
    engine.capture_minute_details = True
    _, stats = engine.evaluate_round(quotes=quotes, now=now, selected_signals=TRACKABLE_SIGNAL_NAMES)
    values = stats["snapshot_values"]
    # 与网页使用相同的资格状态：历史不足是未知，不是一次已评估的 0。
    for code, name, value, *_ in stats["minute_details"]:
        values[(code, name)] = np.nan if value is None else float(value)
    factor_dfs = {
        name: pd.DataFrame([[values[(code, name)] for code in codes]], index=[day], columns=codes)
        for name in TRACKABLE_SIGNAL_NAMES
    }
    names = {name: name for name in TRACKABLE_SIGNAL_NAMES}
    if include_mac and codes:
        frames = frame_cache.get_frames(states, dict(zip(codes, quotes)), codes)
        mac = _real_bar_price_last_values(frames, builders=(build_d_class_factor_bundle,),
            real_dates={code: states[code].history_dates for code in codes})
        for name in mac:
            factor_dfs[name] = pd.DataFrame([mac.loc[codes, name].to_numpy()], index=[day], columns=codes)
            names[name] = name
    if include_components and codes:
        frames = frame_cache.get_frames(states, dict(zip(codes, quotes)), codes)
        inputs = dict(zip("OHLC", (frames[field] for field in ("open", "high", "low", "close"))))
        values = _real_bar_price_last_values(frames, builders=(build_kdj_factor_bundle, build_bottom_fishing_factor_bundle),
            real_dates={code: states[code].history_dates for code in codes})
        for name in values:
            if name not in factor_dfs:
                factor_dfs[name] = pd.DataFrame([values.loc[codes, name].to_numpy()], index=[day], columns=codes)
                names[name] = name
        for bundle in (build_ma_class_zxw_bundle(C=inputs["C"], compact_real_bars=True),):
            for name in set(bundle["factor_name_map"].values()):
                if name not in factor_dfs:
                    factor_dfs[name] = pd.DataFrame([bundle["factor_dfs"][name].loc["TODAY", codes].to_numpy(dtype=float)],
                                                    index=[day], columns=codes)
            names.update(bundle["factor_name_map"])
        from 筹码结构因子 import get_factor_lookback_config as chip_config
        detail_by_code = ({code: _compute_selected_chip_outputs(states[code], quote, now, all_factors=True)
                           for code, quote in zip(codes, quotes)} if chip_factor_dfs is None else None)
        for name in chip_config()["factor_lookback_days"]:
            factor_dfs[name] = (chip_factor_dfs[name].loc[[day], codes].copy() if chip_factor_dfs is not None
                               else pd.DataFrame([[detail_by_code[code].get(name,np.nan) for code in codes]],
                                                 index=[day],columns=codes))
            names[name] = name
        for code in codes:
            if not components.history_valid(code,states[code]):
                for name,frame in factor_dfs.items():
                    if name not in TRACKABLE_SIGNAL_NAMES and name not in chip_config()["factor_lookback_days"]:
                        frame.loc[day,code] = np.nan
    return {"factor_dfs": factor_dfs, "factor_name_map": names}


def load_close_factor_bundle(
    trading_day: str, *, daily_dir: str | Path = r"D:\database\stock_basic_data_daily",
    state_db: str | Path = r"D:\database\realtime_factor_state\factor_state.sqlite",
    batch_size: int = 200, verify_saved_snapshot: bool = True,
    adjustment_mode: str = "live", adjustment_data_root: str | Path = r"D:\database",
    chip_state_path: str | Path | None = None, chip_pending_receipt: dict | None = None,
    allowed_codes: Iterable[str] | None = None,
    resume_context: dict | None = None,
) -> dict[str, Any]:
    """盘后生产入口：读取本地收盘行情，按原盘前版本重新计算九信号和 MAC。"""
    import duckdb
    day = pd.Timestamp(trading_day).normalize()
    if allowed_codes is not None:
        allowed_codes = tuple(sorted(set(allowed_codes)))
    replay = _accepted_close_replay(str(day.date()), state_db)
    path = Path(replay["preopen_state"]) if replay else find_close_preopen_state(str(day.date()), state_db)
    revision_manifest = Path(r"D:\database\signal_daily\_state\accepted_close_source_residuals.json")
    source_revision = None
    if (not replay and revision_manifest.is_file()
            and Path(state_db).resolve() == Path(r"D:\database\realtime_factor_state\factor_state.sqlite").resolve()):
        source_revision = json.loads(revision_manifest.read_text(encoding="utf-8")).get("dates", {}).get(str(day.date()))
        replacement = (source_revision or {}).get("preopen_state_override")
        if replacement:
            if (source_revision.get("status") != "audited_user_authorized"
                    or source_revision.get("formula_version") != FACTOR_FORMULA_VERSION
                    or not source_revision.get("authorization")):
                raise ValueError("收盘重建状态缺少有效来源修订授权")
            revised_path = Path(replacement["path"])
            if hashlib.sha256(revised_path.read_bytes()).hexdigest() != replacement["sha256"]:
                raise ValueError("收盘重建状态已改变，拒绝使用旧验收")
            path = revised_path
    daily_path = Path(daily_dir) / f"year={day.year}/month={day.month:02d}/merged.parquet"
    adjustment_snapshot = path.with_name(f"quote_adjustment_{trading_day}.json")
    quote_path = Path(replay["quotes"]) if replay else daily_path
    watched = [path, Path(str(path) + "-wal"), quote_path, adjustment_snapshot]
    if source_revision:
        watched.append(revision_manifest)
    def fingerprint():
        result = {str(item): (item.stat().st_size, item.stat().st_mtime_ns) if item.exists() else None
                  for item in watched}
        if not replay:
            result["__adjustment_raw_paths__"] = tuple(str(p) for p in sorted(
                (Path(adjustment_data_root)/"stock_adj_daily_raw").glob("year=*/month=*/merged.parquet")))
        return result
    before = fingerprint()
    states = load_runtime_states(path)
    if adjustment_mode not in {"live", "historical_reconstruction"}:
        raise ValueError("未知复权证据模式")
    if replay:
        # 已获授权的旧日复现：沿用那一天真实盘前倍率，不回滚现有QMT原始库。
        for state in states.values():
            state.quote_adj_factor = state.last_adj_factor
            state.quote_adj_day = str(day.date())
            state.quote_adj_source_hash = "preserved_actual_preopen_ratio"
        saved_adjustment = {"evidence":"preserved_actual_preopen_state", "errors":{}}
    elif adjustment_mode == "live":
        if not adjustment_snapshot.is_file():
            raise ValueError("缺少当天真实盘前复权证据，停止盘后发布")
        saved_adjustment = json.loads(adjustment_snapshot.read_text(encoding="utf-8"))
        if (saved_adjustment.get("formula_version") != FACTOR_FORMULA_VERSION
                or saved_adjustment.get("trading_day") != str(day.date())
                or saved_adjustment.get("evidence") != "live_qmt_query"
                or set(saved_adjustment.get("records", {})) | set(saved_adjustment.get("errors", {})) != set(states)):
            raise ValueError("当日复权快照的日期、公式版本、来源或股票池不一致")
        bind_effective_adjustments(states,saved_adjustment)
    else:
        # 只能由显式历史重建/验收调用；不冒充当时真实盘前证据。
        saved_adjustment = read_effective_adjustments(states,str(day.date()),data_root=adjustment_data_root)
        bind_effective_adjustments(states,saved_adjustment)
    adjustment_evidence = ({"source_files":{}} if replay else
        verify_bound_adjustments(states,str(day.date()),data_root=adjustment_data_root,
            frozen_evidence=saved_adjustment if adjustment_mode == "live" else None))
    if before != fingerprint():
        raise RuntimeError("读取复权证据期间盘前状态或日线变化，拒绝发布")
    watched.extend(Path(name) for name in adjustment_evidence["source_files"])
    before.update(adjustment_evidence["source_files"])
    if before != fingerprint():
        raise RuntimeError("读取复权证据后源文件变化，拒绝发布")
    if replay:
        daily = pd.read_parquet(quote_path, columns=["htsc_code","open","high","low","last_price","pvolume"])
    else:
        with duckdb.connect(config={"threads": 2}) as conn:
            daily = conn.execute("""
            SELECT htsc_code, open, high, low, close AS last_price, volume AS pvolume
            FROM read_parquet(?, hive_partitioning=true)
            WHERE time >= ? AND time < ? ORDER BY htsc_code
            """, [str(daily_path),
                  day, day + pd.Timedelta(days=1)]).df()
    if allowed_codes is not None:
        daily = daily.loc[daily.htsc_code.isin(set(allowed_codes))].copy()
    if daily.empty or daily.htsc_code.duplicated().any():
        raise ValueError("收盘行情为空或主键重复")
    # 上市首日未有盘前状态，不属于当天盘中可计算池；保留给原日频新股路径。
    missing_codes = sorted(set(daily.htsc_code) - set(states))
    if missing_codes:
        with duckdb.connect(config={"threads": 2}) as conn:
            existing = conn.execute("""
                SELECT DISTINCT htsc_code FROM read_parquet(?)
                WHERE htsc_code IN (SELECT unnest(?)) AND time < ?
            """, [str(Path(daily_dir) / "year=*/month=*/merged.parquet"), missing_codes, day]).fetchall()
        if existing:
            raise ValueError(f"已上市股票缺少当日盘前状态，停止发布: {existing[:10]}")
    daily = daily[daily.htsc_code.isin(states)].copy()
    reference_codes = daily.htsc_code.tolist()
    chip_bundle = None
    if chip_state_path is not None:
        if replay or adjustment_mode != 'live' or verify_saved_snapshot:
            raise ValueError('日更筹码单次续算只用于正常盘后入口，不混用历史回放或收盘对照')
        from 筹码日更增量 import prepare_canonical_chip_bundle
        chip_bundle = prepare_canonical_chip_bundle(
            str(day.date()), daily, states, sys.modules[__name__],
            state_path=chip_state_path, pending_receipt=chip_pending_receipt,
            resume_scope={'context': resume_context,
                          'approved_codes': sorted(allowed_codes if allowed_codes is not None else states)})
    hong = build_hong_preparation(states)
    pieces: dict[str, list[pd.DataFrame]] = {}
    names = {}
    resume_journal = None
    if chip_bundle is not None:
        from 因子热缓存管理 import FactorResumeJournal, resume_input_digest
        # 冻结种子按实际读取内容摘要，不将日线整月文件stamp存成恢复门槛。
        reference_set = set(reference_codes)
        state_digest = resume_input_digest({code: {**vars(state),
            'history_dates': np.asarray(state.history_dates, dtype='U10')}
            for code, state in states.items() if code in reference_set})
        source_files = [Path(__file__), *sorted(FACTOR_DIR.glob('*.py'))]
        implementation = resume_input_digest({str(p): hashlib.sha256(p.read_bytes()).hexdigest()
                                              for p in source_files})
        resume_journal = FactorResumeJournal(Path(chip_state_path).parent, 'canonical_v6',
            context={'day': str(day.date()), 'formula': FACTOR_FORMULA_VERSION,
                     'implementation': implementation, 'scope': resume_context,
                     'approved_codes': list(allowed_codes) if allowed_codes is not None else sorted(states)})
    for start in range(0, len(daily), max(1, batch_size)):
        part = daily.iloc[start:start + max(1, batch_size)]
        bundle = None
        if resume_journal is not None:
            slot = resume_input_digest(part.htsc_code.tolist())
            input_digest = resume_input_digest({'states': state_digest, 'quotes': part.reset_index(drop=True),
                'reference_codes': reference_codes, 'chip': {key: frame.loc[:, part.htsc_code.tolist()]
                    for key, frame in chip_bundle['factor_dfs'].items()}})
            bundle = resume_journal.load(slot, input_digest)
        if bundle is None:
            bundle = recompute_close_factors(states=states,
                quotes=part.to_dict("records"),
                trading_day=str(day.date()), reference_codes=reference_codes, hong_preparation=hong,
                include_components=True,
                chip_factor_dfs=chip_bundle['factor_dfs'] if chip_bundle is not None else None)
            if resume_journal is not None:
                resume_journal.save(slot, input_digest, bundle)
        names.update(bundle["factor_name_map"])
        for key, frame in bundle["factor_dfs"].items():
            pieces.setdefault(key, []).append(frame)
    if before != fingerprint():
        raise RuntimeError("计算期间盘前状态或日线源发生变化，拒绝发布")
    factor_dfs = {key: pd.concat(frames, axis=1) for key, frames in pieces.items()}
    verification = verify_close_factor_snapshot(str(day.date()), factor_dfs,
        replay_reference=replay) if verify_saved_snapshot else {"status": "caller_verifies"}
    return {"factor_dfs": factor_dfs,
            "factor_name_map": names,
            "pending_chip_state": chip_bundle['pending_state'] if chip_bundle is not None else None,
            "provenance": {"trading_day": str(day.date()), "preopen_state": str(path),
                           "codes": len(daily), "without_preopen_state": missing_codes,
                           "history_bars": 1300, "input": "archived_original_ohlcv" if replay else "local_daily_ohlcv",
                           "adjustment_evidence": saved_adjustment["evidence"],
                           "adjustment_missing": saved_adjustment["errors"],
                            "approved_source_revision": source_revision.get("revision_description") if source_revision else None,
                           "source_fingerprint": before,
                           "resumed_batches": resume_journal.hits if resume_journal is not None else 0,
                           "close_snapshot_verification": verification,
                            "chip_calculation": chip_bundle['run_info'] if chip_bundle is not None else None,
                           "copied_intraday_signals": False}}


def _verified_source_residuals(trading_day, mismatches, release_manifest):
    """Only waive explicitly audited source residuals, retaining exact differences."""
    if release_manifest is None:
        return []
    path = Path(release_manifest).with_name("accepted_close_source_residuals.json")
    if not path.is_file():
        return []
    document = json.loads(path.read_text(encoding="utf-8"))
    record = document.get("dates", {}).get(trading_day)
    if not record:
        return []
    if (record.get("formula_version") != FACTOR_FORMULA_VERSION
            or record.get("status") != "audited_user_authorized"
            or not record.get("authorization") or not record.get("evidence_files")):
        raise ValueError("已接受来源差异的授权或版本记录无效")
    for evidence in record["evidence_files"]:
        source = Path(evidence["path"])
        if not source.is_file() or hashlib.sha256(source.read_bytes()).hexdigest() != evidence["sha256"]:
            raise ValueError(f"已接受来源差异的证据改变: {source}")
    approved = {}
    for item in record.get("items", []):
        if item.get("reason") not in {"audited_float_tail", "authorized_capital_revision"}:
            raise ValueError("未授权的收盘差异原因")
        key = (item["code"], item["factor"])
        if key in approved:
            raise ValueError("收盘差异授权存在重复主键")
        approved[key] = item
    normalize = lambda value: None if pd.isna(value) else float(value)
    accepted = []
    for code, factor, expected, actual in mismatches:
        item = approved.get((code, factor))
        if item and (item["snapshot"], item["recomputed"]) == (normalize(expected), normalize(actual)):
            accepted.append(item)
    return accepted


def verify_close_factor_snapshot(trading_day, factor_dfs, snapshot_dir=r"D:\database\intraday_signal_web\factor_snapshots",
                                 release_manifest=r"D:\database\signal_daily\_state\factor_formula_release.json",
                                 replay_reference=None):
    """日更发布闸门：有真实收盘快照时逐字段核验，差异不能静默落盘。"""
    path = Path(replay_reference["snapshot"]) if replay_reference else Path(snapshot_dir) / f"factor_snapshot_{trading_day}.sqlite"
    if not path.is_file():
        return {"status": "no_saved_close_snapshot", "compared": 0}
    conn = _connect_sqlite(path, read_only=True)
    try:
        fields = {row[1] for row in conn.execute("PRAGMA table_info(stock_snapshots)")}
        meta_column = "factor_meta_json" if "factor_meta_json" in fields else "'{}'"
        rows = conn.execute(f"SELECT htsc_code,quote_at,factors_json,{meta_column} FROM stock_snapshots").fetchall()
    finally:
        conn.close()
    compared = 0
    mismatches = []
    checked_factors = set()
    activated_at = None
    if replay_reference is None and release_manifest is not None and Path(release_manifest).is_file():
        release = json.loads(Path(release_manifest).read_text(encoding="utf-8"))
        if release.get("formula_version") != FACTOR_FORMULA_VERSION:
            raise ValueError("正式发布清单与计算引擎版本不一致，拒绝发布")
        activated_at = datetime.fromisoformat(release["activated_at"])
        if activated_at.tzinfo is not None:
            raise ValueError("正式启用时间必须是北京时间，拒绝含糊的时区")
    legacy_compared, legacy_differences = 0, 0
    legacy_examples, legacy_versions = [], set()
    for code, quote_at, raw_values, raw_meta in rows:
        values, metadata = json.loads(raw_values), json.loads(raw_meta)
        for name, expected in values.items():
            if name not in factor_dfs or code not in factor_dfs[name].columns:
                continue
            timestamp = metadata.get(name, {}).get("quote_at") or quote_at
            if not f"{trading_day} 15:00:00" <= timestamp <= f"{trading_day} 15:05:59":
                continue
            actual = float(factor_dfs[name].iloc[0][code])
            equal = pd.isna(actual) if expected is None else np.isfinite(actual) and actual == float(expected)
            version = metadata.get(name, {}).get("formula_version")
            if version != FACTOR_FORMULA_VERSION and replay_reference is None:
                if activated_at is not None:
                    calculated_at = metadata.get(name, {}).get("calculated_at") or timestamp
                    evidence_time = max(datetime.fromisoformat(timestamp), datetime.fromisoformat(calculated_at))
                    if evidence_time >= activated_at:
                        raise ValueError(f"{trading_day} 启用新版后仍出现旧版快照，拒绝发布: {code}/{name}")
                    # 旧版原始证据单列，绝不记入新版逐项一致的计数。
                    legacy_compared += 1
                    legacy_versions.add(version or "unversioned")
                    if not equal:
                        legacy_differences += 1
                        if len(legacy_examples) < 20:
                            legacy_examples.append({"code": code, "factor": name, "snapshot": expected,
                                                    "recomputed": float(actual) if np.isfinite(actual) else None})
                    continue
                raise ValueError(f"{trading_day} 快照仍是旧版或未标记版本且没有发布边界，拒绝发布: {code}/{name}")
            compared += 1
            checked_factors.add(name)
            if not equal:
                mismatches.append((code, name, expected, actual))
    if replay_reference is not None:
        approved = {(r["code"],r["factor"]):(r["snapshot"],r["recomputed"])
                    for r in replay_reference.get("accepted_residuals", [])}
        normalize = lambda value: None if pd.isna(value) else float(value)
        actual = {(code,name):(normalize(old),normalize(new)) for code,name,old,new in mismatches}
        if compared != replay_reference["compared"] or actual != approved:
            raise ValueError(f"{trading_day} 历史实测复验范围或差异清单改变，拒绝发布")
        return {"status":"matched_actual_snapshot_with_audited_residuals", "compared":compared,
                "matched":compared-len(mismatches), "differences":len(mismatches),
                "checked_factors":sorted(checked_factors), "legacy_reference_is_acceptance":True}
    accepted_residuals = _verified_source_residuals(trading_day, mismatches, release_manifest) if mismatches else []
    accepted_keys = {(item["code"], item["factor"]) for item in accepted_residuals}
    unresolved = [item for item in mismatches if (item[0], item[1]) not in accepted_keys]
    if unresolved:
        raise ValueError(f"{trading_day} 收盘信号仍有 {len(unresolved)} 项不一致，拒绝发布: {unresolved[:5]}")
    status = ("matched_with_legacy_excluded" if legacy_compared else "matched") if compared else (
        "legacy_close_snapshot_only" if legacy_compared else "no_qualified_close_snapshot")
    return {"status": "matched_with_audited_source_residuals" if accepted_residuals else status, "compared": compared,
            "matched": compared - len(mismatches), "differences": len(mismatches),
            "accepted_source_residuals": accepted_residuals,
            "checked_factors": sorted(checked_factors),
            "legacy_compared": legacy_compared, "legacy_differences": legacy_differences,
            "legacy_versions": sorted(legacy_versions), "legacy_difference_examples": legacy_examples,
            "version_activated_at": activated_at.isoformat(" ") if activated_at is not None else None,
            "no_saved_close_snapshot": sorted(set(TRACKABLE_SIGNAL_NAMES) - checked_factors)}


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
            current = float(current) * _quote_adjustment_factor(state)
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
                "_invalid_history": not _fast_components.history_valid(code, states[code]),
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
    *, all_factors: bool = False,
) -> dict[str, float]:
    # 新股行情可先入状态；股本/筹码尚未就绪时不伪造筹码确认信号。
    if state.chip_invalid_since or not state.chip.size or state.chip_n_bins <= 0 or not np.isfinite(state.float_shares) or state.float_shares <= 0:
        return {}
    try:
        adj_factor = _quote_adjustment_factor(state, now.strftime("%Y-%m-%d"))
        open_price, high, low, close = (float(quote[field]) * adj_factor
                                      for field in ("open", "high", "low", "last_price"))
    except (KeyError, TypeError, ValueError):
        return {}
    if not all(np.isfinite(value) and value > 0 for value in (adj_factor, open_price, high, low, close)) or high < low:
        return {}
    raw_volume = quote.get("pvolume", quote.get("volume"))
    if raw_volume is None or not np.isfinite(raw_volume) or float(raw_volume) < 0:
        return {}
    volume = float(raw_volume)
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
    result = {
        "concentration_total_score": float(concentration_total),
        "chip_peak_score": float(chip_peak_score),
        "turnover_estimate": float(turnover),
    }
    if all_factors:
        from 筹码结构因子 import build_chip_structure_factor_bundle
        index, columns = pd.DatetimeIndex([now.date()]), [state.htsc_code]
        frame = lambda value: pd.DataFrame([[value]],index=index,columns=columns)
        bundle = build_chip_structure_factor_bundle(H=frame(high),L=frame(low),C=frame(close),
            V=frame(volume),T=frame(turnover*100.),parallel=False,
            verified_cost_replay={"costs":cost_out[:,:,None],
                                  "absolute":np.array([[abs_conc]]),"relative":np.array([[rel_conc]])})
        for name in bundle["factor_name_map"].values():
            result[name] = float(bundle["factor_dfs"][name].iloc[0,0])
    return result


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

    def _minute_details(self, code, selected, quote, flags, chip, sell_volume, values, prior_hit, trading_day=None):
        """记录已有计算值；不为归档额外计算因子或改变发布判断。"""
        try:
            valid_quote = (all(math.isfinite(float(quote[field])) and float(quote[field]) > 0
                               for field in ("open","high","low","last_price"))
                           and float(quote["high"]) >= float(quote["low"]))
        except (KeyError, TypeError, ValueError):
            valid_quote = False
        if not valid_quote:
            return [(code,name,None,int(bool(values.get(name))),"missing_current_price",None,{}) for name in selected]
        state = self.states.get(code)
        if state is not None and not math.isfinite(_quote_adjustment_factor(state,trading_day)):
            return [(code,name,None,0,"missing_effective_adjustment",None,{}) for name in selected]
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
                components = {"adjusted_low": float(quote["low"]) * _quote_adjustment_factor(state),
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
                        elif state is not None and not bool(values.get(name)) and not np.isfinite(state.prior_super_strong_no_concentration).all():
                            status = "missing_prior_signal"
                else:
                    base = bool(flags.get("sell_base"))
                    components.update(sell_base=base, sell_volume_confirm=sell_volume if base else None)
                    if base and (state is None or len(state.volume_history) < 124):
                        status = "insufficient_history"
                    elif base and (not np.isfinite(state.volume_history[-124:]).all()
                                   or (state.volume_history[-124:] < 0).any()
                                   or quote.get("pvolume", quote.get("volume")) is None
                                   or not np.isfinite(quote.get("pvolume", quote.get("volume")))
                                   or quote.get("pvolume", quote.get("volume")) < 0):
                        status = "missing_volume_history"
                if flags.get("_invalid_history"):
                    status = "missing_price_history"
            records.append((code, name, engine_value if status == "evaluated" else None,
                            engine_value, status, score if status == "evaluated" else None, components))
        return records

    @classmethod
    def from_state_db(cls, state_db_path: str | Path, *, adjustment_mode: str = "live",
                      adjustment_data_root: str | Path = r"D:\database") -> "RealtimeFactorEngine":
        conn = _connect_sqlite(state_db_path, read_only=True)
        try:
            meta = dict(conn.execute("SELECT key, value FROM state_meta").fetchall())
        finally:
            conn.close()
        if meta.get("formula_version") != FACTOR_FORMULA_VERSION:
            raise ValueError("盘前状态与当前因子公式版本不一致，请先准备同版状态或执行有来源记录的迁移")
        states = load_runtime_states(state_db_path)
        # 每次真正启动当天引擎前认证；当日重启复用不可改写的证据。
        if adjustment_mode == "live":
            evidence = capture_live_adjustments(state_db_path,states,meta["trading_day"],data_root=adjustment_data_root)
        elif adjustment_mode == "historical_reconstruction":
            evidence = read_effective_adjustments(states,meta["trading_day"],data_root=adjustment_data_root)
            bind_effective_adjustments(states,evidence)
        else:
            raise ValueError("未知复权证据模式")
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
        engine.adjustment_evidence = evidence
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
                "concentration_total_score": float(chip_values.get("concentration_total_score", math.nan)),
                "chip_peak_score": float(chip_values.get("chip_peak_score", math.nan)),
                "turnover_estimate": float(turnover_estimate) if turnover_estimate is not None else math.nan,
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
                low = float(quote.get("low") or math.nan) * _quote_adjustment_factor(state, now.strftime("%Y-%m-%d"))
                for name in hong_selected:
                    threshold = self.hong_preparation["minima"][code][name]
                    value = bool(threshold is not None and math.isfinite(low) and low > 0 and low <= threshold)
                    signal_values[name] = value
                    snapshot_values[(code, name)] = float(value)
            # 资格检查属于信号本身；关闭分钟归档也不能把缺失值重新变成 0。
            details = self._minute_details(
                code, sorted(selected), quote, flags, chip_values, sell_volume.get(code), signal_values, prior_hit,
                now.strftime("%Y-%m-%d"))
            if any(record[4] in {"missing_current_price","missing_price_history","missing_effective_adjustment"} for record in details):
                snapshot_values[(code,"tdx_base")] = math.nan
            if any(record[4] == "missing_effective_adjustment" for record in details):
                for component in ("total_buy_base","sell_base","concentration_total_score","chip_peak_score","turnover_estimate"):
                    snapshot_values[(code,component)] = math.nan
            for _, name, valid_value, *_ in details:
                if valid_value is None:
                    snapshot_values[(code, name)] = math.nan
                    signal_values[name] = False
            if self.capture_minute_details:
                minute_details.extend(details)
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
