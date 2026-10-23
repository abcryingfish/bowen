#!/usr/bin/python3
# -*- coding: utf-8 -*-
from __future__ import annotations

import argparse
import importlib
import json
import re
import sqlite3
import sys
import time
import zlib
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd


CURRENT_DIR = Path(__file__).resolve().parent
ROOT_DIR = CURRENT_DIR.parents[1]
FACTOR_DIR = ROOT_DIR / "ZXW因子"
if str(CURRENT_DIR) not in sys.path:
    sys.path.append(str(CURRENT_DIR))
if str(ROOT_DIR) not in sys.path:
    sys.path.append(str(ROOT_DIR))
if str(FACTOR_DIR) not in sys.path:
    sys.path.append(str(FACTOR_DIR))

from realtime_factor_core import (  # noqa: E402
    CodeRuntimeState,
    ADJUSTMENT_READER_VERSION,
    RealtimeFactorEngine,
    default_chip_provider_factory,
    default_fast_signal_provider_factory,
    default_sell_volume_provider_factory,
    factor_state_db_path,
    load_runtime_states,
    save_runtime_states,
    save_hong_preparation,
)
def _load_zxw_module(filename: str):
    module_name = f"ZXW因子.{Path(filename).stem}"
    return importlib.import_module(module_name)


_zxw_kdj = _load_zxw_module("KDJ因子.py")
_zxw_macd = _load_zxw_module("MACD因子.py")
_zxw_ma = _load_zxw_module("均线因子.py")
_zxw_bottom = _load_zxw_module("抄底因子.py")
_zxw_chip = _load_zxw_module("筹码结构因子.py")
build_kdj_factor_bundle = _zxw_kdj.build_kdj_factor_bundle
build_d_class_factor_bundle = _zxw_macd.build_d_class_factor_bundle
build_ma_class_zxw_bundle = _zxw_ma.build_ma_class_zxw_bundle
build_bottom_fishing_factor_bundle = _zxw_bottom.build_bottom_fishing_factor_bundle
CHOUMA_AC = _zxw_chip.CHOUMA_AC
CHOUMA_MIN_D = _zxw_chip.CHOUMA_MIN_D
CHOUMA_USE_VOLUME = _zxw_chip.CHOUMA_USE_VOLUME
_COST_PERCENTILES = _zxw_chip._COST_PERCENTILES
build_chip_structure_factor_bundle = _zxw_chip.build_chip_structure_factor_bundle


def _compute_chouma_cost_series_with_state(*args, **kwargs):
    try:
        return _zxw_chip._compute_chouma_cost_series_with_state(*args, **kwargs)
    except ModuleNotFoundError as exc:
        if exc.name != "<dynamic>":
            raise
        dispatcher = _zxw_chip._compute_chouma_cost_series_numba_with_state
        dispatcher._cache.flush()
        return _zxw_chip._compute_chouma_cost_series_with_state(*args, **kwargs)


DEFAULT_DAILY_BAR_DIR = Path(r"D:\database\stock_basic_data_daily")
DEFAULT_EQUITY_DIR = Path(r"D:\database\qmt_turnover_data")
DEFAULT_ADJ_FACTOR_DIR = Path(r"D:\database\stock_adj_daily\adj_factor_daily")
DEFAULT_STATE_DB = Path(r"D:\database\realtime_factor_state\factor_state.sqlite")
HISTORY_DAYS = 1300


def _configure_utf8_console() -> None:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            reconfigure(encoding="utf-8", errors="replace")


def apply_backward_adjustment(daily: pd.DataFrame, factors: pd.DataFrame) -> pd.DataFrame:
    """按股票使用不晚于交易日的最近有效后复权因子。"""
    left = daily.copy()
    # 同一代码有上千条历史，仅对唯一值做字符串规范化，再批量映射。
    left["htsc_code"] = left["htsc_code"].astype(object, copy=False).map(
        {value: str(value).strip().upper() for value in left["htsc_code"].unique()}
    ).astype(object, copy=False)
    left["time"] = pd.to_datetime(left["time"]).dt.normalize().astype("datetime64[ns]")
    right = factors.copy()
    right["htsc_code"] = right["htsc_code"].astype(object, copy=False).map(
        {value: str(value).strip().upper() for value in right["htsc_code"].unique()}
    ).astype(object, copy=False)
    right["time"] = pd.to_datetime(right["time"]).dt.normalize().astype("datetime64[ns]")
    right["adj_factor"] = pd.to_numeric(right["adj_factor"], errors="coerce")
    right = right[np.isfinite(right["adj_factor"]) & (right["adj_factor"] > 0.0)].copy()
    right = right.rename(columns={"time": "adj_factor_date"})
    left = left.sort_values(["time", "htsc_code"]).reset_index(drop=True)
    right = right.sort_values(["adj_factor_date", "htsc_code"]).reset_index(drop=True)
    if right.empty:
        left["adj_factor"] = 1.0
        left["adj_factor_date"] = pd.NaT
    else:
        left = pd.merge_asof(
            left,
            right[["htsc_code", "adj_factor_date", "adj_factor"]],
            left_on="time",
            right_on="adj_factor_date",
            by="htsc_code",
            direction="backward",
        )
        left["adj_factor"] = pd.to_numeric(left["adj_factor"], errors="coerce").fillna(1.0)
    for column in ("open", "high", "low", "close"):
        if column in left.columns:
            left[column] = pd.to_numeric(left[column], errors="coerce") * left["adj_factor"]
    return left.sort_values(["htsc_code", "time"]).reset_index(drop=True)


