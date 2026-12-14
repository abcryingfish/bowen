# -*- coding: utf-8 -*-
"""使用统一后复权收盘价重建20日动量因子。"""

from __future__ import annotations

import argparse
import os
import uuid
import duckdb
import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
from pathlib import Path

import pandas as pd


MOMENTUM_BARS = 20
PROTECTED_THROUGH = pd.Timestamp("2026-04-30")
INPUT_CONTRACT = "strict_segments_per_stock_real_bars_v2_20261118"
ADJ_RAW_BASE_DIR = Path(r"D:\database\stock_adj_daily_raw")


MARKET_BASE_DIR = Path(r"D:\database\stock_basic_data_daily")
ADJ_FACTOR_DAILY_DIR = Path(r"D:\database\stock_adj_daily\adj_factor_daily")
WIDE_XDY_DIR = Path(r"D:\database\stock_adj_daily\wide_xdy")
FACTOR_ID = "stock_momentum_20d"
FACTOR_DISPLAY_NAME = "股票20日动量"
OUTPUT_DIR = Path(rf"D:\database\signal_daily\factor={FACTOR_ID}")


def _month_starts(start: pd.Timestamp, end: pd.Timestamp) -> list[pd.Timestamp]:
    cursor = pd.Timestamp(start.year, start.month, 1)
    result: list[pd.Timestamp] = []
    while cursor <= end:
        result.append(cursor)
        cursor += pd.offsets.MonthBegin(1)
    return result



def _load_adjusted_prices(start: pd.Timestamp, end: pd.Timestamp,
                          target_codes: list[str] | None = None) -> pd.DataFrame:
    """逐股读取目标区间及其之前N根真实K线；坏字段不删行。"""
    paths = sorted(MARKET_BASE_DIR.glob("year=*/month=*/merged.parquet"))
    segment_path = ADJ_FACTOR_DAILY_DIR.parent / "adj_factor_segments.parquet"
    raw_paths = sorted(ADJ_RAW_BASE_DIR.glob("year=*/month=*/merged.parquet"))
    if not paths or not segment_path.is_file() or not raw_paths:
        raise ValueError("短期动量缺少行情、复权分段或原始事件来源，不能回退为未复权价")
    watched = [*paths, segment_path, *raw_paths]
    before = {str(p): (p.stat().st_size, p.stat().st_mtime_ns) for p in watched}
    with duckdb.connect(config={"threads": 2, "memory_limit": "2GB"}) as conn:
        source_paths = [str(p) for p in paths]
        code_filter = "" if target_codes is None else " AND htsc_code IN (SELECT unnest(?))"
        parameters = [source_paths, start, end + pd.Timedelta(days=1)]
        if target_codes is not None:
            parameters.append(target_codes)
        parameters.extend([source_paths, start, MOMENTUM_BARS,
                           source_paths, start, end + pd.Timedelta(days=1)])
        market = conn.execute(f"""
            WITH candidates AS (
                SELECT DISTINCT htsc_code FROM read_parquet(?)
                WHERE time >= ? AND time < ? {code_filter}
            ), prior AS (
                SELECT s.htsc_code, CAST(s.time AS TIMESTAMP) AS time, s.close
                FROM read_parquet(?) s JOIN candidates c USING (htsc_code)
                WHERE s.time >= '2010-01-01' AND s.time < ?
                QUALIFY ROW_NUMBER() OVER (PARTITION BY s.htsc_code ORDER BY s.time DESC) <= ?
            ), current_rows AS (
                SELECT s.htsc_code, CAST(s.time AS TIMESTAMP) AS time, s.close
                FROM read_parquet(?) s JOIN candidates c USING (htsc_code)
                WHERE s.time >= ? AND s.time < ?
            )
            SELECT * FROM prior UNION ALL SELECT * FROM current_rows ORDER BY htsc_code,time
        """, parameters).df()
        events = conn.execute("""SELECT DISTINCT htsc_code, CAST(event_date AS DATE) AS event_date
            FROM read_parquet(?) WHERE event_date < ?""",
            [[str(p) for p in raw_paths], end]).df()
    if market.empty:
        return pd.DataFrame()
    if market[["htsc_code", "time"]].isna().any().any() or market.duplicated(["htsc_code", "time"]).any():
        raise ValueError("短期动量行情主键为空或重复")
    segments = pd.read_parquet(segment_path, columns=["htsc_code", "begin_date", "xdy"])
    segments["begin_date"] = pd.to_datetime(segments.begin_date, errors="coerce")
    if segments[["htsc_code", "begin_date"]].isna().any().any() or segments.duplicated(["htsc_code", "begin_date"]).any():
        raise ValueError("短期动量复权分段主键为空或重复")
    segments = segments.sort_values(["htsc_code", "begin_date"]).copy()
    xdy = pd.to_numeric(segments.xdy, errors="coerce")
    segments["xdy"] = xdy.where(np.isfinite(xdy) & xdy.gt(0))
    with np.errstate(over="ignore", invalid="ignore"):
        segments["factor"] = segments.groupby("htsc_code", sort=False).xdy.cumprod(skipna=False)
    events["begin_date"] = pd.to_datetime(events.event_date) + pd.Timedelta(days=1)
    missing = events.merge(segments[["htsc_code", "begin_date"]], on=["htsc_code", "begin_date"],
                           how="left", indicator=True)
    missing_since = missing[missing._merge.eq("left_only")].groupby("htsc_code").begin_date.min().to_dict()
    by_code = {code: group for code, group in segments.groupby("htsc_code", sort=False)}
    adjusted = np.full(len(market), np.nan)
    for code, group in market.groupby("htsc_code", sort=False):
        factors = np.ones(len(group))
        table = by_code.get(code)
        if table is not None:
            positions = pd.DatetimeIndex(table.begin_date).searchsorted(pd.DatetimeIndex(group.time), side="right") - 1
            covered = positions >= 0
            factors[covered] = table.factor.to_numpy(dtype=float)[positions[covered]]
        if code in missing_since:
            factors[group.time.ge(missing_since[code]).to_numpy()] = np.nan
        close = group.close.to_numpy(dtype=float)
        valid = np.isfinite(close) & (close > 0) & np.isfinite(factors) & (factors > 0)
        with np.errstate(over="ignore", invalid="ignore"):
            values = close * factors
        values[~valid | ~np.isfinite(values)] = np.nan
        adjusted[group.index.to_numpy()] = values
    if before != {str(p): (p.stat().st_size, p.stat().st_mtime_ns) for p in watched}:
        raise RuntimeError("短期动量计算期间输入改变，拒绝落盘")
    market["close"] = adjusted
    prices = market.pivot(index="time", columns="htsc_code", values="close").sort_index()
    # 明确区分“原始行不存在”与“原始行存在但价格/复权缺失”。
    observed = market.assign(_observed=True).pivot(index="time", columns="htsc_code", values="_observed")
    prices.attrs["observed_bars"] = observed.reindex(index=prices.index, columns=prices.columns).eq(True)
    prices.attrs["source_fingerprint"] = before
    return prices


