"""本模型独立的全市场 E/P 线性仓位；默认按用户指定的当日收盘口径。"""
from __future__ import annotations

import math
from pathlib import Path
from typing import Iterable

import duckdb
import pandas as pd

VALUATION_ROOT = Path("D:/database/qmt_company_data/table=factor_fundamental_valuation")
CALENDAR_ROOT = Path("D:/database/stock_basic_data_daily")
GRID_STEP = 0.02
DRIFT_THRESHOLD = 0.02


def linear_grid(ep: float) -> float:
    """返回原刻度50%—100%；2个百分点舍入，半格向上。"""
    ep = float(ep)
    if not math.isfinite(ep):
        raise ValueError("E/P缺失或非有限数，不能生成目标仓位")
    x = min(1.0, max(0.0, (ep - 0.04) / 0.04))
    return round(math.floor((0.50 + 0.50 * x) / GRID_STEP + 0.5 + 1e-10) * GRID_STEP, 2)


def aggregate_ep(con: duckdb.DuckDBPyConnection) -> pd.DataFrame:
    """v表须已按全市场沪深股票和日期筛选；亏损纳入，缺失利润不当零。"""
    duplicates, nulls = con.execute("""
        SELECT count(*)-count(DISTINCT (htsc_code,CAST(time AS DATE))),
               count(*) FILTER(WHERE htsc_code IS NULL OR time IS NULL) FROM v
    """).fetchone()
    if duplicates or nulls:
        raise ValueError(f"E/P估值源存在重复键或空主键：{duplicates}, {nulls}")
    return con.execute("""
        WITH clean AS (
            SELECT CAST(time AS DATE) AS signal_date, total_market_val AS cap,
                   net_profit_parent_ttm AS profit,
                   isfinite(total_market_val) AND total_market_val>0
                     AND isfinite(net_profit_parent_ttm) AS valid
            FROM v
        )
        SELECT signal_date, count(*) AS source_count,
               count(*) FILTER(WHERE valid) AS valid_count,
               count(*) FILTER(WHERE valid AND profit<0) AS loss_count,
               sum(cap) FILTER(WHERE valid) AS valid_market_cap,
               sum(profit) FILTER(WHERE valid) AS total_profit_ttm,
               sum(profit) FILTER(WHERE valid)/nullif(sum(cap) FILTER(WHERE valid),0) AS ep
        FROM clean GROUP BY signal_date ORDER BY signal_date
    """).fetchdf()


def align_schedule(ep_daily: pd.DataFrame, market_days: Iterable, execution_days: Iterable,
                   *, timing: str = "same_close") -> pd.DataFrame:
    """当日收盘，或供原引用方法核验的前一交易日；缺日失败，不前填。"""
    if timing not in {"same_close", "previous_close"}:
        raise ValueError("不支持的E/P信号时点")
    days = pd.DatetimeIndex(pd.to_datetime(list(market_days))).normalize().sort_values().unique()
    requested = pd.DatetimeIndex(pd.to_datetime(list(execution_days))).normalize().sort_values().unique()
    if not len(requested):
        raise ValueError("E/P仓位管理缺少回测交易日")
    source = ep_daily.copy()
    source["signal_date"] = pd.to_datetime(source["signal_date"]).dt.normalize()
    if source.signal_date.duplicated().any():
        raise ValueError("E/P日序列存在重复日期")
    source = source.set_index("signal_date")
    previous = {days[i]: days[i-1] for i in range(1, len(days))}
    rows = []
    for day in requested:
        if timing == "same_close":
            signal_day = day if day in days else None
        else:
            signal_day = previous.get(day)
        if signal_day is None or signal_day not in source.index:
            expected = str(signal_day.date()) if signal_day is not None else "行情日历缺少所需交易日"
            raise ValueError(f"{day.date()}缺少所需交易日E/P（{expected}）；请更新估值数据，不能沿用旧值")
        row = source.loc[signal_day].to_dict()
        target = linear_grid(row["ep"])
        rows.append({"execution_date": day, "signal_date": signal_day, **row,
                     "target_fraction": target, "target_exposure": 2.0 * target})
    return pd.DataFrame(rows)