def _quote_from_adjusted_row(row, day: pd.Timestamp) -> dict[str, object]:
    factor = float(getattr(row, "adj_factor", 1.0) or 1.0)
    if not np.isfinite(factor) or factor <= 0.0:
        factor = 1.0
    return {
        "htsc_code": str(row.htsc_code).upper(),
        "ts": f"{pd.Timestamp(day):%Y-%m-%d} 15:00:00",
        "last_price": float(row.close) / factor,
        "open": float(row.open) / factor,
        "high": float(row.high) / factor,
        "low": float(row.low) / factor,
        "volume": float(row.volume or 0.0),
        "pvolume": float(row.volume or 0.0),
    }


def append_history(dates: list[str], values: np.ndarray, day: str, value: float, *, limit: int = HISTORY_DAYS) -> tuple[list[str], np.ndarray]:
    next_dates = [*dates, str(day)][-int(limit):]
    next_values = np.append(np.asarray(values, dtype=np.float64), float(value))[-int(limit):]
    return next_dates, next_values


def state_latest_date(states: dict[str, CodeRuntimeState]) -> pd.Timestamp | None:
    dates = [pd.Timestamp(state.state_date).floor("D") for state in states.values() if str(state.state_date).strip()]
    return max(dates) if dates else None


def incremental_lookback_days(latest: pd.Timestamp, target_date: str) -> int:
    calendar_gap = max(0, (pd.Timestamp(target_date).floor("D") - pd.Timestamp(latest).floor("D")).days)
    return max(20, calendar_gap + 10)


def update_states_incremental(
    states: dict[str, CodeRuntimeState],
    daily: pd.DataFrame,
    equity: pd.DataFrame,
    *,
    history_days: int = HISTORY_DAYS,
) -> dict[str, CodeRuntimeState]:
    if daily.empty or not states:
        return states
    equity_work = equity.copy()
    equity_work["time"] = pd.to_datetime(equity_work["time"]).dt.normalize()
    equity_lookup = {(str(row.htsc_code).upper(), pd.Timestamp(row.time).floor("D")): row for row in equity_work.itertuples(index=False)}
    work = daily.copy()
    work["time"] = pd.to_datetime(work["time"]).dt.normalize()
    # 当前入口只保存最近四日强底状态；更早临时信号不会落盘也不会被使用。
    # 行情和筹码仍逐日连续续算；需要计算的日期保留原有完整报价集合。
    signal_days = set(work.sort_values("time").groupby("htsc_code").tail(4)["time"])
    for day, day_rows in work.sort_values(["time", "htsc_code"]).groupby("time", sort=True):
        print(f"[INCREMENTAL] {pd.Timestamp(day):%Y-%m-%d} rows={len(day_rows)}", flush=True)
        quotes = []
        rows_by_code = {}
        for row in day_rows.itertuples(index=False):
            code = str(row.htsc_code).upper()
            if code not in states:
                continue
            history = states[code].history_dates
            if history and pd.Timestamp(day) <= pd.Timestamp(history[-1]):
                continue
            rows_by_code[code] = row
            factor = float(getattr(row, "adj_factor", 1.0) or 1.0)
            states[code].last_adj_factor = factor
            factor_date = getattr(row, "adj_factor_date", pd.NaT)
            if pd.notna(factor_date):
                states[code].last_adj_factor_date = f"{pd.Timestamp(factor_date):%Y-%m-%d}"
            quotes.append(_quote_from_adjusted_row(row, pd.Timestamp(day)))
        if not quotes:
            continue
        values = {}
        if day in signal_days:
            engine = RealtimeFactorEngine(
                code_order=sorted(states),
                fast_signal_provider=default_fast_signal_provider_factory(states),
                chip_provider=default_chip_provider_factory(states),
                sell_volume_provider=default_sell_volume_provider_factory(states),
                states=states,
            )
            _, stats = engine.evaluate_round(quotes=quotes, now=datetime.combine(pd.Timestamp(day).date(), datetime.min.time()).replace(hour=15))
            values = dict(stats.get("snapshot_values", {}))
        for code, row in rows_by_code.items():
            state = states[code]
            day_text = f"{pd.Timestamp(day):%Y-%m-%d}"
            state.history_dates, state.open_history = append_history(state.history_dates, state.open_history, day_text, float(row.open), limit=history_days)
            _, state.high_history = append_history(state.history_dates[:-1], state.high_history, day_text, float(row.high), limit=history_days)
            _, state.low_history = append_history(state.history_dates[:-1], state.low_history, day_text, float(row.low), limit=history_days)
            _, state.close_history = append_history(state.history_dates[:-1], state.close_history, day_text, float(row.close), limit=history_days)
            _, state.volume_history = append_history([], state.volume_history, day_text, float(row.volume or 0.0), limit=124)
            eq_row = equity_lookup.get((code, pd.Timestamp(day).floor("D")))
            turnover_pct = float(getattr(eq_row, "turnover_rate", 0.0) or 0.0) if eq_row is not None else 0.0
            if eq_row is not None:
                raw_close = float(getattr(eq_row, "close", 0.0) or 0.0)
                market_value = float(getattr(eq_row, "floating_market_val", 0.0) or 0.0)
                if raw_close > 0.0 and market_value > 0.0:
                    state.float_shares = market_value / raw_close
            if state.chip.size and state.float_shares > 0:
                chip_state = {
                    "chip": state.chip, "base_low": state.chip_base_low, "n_bins": state.chip_n_bins,
                    "cum_high": state.cum_high, "cum_low": state.cum_low,
                    "abs_conc_tail": state.recent_abs_concentration,
                    "last_dt": pd.Timestamp(state.state_date),
                }
                _, next_chip, _ = _compute_chouma_cost_series_with_state(
                    np.asarray([float(row.high)]), np.asarray([float(row.low)]), np.asarray([float(row.close)]),
                    np.asarray([float(row.volume or 0.0)]), np.asarray([turnover_pct]), _COST_PERCENTILES,
                    pd.DatetimeIndex([pd.Timestamp(day)]), state=chip_state, min_d=CHOUMA_MIN_D, ac=CHOUMA_AC,
                    use_volume=CHOUMA_USE_VOLUME,
                )
                state.chip = np.asarray(next_chip["chip"], dtype=np.float64)
                state.chip_base_low = float(next_chip["base_low"])
                state.chip_n_bins = int(next_chip["n_bins"])
                state.cum_high = float(next_chip["cum_high"])
                state.cum_low = float(next_chip["cum_low"])
                state.recent_abs_concentration = np.asarray(next_chip["abs_conc_tail"], dtype=np.float64)
            tdx_today = float(values.get((code, "tdx_base"), 0.0) > 0.0 and values.get((code, "chip_peak_score"), 0.0) > 0.0)
            state.prior_super_strong_no_concentration = np.append(state.prior_super_strong_no_concentration, tdx_today)[-4:]
            state.last_adj_factor = float(getattr(row, "adj_factor", state.last_adj_factor) or state.last_adj_factor)
            factor_date = getattr(row, "adj_factor_date", pd.NaT)
            if pd.notna(factor_date):
                state.last_adj_factor_date = f"{pd.Timestamp(factor_date):%Y-%m-%d}"
            state.state_date = day_text
    return states


