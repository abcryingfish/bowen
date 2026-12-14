#!/usr/bin/python3
# -*- coding: utf-8 -*-
from __future__ import annotations

import argparse
import importlib
import hashlib
import json
import math
import os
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
    FACTOR_FORMULA_VERSION,
    RealtimeFactorEngine,
    default_chip_provider_factory,
    default_fast_signal_provider_factory,
    default_sell_volume_provider_factory,
    factor_state_db_path,
    load_runtime_states,
    save_runtime_states,
    preserve_close_preopen_seed,
    save_hong_preparation,
    _compute_selected_chip_outputs,
    read_effective_adjustments,
    bind_effective_adjustments,
    _accepted_close_replay,
    evaluate_close_price_scenarios,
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
CHIP_HISTORY_START = "2010-01-01"
CHIP_INPUT_CONTRACT = "first_complete_input_no_reset_20261116"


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
    # 已有但非法的倍率是缺失输入，不能丢弃后沿用旧倍率或填1。
    right.loc[~np.isfinite(right["adj_factor"]) | right["adj_factor"].le(0), "adj_factor"] = np.nan
    if right.duplicated(["htsc_code", "time"]).any():
        raise ValueError("复权输入存在重复主键")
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
        left["adj_factor"] = pd.to_numeric(left["adj_factor"], errors="coerce")
        left.loc[left["adj_factor_date"].isna(), "adj_factor"] = 1.0
    invalid_codes = set(factors.attrs.get("unverified_adjustment_codes", {}))
    if invalid_codes:
        left.loc[left.htsc_code.isin(invalid_codes), "adj_factor"] = np.nan
    for column in ("open", "high", "low", "close"):
        if column in left.columns:
            left["raw_" + column] = pd.to_numeric(left[column], errors="coerce")
            left[column] = left["raw_" + column] * left["adj_factor"]
    return left.sort_values(["htsc_code", "time"]).reset_index(drop=True)