def _compute_momentum(prices: pd.DataFrame, *, observed_bars: pd.DataFrame | None = None) -> pd.DataFrame:
    """按逐股实际K线移动N期；有行但坏字段保留位置，不以dropna压缩。"""
    if not prices.index.is_unique or not prices.columns.is_unique or not prices.index.is_monotonic_increasing:
        raise ValueError("短期动量价格日期需唯一有序，股票列需唯一")
    observed = observed_bars if observed_bars is not None else prices.attrs.get("observed_bars")
    if observed is None:
        if prices.isna().to_numpy().any():
            raise ValueError("含空值的价格必须提供真实K线掩码，不能凭NaN推断停牌")
        observed = pd.DataFrame(True, index=prices.index, columns=prices.columns)
    if not observed.index.equals(prices.index) or not observed.columns.equals(prices.columns):
        raise ValueError("真实K线掩码与价格日期/股票未对齐")
    if observed.isna().to_numpy().any() or not observed.isin([True, False]).to_numpy().all():
        raise ValueError("真实K线掩码必须完整且为布尔值")
    values = prices.to_numpy(dtype=float, copy=True)
    values[~np.isfinite(values) | (values <= 0)] = np.nan
    present = observed.to_numpy(dtype=bool)
    result = np.full(values.shape, np.nan)
    for column in range(values.shape[1]):
        positions = np.flatnonzero(present[:, column])
        if len(positions) <= MOMENTUM_BARS:
            continue
        with np.errstate(divide="ignore", invalid="ignore", over="ignore"):
            result[positions[MOMENTUM_BARS:], column] = (
                values[positions[MOMENTUM_BARS:], column] / values[positions[:-MOMENTUM_BARS], column] - 1.0
            )
    result[~np.isfinite(result)] = np.nan
    return pd.DataFrame(result, index=prices.index, columns=prices.columns)