def _read_recent_daily(base_dir: Path, end_date: str, days: int) -> pd.DataFrame:
    pattern = (base_dir / "year=*" / "month=*" / "merged.parquet").as_posix()
    end_exclusive = (datetime.strptime(end_date, "%Y-%m-%d") + timedelta(days=1)).strftime("%Y-%m-%d")
    query = f"""
        WITH src AS (
            SELECT
                htsc_code,
                time,
                TRY_CAST(open AS DOUBLE) AS open,
                TRY_CAST(high AS DOUBLE) AS high,
                TRY_CAST(low AS DOUBLE) AS low,
                TRY_CAST(close AS DOUBLE) AS close,
                TRY_CAST(volume AS DOUBLE) AS volume
            FROM read_parquet('{pattern}', hive_partitioning=1, union_by_name=true)
            WHERE time < TIMESTAMP '{end_exclusive}'
        ),
        ranked AS (
            SELECT *, ROW_NUMBER() OVER (
                PARTITION BY htsc_code ORDER BY time DESC
            ) AS rn
            FROM src
        )
        SELECT
            htsc_code,
            CAST(time AS DATE) AS time,
            open,
            high,
            low,
            close,
            volume
        FROM ranked
        WHERE rn <= {int(days)}
        ORDER BY htsc_code, time
    """
    return duckdb.connect().execute(query).fetch_df()


def _read_recent_equity(base_dir: Path, end_date: str, days: int) -> pd.DataFrame:
    pattern = (base_dir / "year=*" / "month=*" / "merged.parquet").as_posix()
    end_exclusive = (datetime.strptime(end_date, "%Y-%m-%d") + timedelta(days=1)).strftime("%Y-%m-%d")
    query = f"""
        WITH src AS (
            SELECT
                htsc_code,
                time,
                TRY_CAST(turnover_rate AS DOUBLE) AS turnover_rate,
                TRY_CAST(floating_market_val AS DOUBLE) AS floating_market_val,
                TRY_CAST(close AS DOUBLE) AS close
            FROM read_parquet('{pattern}', hive_partitioning=1, union_by_name=true)
            WHERE time < TIMESTAMP '{end_exclusive}'
        ),
        ranked AS (
            SELECT *, ROW_NUMBER() OVER (
                PARTITION BY htsc_code ORDER BY time DESC
            ) AS rn
            FROM src
        )
        SELECT
            htsc_code,
            CAST(time AS DATE) AS time,
            turnover_rate,
            floating_market_val,
            close
        FROM ranked
        WHERE rn <= {int(days)}
        ORDER BY htsc_code, time
    """
    return duckdb.connect().execute(query).fetch_df()


def _read_recent_adj_factors(base_dir: Path, end_date: str, days: int,
                             *, daily: pd.DataFrame | None = None) -> pd.DataFrame:
    """一次批量读取实际日线范围及各股起点前的最近有效倍率。

    复权日表含自然日，不能按交易日根数截断。旧调用未传日线时读取
    截止日之前的完整倍率，避免静默回退到错误的乘数 1。
    """
    pattern = (base_dir / "year=*" / "month=*" / "merged.parquet").as_posix()
    if not base_dir.exists() or not list(base_dir.glob("year=*/month=*/merged.parquet")):
        return pd.DataFrame(columns=["htsc_code", "time", "adj_factor"])
    end_exclusive = pd.Timestamp(end_date).normalize() + pd.Timedelta(days=1)
    with duckdb.connect() as conn:
        if daily is None:
            result = conn.execute("""
                SELECT UPPER(TRIM(CAST(htsc_code AS VARCHAR))) AS htsc_code,
                       CAST(time AS DATE) AS time, TRY_CAST(adj_factor AS DOUBLE) AS adj_factor
                FROM read_parquet(?, hive_partitioning=true, union_by_name=true)
                WHERE time < ? AND isfinite(TRY_CAST(adj_factor AS DOUBLE))
                  AND TRY_CAST(adj_factor AS DOUBLE) > 0
                ORDER BY htsc_code, time
            """, [pattern, end_exclusive]).fetch_df()
        else:
            if daily.empty:
                return pd.DataFrame(columns=["htsc_code", "time", "adj_factor"])
            keys = daily[["htsc_code", "time"]].copy()
            keys["htsc_code"] = keys["htsc_code"].astype(object, copy=False).map(
                {value: str(value).strip().upper() for value in keys["htsc_code"].unique()}
            ).astype(object, copy=False)
            keys["time"] = pd.to_datetime(keys["time"]).dt.normalize()
            bounds = keys.groupby("htsc_code", as_index=False).agg(
                first_day=("time", "min"), last_day=("time", "max"))
            conn.register("requested_bounds", bounds)
            result = conn.execute("""
                WITH source AS MATERIALIZED (
                    SELECT UPPER(TRIM(CAST(a.htsc_code AS VARCHAR))) AS htsc_code,
                           CAST(a.time AS DATE) AS time,
                           TRY_CAST(a.adj_factor AS DOUBLE) AS adj_factor, b.first_day
                    FROM read_parquet(?, hive_partitioning=true, union_by_name=true) a
                    JOIN requested_bounds b
                      ON UPPER(TRIM(CAST(a.htsc_code AS VARCHAR))) = b.htsc_code
                    WHERE CAST(a.time AS DATE) <= b.last_day AND a.time < ?
                      AND isfinite(TRY_CAST(a.adj_factor AS DOUBLE))
                      AND TRY_CAST(a.adj_factor AS DOUBLE) > 0
                ), anchors AS (
                    SELECT htsc_code, MAX(time) AS time, ARG_MAX(adj_factor, time) AS adj_factor
                    FROM source WHERE time < first_day GROUP BY htsc_code
                )
                SELECT htsc_code, time, adj_factor FROM source WHERE time >= first_day
                UNION ALL
                SELECT htsc_code, time, adj_factor FROM anchors
                ORDER BY htsc_code, time
            """, [pattern, end_exclusive]).fetch_df()
    if result.duplicated(["htsc_code", "time"]).any():
        raise ValueError("复权输入存在重复主键，拒绝准备状态")
    return result