def _quote_from_adjusted_row(row, day: pd.Timestamp) -> dict[str, object]:
    factor = float(getattr(row, "adj_factor", np.nan))
    if not np.isfinite(factor) or factor <= 0.0:
        factor = np.nan
    return {
        "htsc_code": str(row.htsc_code).upper(),
        "ts": f"{pd.Timestamp(day):%Y-%m-%d} 15:00:00",
        "last_price": float(getattr(row, "raw_close", float(row.close) / factor)),
        "open": float(getattr(row, "raw_open", float(row.open) / factor)),
        "high": float(getattr(row, "raw_high", float(row.high) / factor)),
        "low": float(getattr(row, "raw_low", float(row.low) / factor)),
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


def _continuity_close_inputs(day, states, reference_db):
    """续算当天使用盘中冻结输入；次日股本/修订价格不能倒灌当天筹码。"""
    day_text = f"{pd.Timestamp(day):%Y-%m-%d}"
    replay = _accepted_close_replay(day_text, reference_db)
    if replay:
        with closing(sqlite3.connect(Path(replay["preopen_state"]).as_uri()+"?mode=ro", uri=True)) as conn:
            prior = {code: (float(factor) if factor is not None else np.nan, float(shares))
                     for code, factor, shares in conn.execute(
                         "SELECT htsc_code,last_adj_factor,float_shares FROM code_state")}
        quotes = pd.read_parquet(replay["quotes"])
        if quotes.htsc_code.duplicated().any():
            raise ValueError("冻结收盘行情存在重复代码")
        quote_map = {str(row["htsc_code"]): row for row in quotes.to_dict("records")}
        return prior, quote_map
    path = Path(reference_db).with_name(f"quote_adjustment_{day_text}.json")
    if not path.is_file():
        raise ValueError(f"{day_text} 缺少真实盘中复权冻结证据，拒绝悄悄改变筹码续算口径")
    evidence = json.loads(path.read_text(encoding="utf-8"))
    records, errors = evidence.get("records", {}), evidence.get("errors", {})
    if (evidence.get("trading_day") != day_text
            or evidence.get("evidence") != "live_qmt_query"
            or set(records) & set(errors) or set(records) | set(errors) != set(states)):
        raise ValueError("筹码续算复权证据的日期、版本、来源或股票池不一致")
    if evidence.get("formula_version") != FACTOR_FORMULA_VERSION:
        old_version = "canonical_close_v5_live_seed_continuity_20261117"
        frozen_hash = "8c9430c273765ac9e0514c7043bd3a52bee17d2efa889f977ca64a1c49db2365"
        approved = {"000796.SZ", "000882.SZ", "002647.SZ"}
        if (day_text != "2026-11-18" or evidence.get("formula_version") != old_version
                or FACTOR_FORMULA_VERSION != "canonical_close_v6_real_bar_axis_20261118"
                or hashlib.sha256(path.read_bytes()).hexdigest() != frozen_hash or errors):
            raise ValueError("筹码续算复权证据版本不匹配，拒绝迁移")
        lineage = json.loads(Path(reference_db).with_suffix(".seed_lineage.json").read_text(encoding="utf-8"))
        replaced = {code for item in lineage.get("approved_state_replacements", [])
                    if item.get("status") == "approved_subset_replacement" for code in item.get("codes", [])}
        if not approved <= replaced or any(states[code].state_date != day_text for code in approved):
            raise ValueError("三只公告修正股票的已批准状态未就绪")
        current = read_effective_adjustments(states, day_text)
        changed = {code for code in states if (code not in records or code not in current["records"]
                   or records[code]["source_hash"] != current["records"][code]["source_hash"]
                   or not math.isclose(float(records[code]["factor"]),
                                       float(current["records"][code]["factor"]), rel_tol=1e-12, abs_tol=1e-12))}
        if changed != approved or current["errors"]:
            raise ValueError(f"18日冻结复权证据与当前来源差异超出已批准范围: {sorted(changed)[:20]}")
        print(f"[V6_MIGRATION] 18日冻结输入已核验；公告修正股票沿用已批准状态: {sorted(approved)}", flush=True)
    return {code: (float(records[code]["factor"]) if code in records else np.nan,
                   state.float_shares) for code, state in states.items()}, None


def update_states_incremental(
    states: dict[str, CodeRuntimeState],
    daily: pd.DataFrame,
    equity: pd.DataFrame,
    *,
    history_days: int = HISTORY_DAYS,
    close_reference_db: Path | None = None,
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
        close_inputs, frozen_quotes = (_continuity_close_inputs(day, states, close_reference_db)
                                      if close_reference_db is not None else ({}, None))
        chip_inputs = {}
        for row in day_rows.itertuples(index=False):
            code = str(row.htsc_code).upper()
            if code not in states:
                continue
            history = states[code].history_dates
            if history and pd.Timestamp(day) <= pd.Timestamp(history[-1]):
                continue
            rows_by_code[code] = row
            # 历史状态推进同样使用该行当日倍率；不得误用上一日的绑定版本。
            state = states[code]
            factor = float(getattr(row, "adj_factor", np.nan))
            quote = _quote_from_adjusted_row(row, pd.Timestamp(day))
            if close_reference_db is not None:
                if code not in close_inputs or (frozen_quotes is not None and code not in frozen_quotes):
                    raise ValueError(f"{code} {day:%Y-%m-%d} 缺少真实收盘输入")
                factor, shares = close_inputs[code]
                if shares != state.float_shares:
                    raise ValueError(f"{code} 筹码续算股本与真实盘前版本不同")
                if frozen_quotes is not None:
                    quote.update(frozen_quotes[code])
                volume = float(quote["pvolume"])
                turnover = volume / shares * 100.0 if np.isfinite(shares) and shares > 0 else np.nan
                prices = [float(quote[field]) * factor for field in ("open", "high", "low", "last_price")]
                chip_inputs[code] = (prices, volume, turnover)
            state.quote_adj_factor = factor if np.isfinite(factor) and factor > 0 else np.nan
            state.quote_adj_day = f"{pd.Timestamp(day):%Y-%m-%d}"
            state.quote_adj_source_hash = (
                "validated_historical_price_input" if np.isfinite(state.quote_adj_factor) else "")
            quotes.append(quote)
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
            turnover_pct = float(getattr(eq_row, "turnover_rate", np.nan)) if eq_row is not None else np.nan
            next_float_shares = state.float_shares
            if eq_row is not None:
                raw_close = float(getattr(eq_row, "close", np.nan))
                if not np.isfinite(raw_close) or raw_close <= 0:
                    raw_close = float(_quote_from_adjusted_row(row, pd.Timestamp(day))["last_price"])
                market_value = float(getattr(eq_row, "floating_market_val", np.nan))
                if np.isfinite(raw_close) and np.isfinite(market_value) and raw_close > 0.0 and market_value > 0.0:
                    next_float_shares = market_value / raw_close
            # 未初始化可以在首个完整输入日建立；失效种子携带原因，永不自动重置。
            chip_state = {
                "chip": state.chip, "base_low": state.chip_base_low, "n_bins": state.chip_n_bins,
                "cum_high": state.cum_high, "cum_low": state.cum_low,
                "abs_conc_tail": state.recent_abs_concentration,
                "last_dt": pd.Timestamp(state.state_date),
                "origin_date": state.chip_origin_date,
                "invalid_since": state.chip_invalid_since,
            }
            chip_prices, chip_volume, turnover_pct = chip_inputs.get(code, (
                [float(row.open), float(row.high), float(row.low), float(row.close)],
                float(row.volume or 0.0), turnover_pct))
            if not np.isfinite(chip_prices[0]) or chip_prices[0] <= 0:
                turnover_pct = np.nan
            _, next_chip, _ = _compute_chouma_cost_series_with_state(
                np.asarray([chip_prices[1]]), np.asarray([chip_prices[2]]), np.asarray([chip_prices[3]]),
                np.asarray([chip_volume]), np.asarray([turnover_pct]), _COST_PERCENTILES,
                pd.DatetimeIndex([pd.Timestamp(day)]), state=chip_state, min_d=CHOUMA_MIN_D, ac=CHOUMA_AC,
                use_volume=CHOUMA_USE_VOLUME,
            )
            state.chip = np.asarray(next_chip["chip"], dtype=np.float64)
            state.chip_base_low = float(next_chip["base_low"])
            state.chip_n_bins = int(next_chip["n_bins"])
            state.cum_high = float(next_chip["cum_high"])
            state.cum_low = float(next_chip["cum_low"])
            state.recent_abs_concentration = np.asarray(next_chip["abs_conc_tail"], dtype=np.float64)
            state.chip_origin_date = str(next_chip.get("origin_date") or "")
            state.chip_invalid_since = str(next_chip.get("invalid_since") or "")
            state.float_shares = next_float_shares
            base_value = values.get((code, "tdx_base"), np.nan)
            chip_value = values.get((code, "chip_peak_score"), np.nan)
            tdx_today = (0.0 if np.isfinite(base_value) and base_value == 0 else
                         float(chip_value > 0) if np.isfinite(base_value) and np.isfinite(chip_value) else np.nan)
            state.prior_super_strong_no_concentration = np.append(state.prior_super_strong_no_concentration, tdx_today)[-4:]
            state.last_adj_factor = float(getattr(row, "adj_factor", np.nan))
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
            WHERE time >= TIMESTAMP '{CHIP_HISTORY_START}' AND time < TIMESTAMP '{end_exclusive}'
              -- 公告核验的停牌占位不进入逐股真实K线排名；原始文件保留。
              AND NOT (htsc_code = '002062.SZ'
                       AND CAST(time AS DATE) >= DATE '2021-05-24'
                       AND CAST(time AS DATE) < DATE '2021-05-26')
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
            WHERE time >= TIMESTAMP '{CHIP_HISTORY_START}' AND time < TIMESTAMP '{end_exclusive}'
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
    # 与日频主生成器使用相同分段累乘源，避免日表缺日期时沿用过期倍率。
    segment_path = base_dir.parent / "adj_factor_segments.parquet"
    if base_dir.name == "adj_factor_daily" and segment_path.is_file():
        segments = pd.read_parquet(segment_path,columns=["htsc_code","begin_date","xdy"])
        segments["htsc_code"] = segments.htsc_code.astype(str).str.strip().str.upper()
        segments["begin_date"] = pd.to_datetime(segments.begin_date).dt.normalize()
        if segments.duplicated(["htsc_code","begin_date"]).any():
            raise ValueError("复权分段存在重复主键")
        if not (np.isfinite(segments.xdy) & segments.xdy.gt(0)).all():
            raise ValueError("复权分段存在非法乘数")
        segments = segments.sort_values(["htsc_code","begin_date"])
        segments["adj_factor"] = segments.groupby("htsc_code").xdy.cumprod()
        if not np.isfinite(segments.adj_factor).all():
            raise ValueError("复权分段累乘溢出")
        segments = segments[segments.begin_date.le(pd.Timestamp(end_date))]
        if daily is not None:
            segments = segments[segments.htsc_code.isin(daily.htsc_code)]
        codes = daily.htsc_code.unique() if daily is not None else segments.htsc_code.unique()
        evidence = read_effective_adjustments(codes,end_date,data_root=base_dir.parent.parent)
        result = segments.rename(columns={"begin_date":"time"})[["htsc_code","time","adj_factor"]].reset_index(drop=True)
        result.attrs["unverified_adjustment_codes"] = evidence["errors"]
        return result
    if base_dir.name == "adj_factor_daily":
        raise ValueError("缺少已核验复权分段来源，不能把所有股票当成无事件")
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
    code = str(group["htsc_code"].iloc[0])
    base = compute_prior_states_wide(group, equity_group)[code]
    chip_peak = _build_chip_state(group.sort_values("time"), equity_group)[6]
    result = ((base > 0) & (chip_peak > 0)).astype(float)
    result[~np.isfinite(base) | ((base > 0) & ~np.isfinite(chip_peak))] = np.nan
    return result


def compute_prior_states_wide(daily: pd.DataFrame, equity: pd.DataFrame, *,
                              reference_daily: pd.DataFrame | None = None) -> dict[str, np.ndarray]:
    """每个历史收盘独立用前1300根加当日；市场空格不充当真实交易日。"""
    target_codes = {str(code) for code in daily.htsc_code.unique()}
    reference_only = (reference_daily[~reference_daily.htsc_code.isin(target_codes)]
                      if reference_daily is not None else None)
    market = (daily if reference_only is None or reference_only.empty else
              pd.concat([reference_only, daily], ignore_index=True))
    calendar = pd.DatetimeIndex(sorted(pd.to_datetime(market.time).unique()))
    result, scenarios, keys = {}, [], []
    def flush():
        if not scenarios:
            return
        # V6逐股压紧真实K线；市场空日期不能改变前四日的递推依赖。
        inputs = []
        for length, positions, prices in scenarios:
            item = {"length": length, "positions": positions}
            item.update({key: prices[:, field] for field, key in enumerate("OHLC")})
            inputs.append(item)
        factors = evaluate_close_price_scenarios(inputs)
        mac, kdj, bottom, ma = (factors[key].to_numpy() for key in
                                ("mac_total", "r_condition", "kline_bottom", "ma_class_zxw"))
        values = ((mac > 0) & (kdj > 0) & (bottom > 0) & (ma > 0)).astype(float)
        for (code, slot), value in zip(keys, values):
            result[code][slot] = value
        scenarios.clear(); keys.clear()
    groups, requests = [], {}
    for code, group in market.groupby("htsc_code", sort=False):
        group = group.sort_values("time").reset_index(drop=True)
        positions = calendar.get_indexer(pd.DatetimeIndex(group.time))
        if (positions < 0).any() or (np.diff(positions) <= 0).any():
            raise ValueError(f"{code} 前四日状态输入日期不唯一或未排序")
        column = len(groups)
        groups.append((str(code), positions, group[["open","high","low","close"]].to_numpy(dtype=float),
                       group.adj_factor.to_numpy(dtype=float) if "adj_factor" in group else np.ones(len(group))))
        if str(code) not in target_codes:
            continue
        result[str(code)] = np.zeros(min(4, len(group)))
        for slot, row in enumerate(range(max(0, len(group)-4), len(group))):
            if row + 1 >= 250:
                requests.setdefault(int(positions[row]), []).append((column,slot,row))
    rows_by_day = np.full((len(calendar),len(groups)),-1,dtype=np.int32)
    for column, (_, positions, _, _) in enumerate(groups):
        rows_by_day[positions,column]=np.arange(len(positions))
    for day_index, wanted in sorted(requests.items()):
        # 所有场景必须属于同一天、同一参考轴，不能人为向前补齐不同历史日期。
        seen = np.zeros(len(calendar),dtype=bool)
        today = rows_by_day[day_index]
        for column in np.flatnonzero(today>=1):
            row = int(today[column])
            seen[groups[column][1][max(0,row-HISTORY_DAYS):row]]=True
        seen[day_index]=True
        axis = np.flatnonzero(seen)
        for column, slot, row in wanted:
            code, dates, values, factors = groups[column]
            first=max(0,row-HISTORY_DAYS)
            prices=values[first:row+1].copy()
            # daily已按各日生效倍率调整；当日不能再退回前日倍率。
            if (not np.isfinite(prices).all() or (prices<=0).any() or (prices[:,1]<prices[:,2]).any()):
                result[code][slot]=np.nan
                continue
            positions=np.searchsorted(axis,dates[first:row+1])
            scenarios.append((len(axis),positions,prices));keys.append((code,slot))
            if len(scenarios)>=200:flush()
        flush()
    return result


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
    score[~np.isfinite(costs).all(axis=0)] = np.nan
    return score


def _build_chip_state(
    group: pd.DataFrame,
    equity_group: pd.DataFrame,
) -> tuple[np.ndarray, float, int, np.ndarray, float, float, np.ndarray, str, str]:
    eq = equity_group.set_index("time")["turnover_rate"]
    turnover = eq.reindex(pd.DatetimeIndex(group["time"])).to_numpy(dtype=np.float64)
    group = group.reset_index(drop=True)
    open_values = group.open.to_numpy(dtype=float)
    turnover[~np.isfinite(open_values) | (open_values <= 0)] = np.nan
    start = max(0, len(group)-4)
    def advance(first, end, state):
        part = group.iloc[first:end]
        return _compute_chouma_cost_series_with_state(
            part.high.to_numpy(dtype=float), part.low.to_numpy(dtype=float), part.close.to_numpy(dtype=float),
            part.volume.to_numpy(dtype=float), turnover[first:end], _COST_PERCENTILES,
            pd.DatetimeIndex(part.time), state=state, min_d=CHOUMA_MIN_D, ac=CHOUMA_AC, use_volume=CHOUMA_USE_VOLUME)
    _, state, _ = advance(0, start, None)
    peak_tail = []
    for row in range(start, len(group)):
        previous = group.iloc[:row]
        shares = _float_shares_from_equity(equity_group[equity_group.time < group.time.iloc[row]], previous)
        fake = CodeRuntimeState(str(group.htsc_code.iloc[0]), "", [], *(np.zeros(0) for _ in range(5)),
            shares, chip=state["chip"], chip_base_low=state["base_low"], chip_n_bins=state["n_bins"],
            recent_abs_concentration=state["abs_conc_tail"], cum_high=state["cum_high"], cum_low=state["cum_low"],
            chip_origin_date=str(state.get("origin_date") or ""),chip_invalid_since=str(state.get("invalid_since") or ""),
            last_adj_factor=float(previous.adj_factor.iloc[-1]) if row and "adj_factor" in previous else 1.,
            quote_adj_factor=float(group.adj_factor.iloc[row]) if "adj_factor" in group else 1.,
            quote_adj_day=str(pd.Timestamp(group.time.iloc[row]).date()),
            quote_adj_source_hash="validated_historical_price_input")
        quote = _quote_from_adjusted_row(group.iloc[row], pd.Timestamp(group.time.iloc[row]))
        live = _compute_selected_chip_outputs(fake, quote, datetime.combine(pd.Timestamp(group.time.iloc[row]).date(), datetime.min.time()).replace(hour=15))
        peak_tail.append(float(live.get("chip_peak_score", np.nan)))
        _, state, _ = advance(row, row+1, state)
    return (
        np.asarray(state["chip"], dtype=np.float64),
        float(state["base_low"]),
        int(state["n_bins"]),
        np.asarray(state["abs_conc_tail"], dtype=np.float64),
        float(state["cum_high"]),
        float(state["cum_low"]),
        np.asarray(peak_tail, dtype=float),
        str(state.get("origin_date") or ""),
        str(state.get("invalid_since") or ""),
    )


def _float_shares_from_equity(equity_group: pd.DataFrame, daily_group: pd.DataFrame) -> float:
    prices = daily_group[["time", "close"]].copy()
    if "raw_close" in daily_group:
        prices["close"] = daily_group.raw_close.to_numpy(dtype=float)
    elif "adj_factor" in daily_group:
        prices["close"] = daily_group.close / daily_group.adj_factor
    merged = equity_group.merge(
        prices,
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
    if prior_by_code is None:
        prior_by_code = compute_prior_states_wide(daily, equity)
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
        (chip, base_low, n_bins, recent_abs, cum_high, cum_low, chip_peak_tail,
         chip_origin_date, chip_invalid_since) = _build_chip_state(group, eq_group)
        prior = (prior_by_code or {}).get(str(code))
        if prior is None:
            # 单只股票只使用真实交易行，避免其他股票的日期扩展新股历史。
            prior = (compute_prior_states_wide(group, eq_group)[str(code)] if len(group) >= 250
                     else np.zeros(min(4, len(group)), dtype=np.float64))
        count = min(4, len(group), len(prior), len(chip_peak_tail))
        if count:
            prior_tail[-count:] = ((np.asarray(prior)[-count:] > 0.0)
                                  & (chip_peak_tail[-count:] > 0.0)).astype(float)
            unknown = (~np.isfinite(np.asarray(prior)[-count:])
                       | ((np.asarray(prior)[-count:] > 0) & ~np.isfinite(chip_peak_tail[-count:])))
            prior_tail[-count:][unknown] = np.nan
        if not n_bins or float_shares <= 0:
            print(f"[DATA_ONLY] {code}: 保存真实行情，股本/换手输入不足，筹码状态待补", flush=True)
        # 筹码使用完整可用历史；盘中价格窗口仍严格限制为最多1300根。
        history_group = group.iloc[-HISTORY_DAYS:]
        states.append(
            CodeRuntimeState(
                htsc_code=str(code),
                state_date=pd.Timestamp(group["time"].iloc[-1]).strftime("%Y-%m-%d"),
                history_dates=[str(x)[:10] for x in history_group["time"].tolist()],
                open_history=history_group["open"].to_numpy(dtype=np.float64),
                high_history=history_group["high"].to_numpy(dtype=np.float64),
                low_history=history_group["low"].to_numpy(dtype=np.float64),
                close_history=history_group["close"].to_numpy(dtype=np.float64),
                volume_history=group["volume"].to_numpy(dtype=np.float64)[-124:],
                float_shares=float_shares,
                chip=chip,
                chip_base_low=base_low,
                chip_n_bins=n_bins,
                recent_abs_concentration=recent_abs,
                cum_high=cum_high,
                cum_low=cum_low,
                prior_super_strong_no_concentration=prior_tail,
                chip_origin_date=chip_origin_date,
                chip_invalid_since=chip_invalid_since,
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
    parser.add_argument("--inherit-live-state", default="",
                        help="经授权从已归档的真实盘前状态迁移筹码；仅限新建隔离库，保留来源指纹")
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
    full_history_inputs: bool = False,
    preserve_chip_lineage: bool = False,
    close_reference_db: Path | None = None,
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
    expected_dates_by_code = {}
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
        # 后面的读回验收使用同一份真实日期，避免再次格式化全部历史。
        expected_dates_by_code[code] = dates[-history_days:]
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
                if preserve_chip_lineage and needs_build:
                    raise ValueError(f"{code} 真实盘中筹码对应历史结构发生变化，拒绝自动重置种子")
                if preserve_chip_lineage and price_changed:
                    # 价格历史与筹码递推是两个状态。源修订只修正已保存的OHLC，
                    # 不把已获用户认可的盘中筹码/前四日强底替换为从头初始化结果。
                    prior = group.set_index(group.time.dt.strftime("%Y-%m-%d")).reindex(history)
                    if prior["time"].isna().any():
                        raise ValueError(f"{code} 价格修复缺少已保存日期，拒绝替换")
                    for field in ("open", "high", "low", "close"):
                        setattr(state, f"{field}_history", prior[field].to_numpy(dtype=float))
                    price_repaired += 1
                else:
                    needs_build = needs_build or price_changed
                eq = equity_groups.get(code, equity.iloc[:0])
                # 已认证全历史中的缺失不能仅因最近窗口完整就重新初始化。
                # 旧输入被补齐时，由 main 的源指纹检查触发完整历史重建。
                if full_history_inputs and not preserve_chip_lineage and state.chip.size == 0 and _float_shares_from_equity(eq, group) > 0:
                    needs_build = True
                if not needs_build:
                    if state.state_date != history[-1]:
                        normalized += 1
                        state.state_date = history[-1]
                    pending = group[group.time > pd.Timestamp(history[-1])]
                    if not pending.empty:
                        incremental.append(pending)
        if needs_build:
            if preserve_chip_lineage and state is not None:
                raise ValueError(f"{code} 继承状态结构不完整，拒绝静默重建真实筹码")
            rebuild.append(group)
            added += state is None
            repaired += state is not None
            price_repaired += price_changed
    print(f"[PLAN] new={added} rebuild={repaired} date_corrected={normalized} incremental_codes={len(incremental)}", flush=True)
    if repair_history_prices:
        print(f"[PRICE_REPAIR] changed_codes={price_repaired} preserve_chip_lineage={preserve_chip_lineage} preserved_zero_source_rows={preserved_rows}", flush=True)
    # 先续算已有股票，再加入截止目标日的新状态，避免旧日计算读取新状态。
    if incremental:
        pending = pd.concat(incremental, ignore_index=True)
        pending_equity = equity[equity.time >= pending.time.min()]
        update_states_incremental(states, pending, pending_equity,
                                  history_days=history_days,
                                  close_reference_db=close_reference_db)
    if rebuild:
        rebuild_daily = pd.concat(rebuild, ignore_index=True)
        rebuild_equity = equity[equity.htsc_code.isin(rebuild_daily.htsc_code.unique())]
        prior = compute_prior_states_wide(rebuild_daily, rebuild_equity, reference_daily=daily)
        built = build_states(rebuild_daily, rebuild_equity, target_date, prior_by_code=prior)
        states.update({state.htsc_code: state for state in built})
    for code, group in groups.items():
        state = states[code]
        expected = expected_dates_by_code[code]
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
        "last_adj_factor": float(state.last_adj_factor) if np.isfinite(state.last_adj_factor) else None,
        "last_adj_factor_date": str(state.last_adj_factor_date or ""),
        "chip_origin_date": str(state.chip_origin_date or ""),
        "chip_invalid_since": str(state.chip_invalid_since or ""),
        "quote_adj_factor": float(state.quote_adj_factor) if np.isfinite(state.quote_adj_factor) else None,
        "quote_adj_day": state.quote_adj_day,
        "quote_adj_source_hash": state.quote_adj_source_hash,
        "history_adj_source_hash": state.history_adj_source_hash,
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
            "schema_version": "6", "algorithm_version": "realtime_factor_v1",
            "trading_day": trading_day, "adjust_mode": "backward",
            "adjustment_reader_version": ADJUSTMENT_READER_VERSION,
            "formula_version": FACTOR_FORMULA_VERSION,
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
    return (meta.get("adjustment_reader_version") != ADJUSTMENT_READER_VERSION
            or meta.get("formula_version") != FACTOR_FORMULA_VERSION)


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


def _daily_state_backup(state_db: Path, now: datetime, *, immutable_seed: Path | None = None) -> Path:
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
    if immutable_seed is not None:
        # 两个入口引用同一份已校验、永不原地改写的旧状态，避免再复制整库。
        # 普通备份和交易日种子各自轮转目录项，不影响另一方保留。
        try:
            os.link(immutable_seed, backup)
        except OSError:
            pass  # 文件系统不支持硬链接时仍用原SQLite一致快照。
        else:
            print(f"[BACKUP_SEED_LINKED] {backup}", flush=True)
            return backup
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
        seed = None
        with closing(sqlite3.connect(state_db.as_uri() + "?mode=ro", uri=True)) as conn:
            previous_day = dict(conn.execute("SELECT key,value FROM state_meta")).get("trading_day", "")
        if previous_day and previous_day != trading_day:
            if previous_day > trading_day:
                raise ValueError("盘前实盘使用日不能倒退")
            seed = preserve_close_preopen_seed(state_db)
            print(f"[DAILY_SEED_PRESERVED] trading_day={previous_day} path={seed}", flush=True)
        _daily_state_backup(state_db, now or datetime.now(), immutable_seed=seed)
    saved = save_runtime_states(state_db, states.values(), trading_day=trading_day)
    if saved != len(states) or not _state_db_matches(state_db, states, trading_day, check_integrity=True):
        raise ValueError("盘前状态写后逐字段验收失败，保留全部备份")
    print(f"[SAVE_VALIDATED] codes={saved} trading_day={trading_day}", flush=True)
    _prune_state_backups(state_db)
    return saved


def _source_prefix_digest(path: Path, columns: list[str], cutoff: str) -> tuple[str, str]:
    frame = pd.read_parquet(path, columns=columns)
    if "time" not in frame and "begin_date" in frame:
        frame = frame.rename(columns={"begin_date":"time"})
    frame["time"] = pd.to_datetime(frame["time"]).astype("datetime64[ns]")
    last = str(frame["time"].max().date()) if len(frame) else ""
    frame = frame.loc[frame.time <= pd.Timestamp(cutoff)].sort_values(["htsc_code", "time"])
    digest = hashlib.sha256()
    digest.update("|".join(columns).encode("utf-8"))
    digest.update(pd.util.hash_pandas_object(frame, index=False).to_numpy(dtype="uint64").tobytes())
    return digest.hexdigest(), last


def inspect_source_revisions(sources, target_date: str, previous: dict) -> tuple[dict, bool]:
    """只读已变化月分区，区别追加新交易日与改写旧输入。"""
    if previous and previous.get("asof", "") > target_date:
        raise ValueError("源指纹晚于目标日期，拒绝倒退")
    old_files = previous.get("files", {})
    current = {}
    revised = bool(previous and previous.get("contract") != CHIP_INPUT_CONTRACT)
    for root, columns in sources:
        for path in ([root] if root.is_file() else sorted(root.glob("year=*/month=*/merged.parquet"))):
            key = str(path.resolve())
            stat = path.stat()
            signature = [stat.st_size, stat.st_mtime_ns]
            old = old_files.get(key)
            if (old and old["stat"] == signature
                    and old.get("max_time", "") <= old.get("cutoff", "")):
                current[key] = old
                continue
            if old:
                prefix, _ = _source_prefix_digest(path, columns, old["cutoff"])
                revised |= prefix != old["digest"]
            elif previous:
                # 新出现的旧月份不能作为正常增量跳过。
                date_column = "time" if "time" in columns else "begin_date"
                prior_frame = pd.read_parquet(path, columns=[date_column])
                revised |= bool((pd.to_datetime(prior_frame[date_column]) <= pd.Timestamp(previous["asof"])).any())
            digest, last = _source_prefix_digest(path, columns, target_date)
            if signature != [path.stat().st_size, path.stat().st_mtime_ns]:
                raise ValueError(f"读取期间输入变化: {path}")
            current[key] = {"stat": signature, "digest": digest, "cutoff": target_date, "max_time": last}
    if set(old_files) - set(current):
        raise ValueError("已有源分区被移除，停止盘前状态更新")
    return {"contract": CHIP_INPUT_CONTRACT, "asof": target_date, "files": current}, revised


def main() -> None:
    _configure_utf8_console()
    args = parse_args()
    state_db = (Path(args.state_db) if str(args.state_db).strip() else DEFAULT_STATE_DB).resolve()
    if args.history_days < 1:
        raise ValueError("history-days 必须大于 0")
    lineage_path = state_db.with_suffix(".seed_lineage.json")
    lineage = json.loads(lineage_path.read_text(encoding="utf-8")) if lineage_path.exists() else {}
    if args.inherit_live_state:
        if state_db.exists() or lineage:
            raise ValueError("真实筹码迁移仅允许写入全新的隔离状态库，拒绝覆盖或再次倒退继承")
        inherited = Path(args.inherit_live_state).resolve()
        with closing(sqlite3.connect(inherited.as_uri()+"?mode=ro", uri=True)) as conn:
            _check_sqlite(conn)
            inherited_meta = dict(conn.execute("SELECT key,value FROM state_meta"))
        if not inherited_meta.get("state_date") or inherited_meta["state_date"] > args.state_date:
            raise ValueError("继承状态水位无效或超前，拒绝倒退")
        digest = hashlib.sha256()
        with inherited.open("rb") as stream:
            for block in iter(lambda: stream.read(8*1024*1024), b""):
                digest.update(block)
        lineage = {"policy":"preserve_verified_live_seed_v1", "source":str(inherited),
                   "source_sha256":digest.hexdigest(), "source_meta":inherited_meta,
                   "migrated_at":datetime.now().isoformat(),
                   "note":"保留真实盘中种子与前四日状态；历史起点未知不伪造；新输入缺失仍使递推失效"}
        states_by_code = load_runtime_states(inherited)
    else:
        states_by_code = load_runtime_states(state_db) if state_db.exists() else {}
    preserve_lineage = lineage.get("policy") == "preserve_verified_live_seed_v1"
    if lineage and not preserve_lineage:
        raise ValueError("未知筹码状态延续策略，拒绝自动重建")
    source_manifest = state_db.with_suffix(".input_sources.json")
    previous_sources = json.loads(source_manifest.read_text(encoding="utf-8")) if source_manifest.exists() else {}
    source_inputs = [
        (Path(args.daily_dir), ["htsc_code", "time", "open", "high", "low", "close", "volume"]),
        (Path(args.equity_dir), ["htsc_code", "time", "turnover_rate", "floating_market_val", "close"]),
        (Path(args.adj_factor_dir), ["htsc_code", "time", "adj_factor"]),
    ]
    segment_path = Path(args.adj_factor_dir).parent / "adj_factor_segments.parquet"
    if Path(args.adj_factor_dir).name == "adj_factor_daily" and segment_path.is_file():
        source_inputs.append((segment_path,["htsc_code","begin_date","xdy"]))
    sources, revised = inspect_source_revisions(source_inputs, args.state_date, previous_sources)
    auto_repair = _history_price_repair_required(state_db)
    full_init = not states_by_code or ((not previous_sources or revised or auto_repair) and not preserve_lineage)
    if full_init:
        print(f"[FULL_CHIP_HISTORY] start={CHIP_HISTORY_START} revised_inputs={revised}", flush=True)
        states_by_code = {}
    # 局部补建的前四日也各需最多1300根前日行情，不能只读目标日尾部1300根。
    read_bars = 50000 if full_init else int(args.history_days) + 4
    repair_prices = args.repair_history_prices or auto_repair or (preserve_lineage and (revised or not previous_sources))
    if auto_repair and not args.repair_history_prices:
        print("[REPAIR_REQUIRED] 状态库缺少当前复权读取版本标记，自动检查并修复保留窗口内历史价格", flush=True)
    print(f"[READ] daily={args.daily_dir}")
    daily = _read_recent_daily(Path(args.daily_dir), args.state_date, read_bars)
    print(f"[READ] adj_factor={args.adj_factor_dir}")
    adj_factors = _read_recent_adj_factors(Path(args.adj_factor_dir), args.state_date,
                                          int(args.history_days), daily=daily)
    daily = apply_backward_adjustment(daily, adj_factors)
    print(f"[READ] equity={args.equity_dir}")
    equity = _read_recent_equity(Path(args.equity_dir), args.state_date, read_bars)
    print(f"[BUILD] daily_rows={len(daily)} equity_rows={len(equity)}")
    states = prepare_states(states_by_code, daily, equity, target_date=args.state_date,
                            history_days=int(args.history_days),
                            full_history_inputs=full_init,
                            repair_history_prices=repair_prices,
                            preserve_chip_lineage=preserve_lineage,
                            close_reference_db=(DEFAULT_STATE_DB if preserve_lineage else state_db if not full_init else None))
    adjustment_evidence = read_effective_adjustments(states,args.trading_day,
        data_root=Path(args.adj_factor_dir).parent.parent)
    bind_effective_adjustments(states,adjustment_evidence,history_verified=True)
    # 这是本地准备结果；真实启动时仍须认证当天QMT来源，不能冒充盘前实测。
    print(f"[EFFECTIVE_ADJUSTMENT] ready={len(adjustment_evidence['records'])} missing={len(adjustment_evidence['errors'])}",flush=True)
    for name, record in sources["files"].items():
        stat = Path(name).stat()
        if record["stat"] != [stat.st_size, stat.st_mtime_ns]:
            raise ValueError(f"状态计算期间源分区变化，拒绝保存: {name}")
    for name, expected in adjustment_evidence["source_files"].items():
        stat = Path(name).stat()
        if tuple(expected) != (stat.st_size, stat.st_mtime_ns):
            raise ValueError(f"状态计算期间当日复权来源变化，拒绝保存: {name}")
    final_source_files = {str(path.resolve()): [path.stat().st_size,path.stat().st_mtime_ns]
        for root, _columns in source_inputs
        for path in ([root] if root.is_file() else sorted(root.glob("year=*/month=*/merged.parquet")))}
    if final_source_files != {name:record["stat"] for name,record in sources["files"].items()}:
        raise ValueError("状态计算期间输入分区集合改变，拒绝保存")
    saved = persist_prepared_states(state_db, states, trading_day=args.trading_day)
    save_hong_preparation(state_db, states, trading_day=args.trading_day)
    temporary = source_manifest.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(sources, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(source_manifest)
    if preserve_lineage:
        lineage["last_prepared_state_date"] = args.state_date
        lineage["trading_day"] = args.trading_day
        lineage["formula_version"] = FACTOR_FORMULA_VERSION
        lineage["advance_policy"] = "frozen_close_ratio_and_prior_float_shares_v1"
        lineage_path.write_text(json.dumps(lineage, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[OK] saved_states={saved} db={state_db}")


if __name__ == "__main__":
    main()