def _partitions(root: Path, start: pd.Timestamp, end: pd.Timestamp) -> list[Path]:
    paths = []
    for month in pd.period_range(start, end, freq="M"):
        folder = root / f"year={month.year}"
        for name in (f"month={month.month:02d}", f"month={month.month}"):
            path = folder / name / "merged.parquet"
            if path.is_file() and path not in paths:
                paths.append(path)
    if not paths:
        raise ValueError(f"E/P数据目录没有所需日期分区：{root}")
    return paths


def load_ep_schedule(execution_days: Iterable, *, valuation_root=VALUATION_ROOT,
                     calendar_root=CALENDAR_ROOT) -> tuple[pd.DataFrame, dict]:
    requested = pd.DatetimeIndex(pd.to_datetime(list(execution_days))).normalize().sort_values().unique()
    if not len(requested):
        raise ValueError("回测没有交易日，无法读取E/P")
    start, end = requested[0] - pd.Timedelta(days=60), requested[-1]
    vfiles = _partitions(Path(valuation_root), start, end)
    cfiles = _partitions(Path(calendar_root), start, end)
    with duckdb.connect(config={"threads": 4}) as con:
        con.read_parquet([str(p) for p in vfiles], union_by_name=True, hive_partitioning=True).create_view("source")
        con.execute("""
            CREATE VIEW v AS SELECT * FROM source
            WHERE regexp_full_match(htsc_code, '((60|68)[0-9]{4}\\.SH|(00|30)[0-9]{4}\\.SZ)')
              AND CAST(time AS DATE)>=DATE '%s' AND CAST(time AS DATE)<=DATE '%s'
        """ % (start.date(), end.date()))
        future = con.execute("""
            SELECT count(*) FROM v WHERE income_announce_date>time OR capital_announce_date>time
        """).fetchone()[0]
        if future:
            raise ValueError(f"E/P估值源有{future}条公告日晚于行情日的记录")
        ep_daily = aggregate_ep(con)
        con.read_parquet([str(p) for p in cfiles], union_by_name=True, hive_partitioning=True).create_view("quotes")
        calendar = con.execute("""
            SELECT DISTINCT CAST(time AS DATE) AS day FROM quotes
            WHERE CAST(time AS DATE)>=? AND CAST(time AS DATE)<=? ORDER BY day
        """, [start.date(), end.date()]).fetchdf()["day"]
    schedule = align_schedule(ep_daily, calendar, requested)
    metadata = {
        "indicator": "whole_market_aggregate_ep_including_losses",
        "formula": "sum(net_profit_parent_ttm)/sum(total_market_val), same finite-profit positive-cap samples",
        "stock_scope": "全市场沪深A股本地估值样本；不随前端选股池变化",
        "valuation_root": str(Path(valuation_root)),
        "calendar_root": str(Path(calendar_root)),
        "first_signal_date": str(schedule.signal_date.min().date()),
        "last_signal_date": str(schedule.signal_date.max().date()),
        "execution_days": len(schedule),
        "grid_step": GRID_STEP,
        "drift_threshold_original_scale": DRIFT_THRESHOLD,
        "grid_tie_break": "half_up",
        "signal_timing": "same_day_close_cheat_on_close",
        "target_stock_value": "2 * target_fraction * post_cost_net_equity",
        "future_announcement_rows": int(future),
        "missing_signal_policy": "fail_closed_no_forward_fill",
        "limitations": "沿用本地财报历史；修订财报严格时点可得性、退市与停牌覆盖未保证",
        "source_partitions": [
            {"path": str(p), "size": p.stat().st_size, "mtime_ns": p.stat().st_mtime_ns} for p in vfiles
        ],
    }
    return schedule, metadata