def _compute_prior_super_strong_no_concentration(
    group: pd.DataFrame,
    equity_group: pd.DataFrame,
) -> np.ndarray:
    if len(group) == 0:
        return np.zeros(4, dtype=np.float64)
    pivot = group.set_index("time")
    code = str(group["htsc_code"].iloc[0])
    idx = pd.Index(pivot.index.astype(str).tolist())
    O = pd.DataFrame({code: pivot["open"].to_numpy(dtype=float)}, index=idx)
    H = pd.DataFrame({code: pivot["high"].to_numpy(dtype=float)}, index=idx)
    L = pd.DataFrame({code: pivot["low"].to_numpy(dtype=float)}, index=idx)
    C = pd.DataFrame({code: pivot["close"].to_numpy(dtype=float)}, index=idx)
    mac = build_d_class_factor_bundle(O=O, H=H, L=L, C=C)["factor_dfs"]
    kdj = build_kdj_factor_bundle(O=O, H=H, L=L, C=C)["factor_dfs"]
    bottom = build_bottom_fishing_factor_bundle(O=O, H=H, L=L, C=C)["factor_dfs"]
    ma = build_ma_class_zxw_bundle(C=C)["factor_dfs"]
    V = pd.DataFrame({code: pivot["volume"].to_numpy(dtype=float)}, index=idx)
    turnover_by_date = equity_group.set_index("time")["turnover_rate"]
    T = pd.DataFrame(
        {code: [float(turnover_by_date.get(day, 0.0) or 0.0) for day in group["time"]]},
        index=idx,
    )
    chip = build_chip_structure_factor_bundle(H=H, L=L, C=C, V=V, T=T)["factor_dfs"]
    base = (
        (mac["mac_total"].astype(float) > 0.0)
        & (bottom["kline_bottom"].astype(float) > 0.0)
        & (ma["ma_class_zxw"].astype(float) > 0.0)
        & kdj["r_condition"].astype(bool)
        & (chip["chip_peak_score"].astype(float) > 0.0)
        & (C.notna().cumsum() >= 250)
    )
    return base.astype(float).iloc[-4:, 0].to_numpy(dtype=np.float64)


def compute_prior_states_wide(daily: pd.DataFrame, equity: pd.DataFrame) -> dict[str, np.ndarray]:
    """全市场一次计算最近四日强底非筹码条件。"""
    base = daily.sort_values(["time", "htsc_code"]).drop_duplicates(["time", "htsc_code"], keep="last")
    wide = base.set_index(["time", "htsc_code"])[["open", "high", "low", "close", "volume"]].unstack("htsc_code")
    O = wide["open"].ffill().astype(float)
    H = wide["high"].ffill().astype(float)
    L = wide["low"].ffill().astype(float)
    C = wide["close"].ffill().astype(float)
    mac = build_d_class_factor_bundle(O=O, H=H, L=L, C=C)["factor_dfs"]
    kdj = build_kdj_factor_bundle(O=O, H=H, L=L, C=C)["factor_dfs"]
    bottom = build_bottom_fishing_factor_bundle(O=O, H=H, L=L, C=C)["factor_dfs"]
    ma = build_ma_class_zxw_bundle(C=C)["factor_dfs"]
    signal = (
        (mac["mac_total"].astype(float) > 0.0)
        & (bottom["kline_bottom"].astype(float) > 0.0)
        & (ma["ma_class_zxw"].astype(float) > 0.0)
        & kdj["r_condition"].astype(bool)
        & (C.notna().cumsum() >= 250)
    ).astype(float)
    return {str(code): signal[code].iloc[-4:].to_numpy(dtype=np.float64) for code in signal.columns}