def rebuild_factor(
    *,
    start_date: str | pd.Timestamp = "2010-01-01",
    end_date: str | pd.Timestamp = "2026-08-03",
    target_codes: list[str] | None = None,
) -> dict[str, object]:
    start = pd.Timestamp(start_date).floor("D")
    end = pd.Timestamp(end_date).floor("D")
    if start > end:
        raise ValueError("start_date 不能晚于 end_date")
    requested_start = start
    start = max(start, PROTECTED_THROUGH + pd.Timedelta(days=1))
    if start > end:
        return {"start_date": requested_start.date().isoformat(), "end_date": end.date().isoformat(),
                "rows": 0, "months": 0, "status": "protected_history_skipped", "input_contract": INPUT_CONTRACT}
    selected_codes = None if target_codes is None else {str(code).strip().upper() for code in target_codes}
    if selected_codes == set():
        return {"start_date": str(start.date()), "end_date": str(end.date()), "rows": 0, "months": 0,
                "status": "empty_scope", "input_contract": INPUT_CONTRACT}
    prices = _load_adjusted_prices(start, end, None if selected_codes is None else sorted(selected_codes))
    if prices.empty:
        return {"start_date": str(start.date()), "end_date": str(end.date()), "rows": 0, "months": 0,
                "status": "no_observed_bars", "input_contract": INPUT_CONTRACT}
    momentum = _compute_momentum(prices)
    observed = prices.attrs["observed_bars"]
    if selected_codes is not None:
        # 逐股计数互不影响；代码子集在读取和落盘两端均保持隔离。
        selected_codes &= set(momentum.columns)
        if not selected_codes:
            return {"start_date": str(start.date()), "end_date": str(end.date()), "rows": 0, "months": 0}
        momentum = momentum.loc[:, sorted(selected_codes)]
    fingerprint = prices.attrs["source_fingerprint"]
    output_dates = momentum.index[(momentum.index >= start) & (momentum.index <= end)]
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    written = 0
    for month in _month_starts(start, end):
        month_end = month + pd.offsets.MonthBegin(1)
        dates = output_dates[(output_dates >= month) & (output_dates < month_end)]
        if len(dates) == 0:
            continue
        month_values = momentum.loc[dates]
        # 有真实K线但算不出的值保留NULL；整日无K线不生成虚构记录。
        frame = pd.DataFrame({"time": np.repeat(dates.to_numpy(), len(month_values.columns)),
                              "htsc_code": np.tile(month_values.columns.to_numpy(), len(dates)),
                              "value": month_values.to_numpy().reshape(-1)})
        present = observed.loc[dates, month_values.columns].to_numpy(dtype=bool).reshape(-1)
        frame = frame.loc[present].copy()
        frame["htsc_code"] = frame["htsc_code"].astype(str).str.strip().str.upper()
        if frame.duplicated(["time", "htsc_code"]).any() or np.isinf(frame.value).any():
            raise ValueError("短期动量输出主键重复或存在无穷值")
        target = OUTPUT_DIR / f"year={month.year}" / f"month={month.month:02d}" / "merged.parquet"
        target.parent.mkdir(parents=True, exist_ok=True)
        schema = None
        if target.exists():
            old = pq.ParquetFile(target).read()
            schema = old.schema
            previous = old.to_pandas()
            # 局部修复保留请求区间外的值；区间内的新缺失必须覆盖旧数值。
            replace = previous.time.between(start, end)
            if selected_codes is not None:
                replace &= previous.htsc_code.isin(selected_codes)
            previous = previous.loc[~replace]
            frame = pd.concat([previous, frame], ignore_index=True).sort_values(["time", "htsc_code"])
        table = pa.Table.from_pandas(frame, schema=schema, preserve_index=False)
        temporary = target.with_name(f"merged.{uuid.uuid4().hex}.tmp")
        try:
            pq.write_table(table, temporary, compression="snappy")
            if not pq.ParquetFile(temporary).read().equals(table):
                raise ValueError("短期动量写后读回不一致")
            os.replace(temporary, target)
        finally:
            if temporary.exists():
                temporary.unlink()
        written += len(frame)
    if fingerprint != {p: (Path(p).stat().st_size, Path(p).stat().st_mtime_ns) for p in fingerprint}:
        raise RuntimeError("短期动量写入期间输入改变，需重新验收")
    return {"start_date": start.date().isoformat(), "end_date": end.date().isoformat(),
            "rows": written, "months": len(_month_starts(start, end)),
            "input_contract": INPUT_CONTRACT}


def main() -> None:
    parser = argparse.ArgumentParser(description="重建20日动量后复权因子")
    parser.add_argument("--start-date", default="2010-01-01")
    parser.add_argument("--end-date", default="2026-08-03")
    args = parser.parse_args()
    print(rebuild_factor(start_date=args.start_date, end_date=args.end_date), flush=True)


if __name__ == "__main__":
    main()