def _chip_peak_score_from_costs(costs: np.ndarray, close: np.ndarray) -> np.ndarray:
    def cost(percentile: int) -> np.ndarray:
        return np.asarray(costs[int(percentile) - 1], dtype=np.float64)

    c1, c10, c15, c20, c30, c33, c40, c50 = (cost(x) for x in (1, 10, 15, 20, 30, 33, 40, 50))
    c60, c70, c80, c85, c90, c99 = (cost(x) for x in (60, 70, 80, 85, 90, 99))
    single = (_zxw_chip._safe_divide((c85 - c15) * 200.0, c85 + c15) < 20.0) & (_zxw_chip._safe_divide((c85 - c15) * 100.0, c99 - c1) < 50.0)
    above = np.asarray(close, dtype=np.float64) >= c33 * 0.98
    bounds = [(c1, c10), (c10, c20), (c20, c30), (c30, c40), (c40, c50), (c50, c60), (c60, c70), (c70, c80), (c80, c90), (c90, c99)]
    slopes = [_zxw_chip._safe_divide(np.full_like(close, 10.0), hi - lo) for lo, hi in bounds]
    avg = _zxw_chip._safe_divide(np.full_like(close, 100.0), c99 - c1)
    avg = np.where(avg > 0, avg, np.nan)
    peaks = [(_zxw_chip._safe_divide(slopes[i], avg) > 1.5) & (_zxw_chip._safe_divide(slopes[i + 1], avg) < 0.67) for i in range(9)]
    peaks.append((_zxw_chip._safe_divide(slopes[9], avg) > 1.5) & (_zxw_chip._safe_divide(slopes[8], avg) < 0.67))
    peak_count = sum((item.astype(np.float64) for item in peaks), np.zeros_like(close, dtype=np.float64))
    double = (~single) & (peak_count == 2.0)
    multi = (~single) & (~double)
    score = np.zeros_like(close, dtype=np.float64)
    score[single & above] = 1.0
    score[(score == 0) & double & above] = 2.0
    score[(score == 0) & multi & above] = 3.0
    return score


def _build_chip_state(
    group: pd.DataFrame,
    equity_group: pd.DataFrame,
) -> tuple[np.ndarray, float, int, np.ndarray, float, float, np.ndarray]:
    eq = equity_group.set_index("time")["turnover_rate"]
    turnover = np.asarray([float(eq.get(day, 0.0) or 0.0) for day in group["time"]], dtype=np.float64)
    costs, state, _ = _compute_chouma_cost_series_with_state(
        group["high"].to_numpy(dtype=np.float64),
        group["low"].to_numpy(dtype=np.float64),
        group["close"].to_numpy(dtype=np.float64),
        group["volume"].to_numpy(dtype=np.float64),
        turnover,
        _COST_PERCENTILES,
        pd.DatetimeIndex(group["time"]),
        state=None,
        min_d=CHOUMA_MIN_D,
        ac=CHOUMA_AC,
        use_volume=CHOUMA_USE_VOLUME,
    )
    return (
        np.asarray(state["chip"], dtype=np.float64),
        float(state["base_low"]),
        int(state["n_bins"]),
        np.asarray(state["abs_conc_tail"], dtype=np.float64),
        float(state["cum_high"]),
        float(state["cum_low"]),
        _chip_peak_score_from_costs(costs, group["close"].to_numpy(dtype=np.float64))[-4:],
    )


def _float_shares_from_equity(equity_group: pd.DataFrame, daily_group: pd.DataFrame) -> float:
    merged = equity_group.merge(
        daily_group[["time", "close"]],
        on="time",
        how="left",
        suffixes=("_eq", "_daily"),
    )
    for row in reversed(list(merged.itertuples(index=False))):
        close = getattr(row, "close_eq", None)
        if close is None or not np.isfinite(close) or close <= 0:
            close = getattr(row, "close_daily", None)
        mv = getattr(row, "floating_market_val", None)
        if (mv is not None and close is not None and np.isfinite(mv)
                and np.isfinite(close) and mv > 0 and close > 0):
            return float(mv) / float(close)
    return 0.0


def build_states(daily: pd.DataFrame, equity: pd.DataFrame, state_date: str, prior_by_code: dict[str, np.ndarray] | None = None) -> list[CodeRuntimeState]:
    equity_by_code = {code: g.copy() for code, g in equity.groupby("htsc_code")}
    states: list[CodeRuntimeState] = []
    total = daily.htsc_code.nunique()
    started = time.perf_counter()
    for position, (code, group) in enumerate(daily.groupby("htsc_code"), 1):
        group = group.sort_values("time").copy()
        eq_group = equity_by_code.get(code, equity.iloc[:0].copy())
        eq_group = eq_group.sort_values("time").copy()
        factor_dates = group["adj_factor_date"].dropna() if "adj_factor_date" in group.columns else pd.Series(dtype="datetime64[ns]")
        float_shares = _float_shares_from_equity(eq_group, group)
        chip, base_low, n_bins = np.zeros(0, dtype=np.float64), 0.0, 0
        recent_abs, cum_high, cum_low = np.zeros(0, dtype=np.float64), np.nan, np.nan
        prior_tail = np.zeros(4, dtype=np.float64)
        if float_shares > 0 and not eq_group.empty:
            chip, base_low, n_bins, recent_abs, cum_high, cum_low, chip_peak_tail = _build_chip_state(group, eq_group)
            prior = (prior_by_code or {}).get(str(code))
            if prior is None:
                # 单只股票只使用真实交易行，避免其他股票的日期扩展新股历史。
                prior = (compute_prior_states_wide(group, eq_group)[str(code)] if len(group) >= 250
                         else np.zeros(min(4, len(group)), dtype=np.float64))
            count = min(4, len(group), len(prior), len(chip_peak_tail))
            if count:
                prior_tail[-count:] = ((np.asarray(prior)[-count:] > 0.0)
                                      & (chip_peak_tail[-count:] > 0.0)).astype(float)
        else:
            print(f"[DATA_ONLY] {code}: 保存真实行情，股本/换手输入不足，筹码状态待补", flush=True)
        states.append(
            CodeRuntimeState(
                htsc_code=str(code),
                state_date=pd.Timestamp(group["time"].iloc[-1]).strftime("%Y-%m-%d"),
                history_dates=[str(x)[:10] for x in group["time"].tolist()],
                open_history=group["open"].to_numpy(dtype=np.float64),
                high_history=group["high"].to_numpy(dtype=np.float64),
                low_history=group["low"].to_numpy(dtype=np.float64),
                close_history=group["close"].to_numpy(dtype=np.float64),
                volume_history=group["volume"].to_numpy(dtype=np.float64)[-124:],
                float_shares=float_shares,
                chip=chip,
                chip_base_low=base_low,
                chip_n_bins=n_bins,
                recent_abs_concentration=recent_abs,
                cum_high=cum_high,
                cum_low=cum_low,
                prior_super_strong_no_concentration=prior_tail,
                last_adj_factor=float(group["adj_factor"].iloc[-1]) if "adj_factor" in group.columns else 1.0,
                last_adj_factor_date=(
                    f"{pd.Timestamp(factor_dates.iloc[-1]):%Y-%m-%d}"
                    if not factor_dates.empty
                    else ""
                ),
            )
        )
        if total >= 100 and (position % 100 == 0 or position == total):
            elapsed = time.perf_counter() - started
            eta = elapsed / position * (total - position)
            print(f"[REBUILD_PROGRESS] {position}/{total} elapsed={elapsed:.1f}s eta={eta:.1f}s", flush=True)
    return states


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="盘前准备实时三因子状态缓存")
    parser.add_argument("--state-date", default=datetime.now().strftime("%Y-%m-%d"), help="状态截止日期，默认今天")
    parser.add_argument("--trading-day", default=datetime.now().strftime("%Y-%m-%d"), help="实盘交易日，默认今天")
    parser.add_argument("--daily-dir", default=str(DEFAULT_DAILY_BAR_DIR), help="日线 parquet 根目录")
    parser.add_argument("--equity-dir", default=str(DEFAULT_EQUITY_DIR), help="日 basic/换手率 parquet 根目录")
    parser.add_argument("--adj-factor-dir", default=str(DEFAULT_ADJ_FACTOR_DIR), help="后复权因子 parquet 根目录")
    parser.add_argument("--state-db", default=str(DEFAULT_STATE_DB), help="滚动状态 SQLite")
    parser.add_argument("--history-days", type=int, default=HISTORY_DAYS, help="每只股票读取历史天数")
    parser.add_argument("--repair-history-prices", action="store_true",
                        help="专项修复保留窗口内历史价格差异，仅重建受影响股票；保留缓存正价对应的源零价行")
    return parser.parse_args()


def _history_price_repair_input(state: CodeRuntimeState, group: pd.DataFrame) -> tuple[pd.DataFrame, bool, int]:
    """专项修复比较已有日期；源零价退化行保留既有完整正价 OHLC。"""
    columns = ["open", "high", "low", "close"]
    if (not state.history_dates or len(set(state.history_dates)) != len(state.history_dates)
            or any(len(getattr(state, f"{field}_history")) != len(state.history_dates) for field in columns)):
        return group, False, 0
    dates = group.time.dt.strftime("%Y-%m-%d")
    positions = pd.Index(state.history_dates).get_indexer(dates)
    matched = np.flatnonzero(positions >= 0)
    if not len(matched):
        return group, False, 0
    existing = np.column_stack([getattr(state, f"{field}_history") for field in columns])[positions[matched]]
    incoming = group.iloc[matched][columns].to_numpy(dtype=float)
    protect = ((incoming == 0).any(axis=1) & np.isfinite(existing).all(axis=1)
               & (existing > 0).all(axis=1))
    if protect.any():
        group = group.copy()
        group.iloc[matched[protect], [group.columns.get_loc(field) for field in columns]] = existing[protect]
        incoming[protect] = existing[protect]
    changed = not np.isclose(existing, incoming, rtol=1e-10, atol=1e-10, equal_nan=True).all()
    return group, changed, int(protect.sum())


def prepare_states(
    states: dict[str, CodeRuntimeState],
    daily: pd.DataFrame,
    equity: pd.DataFrame,
    *,
    target_date: str,
    history_days: int = HISTORY_DAYS,
    repair_history_prices: bool = False,
) -> dict[str, CodeRuntimeState]:
    """新股初始化、逐股续算；只重建历史缺行或结构损坏的股票。"""
    target = pd.Timestamp(target_date).normalize()
    if daily.empty:
        raise ValueError("盘前日线为空，保留现有缓存")
    if daily[["htsc_code", "time"]].isna().any().any() or daily.duplicated(["htsc_code", "time"]).any():
        raise ValueError("盘前日线存在空主键或重复键")
    if pd.to_datetime(daily.time).max() > target:
        raise ValueError("盘前输入包含目标日之后的行情")
    values = daily[["open", "high", "low", "close", "volume"]].to_numpy(dtype=float)
    if not np.isfinite(values).all() or (values < 0).any():
        raise ValueError("盘前行情包含非法价格或成交量，保留现有缓存")
    zero_prices = (values[:, :4] == 0).any(axis=1)
    if zero_prices.any():
        print(f"[SOURCE_ZERO_PRICE] rows={int(zero_prices.sum())} codes={daily.loc[zero_prices, 'htsc_code'].nunique()}；保留源记录，不合成价格", flush=True)
    for code, state in states.items():
        if pd.Timestamp(state.state_date) > target or (state.history_dates and pd.Timestamp(max(state.history_dates)) > target):
            raise ValueError(f"{code} 现有状态超前于 {target_date}，拒绝倒退缓存")
    groups = {str(code): g.sort_values("time") for code, g in daily.groupby("htsc_code")}
    if set(states) - set(groups):
        raise ValueError("本地行情缺少现有状态代码，拒绝缩减股票池")
    equity_groups = {str(code): g for code, g in equity.groupby("htsc_code")}
    rebuild = []
    incremental = []
    added = repaired = normalized = price_repaired = preserved_rows = 0
    for code, group in groups.items():
        state = states.get(code)
        price_changed = False
        if state is not None and repair_history_prices:
            group, price_changed, protected = _history_price_repair_input(state, group)
            groups[code] = group
            preserved_rows += protected
            if protected:
                print(f"[SOURCE_ZERO_PRESERVED] {code} rows={protected}；保留已有正价，不修订行情源", flush=True)
        dates = group.time.dt.strftime("%Y-%m-%d").tolist()
        needs_build = state is None
        if state is not None:
            history = state.history_dates
            needs_build = (not history or history != sorted(set(history))
                           or any(len(getattr(state, f"{field}_history")) != len(history)
                                  for field in ("open", "high", "low", "close")))
            if not needs_build:
                if history[-1] > dates[-1]:
                    raise ValueError(f"{code} 缓存真实历史晚于本地行情，拒绝倒退")
                overlap_start = max(history[0], dates[0])
                cached = [d for d in history if d >= overlap_start]
                source = [d for d in dates if overlap_start <= d <= history[-1]]
                needs_build = cached != source or history[-1] < dates[0]
                needs_build = needs_build or price_changed
                eq = equity_groups.get(code, equity.iloc[:0])
                if state.chip.size == 0 and _float_shares_from_equity(eq, group) > 0:
                    needs_build = True
                if not needs_build:
                    if state.state_date != history[-1]:
                        normalized += 1
                        state.state_date = history[-1]
                    pending = group[group.time > pd.Timestamp(history[-1])]
                    if not pending.empty:
                        incremental.append(pending)
        if needs_build:
            rebuild.append(group)
            added += state is None
            repaired += state is not None
            price_repaired += price_changed
    print(f"[PLAN] new={added} rebuild={repaired} date_corrected={normalized} incremental_codes={len(incremental)}", flush=True)
    if repair_history_prices:
        print(f"[PRICE_REPAIR] rebuild={price_repaired} preserved_zero_source_rows={preserved_rows}", flush=True)
    # 先续算已有股票，再加入截止目标日的新状态，避免旧日计算读取新状态。
    if incremental:
        pending = pd.concat(incremental, ignore_index=True)
        pending_equity = equity[equity.time >= pending.time.min()]
        update_states_incremental(states, pending, pending_equity,
                                  history_days=history_days)
    if rebuild:
        rebuild_daily = pd.concat(rebuild, ignore_index=True)
        built = build_states(rebuild_daily, equity[equity.htsc_code.isin(rebuild_daily.htsc_code.unique())], target_date)
        states.update({state.htsc_code: state for state in built})
    for code, group in groups.items():
        state = states[code]
        expected = group.time.dt.strftime("%Y-%m-%d").tolist()[-history_days:]
        actual = [d for d in state.history_dates if d >= expected[0]]
        if state.state_date != expected[-1] or actual != expected:
            raise ValueError(f"{code} 逐股历史日期验收失败，拒绝保存")
        if any(len(getattr(state, f"{field}_history")) != len(state.history_dates)
               for field in ("open", "high", "low", "close")):
            raise ValueError(f"{code} 行情数组与历史日期长度不一致")
        if repair_history_prices:
            _, different, _ = _history_price_repair_input(state, group)
            if different:
                raise ValueError(f"{code} 专项历史价格修复验收失败，拒绝保存")
    print(f"[VALIDATED] codes={len(states)} short_history={sum(len(s.history_dates) < 260 for s in states.values())}", flush=True)
    return states


def _stored_state_row(state: CodeRuntimeState) -> dict:
    """按现有 SQLite schema 比较持久化内容，不把运行时间当作状态变化。"""
    row = {
        "htsc_code": state.htsc_code,
        "state_date": state.state_date,
        "history_dates_json": json.dumps(state.history_dates, ensure_ascii=False, separators=(",", ":")),
        "float_shares": float(state.float_shares),
        "chip_base_low": float(state.chip_base_low),
        "chip_n_bins": int(state.chip_n_bins),
        "cum_high": float(state.cum_high) if np.isfinite(state.cum_high) else None,
        "cum_low": float(state.cum_low) if np.isfinite(state.cum_low) else None,
        "last_adj_factor": float(state.last_adj_factor),
        "last_adj_factor_date": str(state.last_adj_factor_date or ""),
    }
    for column, field in (
        ("open_blob", "open_history"), ("high_blob", "high_history"),
        ("low_blob", "low_history"), ("close_blob", "close_history"),
        ("volume_blob", "volume_history"), ("chip_blob", "chip"),
        ("recent_abs_concentration_blob", "recent_abs_concentration"),
        ("prior_super_strong_no_concentration_blob", "prior_super_strong_no_concentration"),
    ):
        row[column] = zlib.compress(np.ascontiguousarray(getattr(state, field), dtype=np.float64).tobytes())
    return row


def _check_sqlite(conn: sqlite3.Connection) -> None:
    if conn.execute("PRAGMA quick_check").fetchall() != [("ok",)]:
        raise ValueError("SQLite 完整性验收失败，保留全部备份")


def _state_db_matches(state_db: Path, states: dict[str, CodeRuntimeState],
                      trading_day: str, *, check_integrity: bool = False) -> bool:
    if not state_db.exists():
        return False
    with closing(sqlite3.connect(state_db.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
        if check_integrity:
            _check_sqlite(conn)
        meta = dict(conn.execute("SELECT key, value FROM state_meta"))
        expected_meta = {
            "schema_version": "2", "algorithm_version": "realtime_factor_v1",
            "trading_day": trading_day, "adjust_mode": "backward",
            "adjustment_reader_version": ADJUSTMENT_READER_VERSION,
            "state_date": max((s.state_date for s in states.values()), default=""),
            "code_count": str(len(states)),
        }
        if any(meta.get(key) != value for key, value in expected_meta.items()):
            return False
        conn.row_factory = sqlite3.Row
        count = 0
        # 逐行比较以限制峰值内存；同日补股、修复历史或筹码状态也能识别。
        for stored in conn.execute("SELECT * FROM code_state"):
            state = states.get(stored["htsc_code"])
            if state is None or dict(stored) != _stored_state_row(state):
                return False
            count += 1
        return count == len(states)


def _history_price_repair_required(state_db: Path) -> bool:
    """Detect state databases written before the date-range adjustment reader."""
    if not state_db.exists():
        return False
    with closing(sqlite3.connect(state_db.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
        meta = dict(conn.execute("SELECT key, value FROM state_meta"))
    return meta.get("adjustment_reader_version") != ADJUSTMENT_READER_VERSION


def _state_backups(state_db: Path) -> dict[str, list[Path]]:
    pattern = re.compile(re.escape(state_db.stem) + r"_before_(\d{8})_(\d{6})_(\d{6})\.sqlite")
    groups: dict[str, list[Path]] = {}
    for path in sorted(state_db.parent.glob(f"{state_db.stem}_before_*.sqlite")):
        match = pattern.fullmatch(path.name)
        if not match or path.is_symlink() or not path.is_file():
            continue
        try:
            datetime.strptime("".join(match.groups()), "%Y%m%d%H%M%S%f")
        except ValueError:
            continue
        groups.setdefault(match[1], []).append(path)
    return groups


def _daily_state_backup(state_db: Path, now: datetime) -> Path:
    existing = _state_backups(state_db).get(now.strftime("%Y%m%d"), [])
    if existing:
        backup = existing[0]
        with closing(sqlite3.connect(backup.as_uri() + "?mode=ro", uri=True)) as conn:
            _check_sqlite(conn)
        print(f"[BACKUP_REUSED] {backup}", flush=True)
        return backup
    backup = state_db.with_name(f"{state_db.stem}_before_{now:%Y%m%d_%H%M%S_%f}.sqlite")
    # 中断或备份失败时只留下 .partial，不能被下一轮误认作有效的当日备份。
    partial = backup.with_suffix(".sqlite.partial")
    with closing(sqlite3.connect(state_db.as_uri() + "?mode=ro", uri=True)) as source:
        with closing(sqlite3.connect(partial)) as destination:
            source.backup(destination)
            destination.execute("PRAGMA journal_mode=DELETE")
            _check_sqlite(destination)
    partial.rename(backup)
    print(f"[BACKUP] {backup}", flush=True)
    return backup


def _prune_state_backups(state_db: Path) -> None:
    groups = _state_backups(state_db)
    retained_days = set(sorted(groups)[-5:])
    # 先验证所有保留副本，再删除旧日期和同日后续副本。
    for day in retained_days:
        with closing(sqlite3.connect(groups[day][0].as_uri() + "?mode=ro", uri=True)) as conn:
            _check_sqlite(conn)
    for day, paths in groups.items():
        for path in (paths[1:] if day in retained_days else paths):
            try:
                # 仅操作严格匹配的备份库；让 SQLite 自己处理旧版 WAL/SHM。
                # 若有其他连接占用导致无法退出 WAL 模式，保留副本供下次重试。
                with closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True, timeout=0)) as conn:
                    mode = conn.execute("PRAGMA journal_mode=DELETE").fetchone()[0]
                    if mode.lower() != "delete":
                        raise sqlite3.OperationalError("备份仍处于 WAL 模式")
                path.unlink()
                print(f"[BACKUP_PRUNED] {path}", flush=True)
            except (OSError, sqlite3.Error) as exc:
                print(f"[BACKUP_PRUNE_DEFERRED] {path}: {exc}", flush=True)


def persist_prepared_states(state_db: Path, states: dict[str, CodeRuntimeState],
                            *, trading_day: str, now: datetime | None = None) -> int:
    state_db = state_db.resolve()
    if _state_db_matches(state_db, states, trading_day):
        print(f"[UNCHANGED] 状态及实盘使用日期均未变化，跳过写入和备份 codes={len(states)}", flush=True)
        return 0
    if state_db.exists():
        _daily_state_backup(state_db, now or datetime.now())
    saved = save_runtime_states(state_db, states.values(), trading_day=trading_day)
    if saved != len(states) or not _state_db_matches(state_db, states, trading_day, check_integrity=True):
        raise ValueError("盘前状态写后逐字段验收失败，保留全部备份")
    print(f"[SAVE_VALIDATED] codes={saved} trading_day={trading_day}", flush=True)
    _prune_state_backups(state_db)
    return saved


def main() -> None:
    _configure_utf8_console()
    args = parse_args()
    state_db = (Path(args.state_db) if str(args.state_db).strip() else DEFAULT_STATE_DB).resolve()
    if args.history_days < 1:
        raise ValueError("history-days 必须大于 0")
    states_by_code = load_runtime_states(state_db) if state_db.exists() else {}
    auto_repair = _history_price_repair_required(state_db)
    if auto_repair and not args.repair_history_prices:
        print("[REPAIR_REQUIRED] 状态库缺少当前复权读取版本标记，自动检查并修复保留窗口内历史价格", flush=True)
    print(f"[READ] daily={args.daily_dir}")
    daily = _read_recent_daily(Path(args.daily_dir), args.state_date, int(args.history_days))
    print(f"[READ] adj_factor={args.adj_factor_dir}")
    adj_factors = _read_recent_adj_factors(Path(args.adj_factor_dir), args.state_date,
                                          int(args.history_days), daily=daily)
    daily = apply_backward_adjustment(daily, adj_factors)
    print(f"[READ] equity={args.equity_dir}")
    equity = _read_recent_equity(Path(args.equity_dir), args.state_date, int(args.history_days))
    print(f"[BUILD] daily_rows={len(daily)} equity_rows={len(equity)}")
    states = prepare_states(states_by_code, daily, equity, target_date=args.state_date,
                            history_days=int(args.history_days),
                            repair_history_prices=(args.repair_history_prices or auto_repair))
    saved = persist_prepared_states(state_db, states, trading_day=args.trading_day)
    save_hong_preparation(state_db, states, trading_day=args.trading_day)
    print(f"[OK] saved_states={saved} db={state_db}")


if __name__ == "__main__":
    main()
