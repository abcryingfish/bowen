"""板块动量策略常用因子。

基于 ZXW 日线收盘价矩阵生成：
  - 120 日动量: 当前收盘价 / 120 个交易日前收盘价 - 1
  - 纯动量: 120 日动量 - 20 日动量
  - 收盘价高于 MA60: 收盘价 > 60 日简单移动平均
  - 60 日年化波动率: 60 日收益率样本标准差 * sqrt(252)
  - 板块波动率 ZScore: 20 日年化波动率相对自身 252 日历史的标准分
  - 板块 8 日涨跌幅 ZScore: 8 日对数涨跌幅相对自身 252 日历史的标准分
  - 板块 EWMA-RMS 移动强度 ZScore: 短期方向无关移动强度相对自身 252 日历史的标准分
"""
from __future__ import annotations

import hashlib
import os
import re
import tempfile
from typing import Any
from pathlib import Path

import numpy as np
import pandas as pd
import duckdb


BUNDLE_ID = "momentum_common"


def _calendar_lookback_days(required_bars: int) -> int:
    """将交易日窗口转换为保守的自然日回看长度。"""
    return (int(required_bars) * 3 + 1) // 2


_DEFAULT_LOOKBACK_DAYS = _calendar_lookback_days(240)
_SECTOR_VOLATILITY_WINDOW = 20
_SECTOR_VOLATILITY_ZSCORE_WINDOW = 252
_SECTOR_VOLATILITY_ZSCORE_MIN_PERIODS = 120
_SECTOR_VOLATILITY_ZSCORE_HISTORY_CALENDAR_DAYS = 420
_SECTOR_MOVE_WINDOW = 8
_SECTOR_EWMA_RMS_HALFLIFE = 5
_SECTOR_SHORT_ZSCORE_WINDOW = 252
_SECTOR_SHORT_ZSCORE_MIN_PERIODS = 120
_SECTOR_SHORT_HISTORY_CALENDAR_DAYS = 420
_INDUSTRY_PB_PERCENTILE_WINDOW_3Y = 756
_INDUSTRY_PB_PERCENTILE_WINDOW_5Y = 1260
# 主生成器按日历日回退查询起点；滚动分位仍分别使用 756/1260 个交易日。
# 1300/2000 个日历日用于覆盖节假日和停牌缺口，避免增量计算时窗口不足。
_INDUSTRY_PB_3Y_HISTORY_CALENDAR_DAYS = 1300
_INDUSTRY_PB_5Y_HISTORY_CALENDAR_DAYS = 2000
_DEFAULT_INDUSTRY_SNAPSHOT = Path(
    r"D:\database\sector_information\constituent_snapshots_eligible\analysis_date=2026-07-15\part-000.parquet"
)
_VALUATION_GLOB = (
    r"D:\database\qmt_company_data\table=factor_fundamental_valuation\year=*\month=*\merged.parquet"
)

# 行业聚合的持久化状态只保存日度原始聚合值，不保存最终滚动分位数。
# 这样后续仍可按原 3 年/5 年窗口重算，并支持审计和口径校验。
SECTOR_AGGREGATE_STATE_CACHE_PATH = Path(
    os.environ.get(
        "ZXW_SECTOR_AGGREGATE_STATE_PATH",
        r"D:\database\signal_daily\_state\sector_aggregate_latest_state.parquet",
    )
)
SECTOR_AGGREGATE_STATE_ALGORITHM_VERSION = "sector_aggregate_raw_v5_ttm_asof_20261118"
SECTOR_AGGREGATE_STATE_TAIL_DAYS = max(
    _INDUSTRY_PB_PERCENTILE_WINDOW_3Y,
    _INDUSTRY_PB_PERCENTILE_WINDOW_5Y,
) + 60
_SECTOR_AGGREGATE_VALUE_COLUMNS = (
    "pb_mcap",
    "pb_median",
    "profit_improvement_mcap",
    "profit_improvement_median",
)
_SECTOR_AGGREGATE_STATE_REQUIRED_COLUMNS = {
    "sector_code",
    "trade_date",
    "last_dt",
    "algorithm_version",
    "snapshot_date",
    "snapshot_hash",
    *_SECTOR_AGGREGATE_VALUE_COLUMNS,
}
_PENDING_SECTOR_AGGREGATE_STATES: dict[str, pd.DataFrame] = {}

FACTOR_LOOKBACK_DAYS: dict[str, int] = {
    "momentum_5d": _calendar_lookback_days(6),
    "momentum_20d": _calendar_lookback_days(21),
    "momentum_60d": _calendar_lookback_days(61),
    "momentum_120d": _calendar_lookback_days(121),
    "momentum_252d": _calendar_lookback_days(253),
    "pure_momentum": _calendar_lookback_days(121),
    "pure_momentum_60d": _calendar_lookback_days(61),
    "pure_momentum_252d": _calendar_lookback_days(253),
    "close_above_ma60": _calendar_lookback_days(60),
    "annual_vol_60d": _calendar_lookback_days(61),
    "sector_volatility_zscore_20d_252d": _SECTOR_VOLATILITY_ZSCORE_HISTORY_CALENDAR_DAYS,
    "sector_return_zscore_8d_252d": _SECTOR_SHORT_HISTORY_CALENDAR_DAYS,
    "sector_ewma_rms_zscore_252d": _SECTOR_SHORT_HISTORY_CALENDAR_DAYS,
    "industry_pb_percentile_3y_mcap": _INDUSTRY_PB_3Y_HISTORY_CALENDAR_DAYS,
    "industry_pb_percentile_3y_median": _INDUSTRY_PB_3Y_HISTORY_CALENDAR_DAYS,
    "industry_pb_percentile_mcap": _INDUSTRY_PB_5Y_HISTORY_CALENDAR_DAYS,
    "industry_pb_percentile_median": _INDUSTRY_PB_5Y_HISTORY_CALENDAR_DAYS,
    "industry_profit_yoy_mcap": 365,
    "industry_profit_yoy_median": 365,
}


def get_factor_catalog() -> dict[str, dict[str, str]]:
    """返回主脚本自动规划使用的因子目录，不触发数据读取。"""
    return {
        "factor_name_map": {
            "5日动量": "momentum_5d",
            "20日动量": "momentum_20d",
            "60日动量": "momentum_60d",
            "120日动量": "momentum_120d",
            "252日动量": "momentum_252d",
            "纯动量": "pure_momentum",
            "60日纯动量": "pure_momentum_60d",
            "252日纯动量": "pure_momentum_252d",
            "收盘价高于MA60": "close_above_ma60",
            "60日年化波动率": "annual_vol_60d",
            "板块20日波动率ZScore_252日": "sector_volatility_zscore_20d_252d",
            "板块8日涨跌幅ZScore_252日": "sector_return_zscore_8d_252d",
            "板块EWMA_RMS移动强度ZScore_252日": "sector_ewma_rms_zscore_252d",
            "板块PB历史分位_3年_整体法": "industry_pb_percentile_3y_mcap",
            "板块PB历史分位_3年_中位数": "industry_pb_percentile_3y_median",
            "板块PB历史分位_5年_整体法": "industry_pb_percentile_mcap",
            "板块PB历史分位_5年_中位数": "industry_pb_percentile_median",
            "行业净利润改善率_市值加权": "industry_profit_yoy_mcap",
            "行业净利润改善率_中位数": "industry_profit_yoy_median",
        }
    }


def _industry_event_start(start_date: pd.Timestamp, *, want_profit: bool) -> pd.Timestamp:
    """返回估值事件读取起点；利润需覆盖上年同期及公告延迟。"""
    start = pd.Timestamp(start_date).floor("D")
    return start - pd.Timedelta(days=550) if want_profit else start


def _income_available_at_sql(valuation_glob: str) -> tuple[str, bool]:
    """利润输入的可得下界；仅日期时，首个晚于公告日的真实观察日才能使用。

    可选的income_available_at须为已核验的北京时间可得时刻（兼顾披露与实际可得），
    同时有income_available_at_verified=True及非空income_available_at_source。
    updated_at、午夜日期或未经核验的任意时分秒不能冒充历史可得证据。
    所有日期仍由主生成器传入真实交易日，不在这里用工作日猜测休市日。
    """
    with duckdb.connect(database=":memory:") as con:
        names = set(con.execute(
            "DESCRIBE SELECT * FROM read_parquet(?, union_by_name=true)",
            [valuation_glob],
        ).df()["column_name"])
    # TTM的依赖报告可能晚于当前报告被更正；不能只看当前报告最初的公告日。
    announce_date = "CAST(v.income_announce_date AS DATE)"
    if "income_ttm_asof_date" in names:
        announce_date = f"GREATEST({announce_date}, CAST(v.income_ttm_asof_date AS DATE))"
    fallback = f"{announce_date} + INTERVAL '1 day'"
    required = {"income_available_at", "income_available_at_verified", "income_available_at_source"}
    has_verified_columns = required.issubset(names)
    if has_verified_columns:
        # 执行连接显式设为Asia/Shanghai；有时区值转为北京时间，无时区值按契约解释。
        verified_time = "timezone('Asia/Shanghai', TRY_CAST(v.income_available_at AS TIMESTAMPTZ))"
        available = (
            "CASE WHEN TRY_CAST(v.income_available_at_verified AS BOOLEAN) IS TRUE "
            "AND NULLIF(TRIM(CAST(v.income_available_at_source AS VARCHAR)), '') IS NOT NULL "
            f"AND {verified_time} >= {announce_date} "
            f"THEN {verified_time} ELSE {fallback} END"
        )
    else:
        available = fallback
    return f"GREATEST(CAST(v.time AS DATE), {available}) AS income_available_at", has_verified_columns


def _as_float_frame(value: pd.DataFrame, index: pd.Index, columns: pd.Index) -> pd.DataFrame:
    """对齐矩阵并统一为浮点型，保留原始 index/columns。"""
    return value.reindex(index=index, columns=columns).astype(float)


def _sector_snapshot_identity(snapshot: Path) -> tuple[pd.Timestamp | None, str]:
    """返回成分快照日期和内容哈希；同日文件被回补时可识别并失效缓存。"""
    match = re.search(r"analysis_date=(\d{4}-\d{2}-\d{2})", str(snapshot).replace("\\", "/"))
    snapshot_date = pd.Timestamp(match.group(1)).floor("D") if match else None
    try:
        digest = hashlib.sha256(snapshot.read_bytes()).hexdigest()
    except OSError:
        digest = ""
    return snapshot_date, digest


def _normalize_sector_aggregate_frame(
    frame: pd.DataFrame,
    *,
    snapshot: Path,
    add_state_metadata: bool,
    allow_partial: bool = False,
) -> pd.DataFrame:
    """标准化板块原始聚合表；状态文件和计算中间表共用此主键语义。"""
    required = {"sector_code", "trade_date"}
    if not allow_partial:
        required.update(_SECTOR_AGGREGATE_VALUE_COLUMNS)
    missing = required.difference(frame.columns)
    if missing:
        raise ValueError(f"板块聚合状态缺少列: {sorted(missing)}")
    source = frame.copy()
    for column in _SECTOR_AGGREGATE_VALUE_COLUMNS:
        if column not in source.columns:
            source[column] = np.nan
    result = source.loc[
        :, ["sector_code", "trade_date", *_SECTOR_AGGREGATE_VALUE_COLUMNS]
    ].copy()
    result["sector_code"] = result["sector_code"].astype(str).str.strip().str.upper()
    result["trade_date"] = pd.to_datetime(result["trade_date"], errors="coerce").dt.floor("D")
    result = result[
        result["sector_code"].ne("")
        & result["sector_code"].ne("NAN")
        & result["sector_code"].str.endswith(".THS")
        & result["trade_date"].notna()
    ]
    for column in _SECTOR_AGGREGATE_VALUE_COLUMNS:
        result[column] = pd.to_numeric(result[column], errors="coerce").astype(float)
    result = result.drop_duplicates(["sector_code", "trade_date"], keep="last")
    if add_state_metadata:
        snapshot_date, snapshot_hash = _sector_snapshot_identity(snapshot)
        result["last_dt"] = result["trade_date"]
        result["algorithm_version"] = SECTOR_AGGREGATE_STATE_ALGORITHM_VERSION
        result["snapshot_date"] = snapshot_date
        result["snapshot_hash"] = snapshot_hash
    return result.sort_values(["trade_date", "sector_code"]).reset_index(drop=True)


def _trim_sector_aggregate_state(frame: pd.DataFrame) -> pd.DataFrame:
    if frame.empty:
        return frame
    dates = pd.DatetimeIndex(frame["trade_date"].dropna().drop_duplicates()).sort_values()
    if len(dates) > SECTOR_AGGREGATE_STATE_TAIL_DAYS:
        keep_dates = set(dates[-SECTOR_AGGREGATE_STATE_TAIL_DAYS:])
        frame = frame[frame["trade_date"].isin(keep_dates)]
    return frame.sort_values(["trade_date", "sector_code"]).reset_index(drop=True)


def _merge_sector_state_frames(existing: pd.DataFrame, incoming: pd.DataFrame) -> pd.DataFrame:
    """按板块/日期合并状态；部分因子计算不会清空其他原始聚合列。"""
    if existing is None or existing.empty:
        return incoming.copy()
    if incoming is None or incoming.empty:
        return existing.copy()
    key_columns = ["sector_code", "trade_date"]
    left = existing.drop_duplicates(key_columns, keep="last").set_index(key_columns)
    right = incoming.drop_duplicates(key_columns, keep="last").set_index(key_columns)
    merged = left.reindex(left.index.union(right.index))
    for column in right.columns:
        if column not in merged.columns:
            merged[column] = np.nan
        merged[column] = right[column].combine_first(merged[column])
    return merged.reset_index()


def _load_sector_aggregate_state_with_status(
    path: str | Path = SECTOR_AGGREGATE_STATE_CACHE_PATH,
) -> tuple[pd.DataFrame, bool]:
    """读取并严格校验板块状态；异常状态按失效处理，不会被续算使用。"""
    cache_path = Path(path)
    if not cache_path.is_file():
        return pd.DataFrame(), False
    try:
        frame = pd.read_parquet(cache_path)
    except Exception:
        return pd.DataFrame(), False
    if not _SECTOR_AGGREGATE_STATE_REQUIRED_COLUMNS.issubset(frame.columns):
        return pd.DataFrame(), False
    try:
        metadata = frame.loc[
            :, ["sector_code", "trade_date", "last_dt", "algorithm_version", "snapshot_date", "snapshot_hash"]
        ].copy()
        metadata["sector_code"] = metadata["sector_code"].astype(str).str.strip().str.upper()
        metadata["trade_date"] = pd.to_datetime(metadata["trade_date"], errors="coerce").dt.floor("D")
        metadata = metadata.sort_values(["trade_date", "sector_code"]).reset_index(drop=True)
        normalized = _normalize_sector_aggregate_frame(
            frame,
            snapshot=Path(str(cache_path)),
            add_state_metadata=False,
        )
        if (
            normalized.empty
            or len(normalized) != len(frame)
            or frame.duplicated(["sector_code", "trade_date"]).any()
            or not normalized[["sector_code", "trade_date"]].equals(
                metadata[["sector_code", "trade_date"]]
            )
        ):
            return pd.DataFrame(), False
        algorithm = frame["algorithm_version"].astype(str).str.strip()
        if set(algorithm) != {SECTOR_AGGREGATE_STATE_ALGORITHM_VERSION}:
            return pd.DataFrame(), False
        normalized["last_dt"] = pd.to_datetime(metadata["last_dt"], errors="coerce").dt.floor("D").to_numpy()
        normalized["algorithm_version"] = metadata["algorithm_version"].astype(str).to_numpy()
        normalized["snapshot_date"] = pd.to_datetime(
            metadata["snapshot_date"], errors="coerce"
        ).dt.floor("D").to_numpy()
        normalized["snapshot_hash"] = metadata["snapshot_hash"].astype(str).to_numpy()
        if normalized["last_dt"].isna().any() or (normalized["last_dt"] != normalized["trade_date"]).any():
            return pd.DataFrame(), False
        if normalized["snapshot_date"].isna().any() or normalized["snapshot_hash"].eq("").any():
            return pd.DataFrame(), False
        return _trim_sector_aggregate_state(normalized), True
    except Exception:
        return pd.DataFrame(), False


def load_sector_aggregate_state(
    path: str | Path = SECTOR_AGGREGATE_STATE_CACHE_PATH,
) -> pd.DataFrame:
    """公开的只读状态加载接口；缓存缺失或失效时返回空表。"""
    frame, valid = _load_sector_aggregate_state_with_status(path)
    return frame if valid else pd.DataFrame()


def _sector_state_can_continue(
    state: pd.DataFrame,
    *,
    snapshot: Path,
) -> bool:
    if state.empty:
        return False
    current_date, current_hash = _sector_snapshot_identity(snapshot)
    if current_date is None or not current_hash:
        return False
    latest_date = pd.Timestamp(state["trade_date"].max()).floor("D")
    latest_rows = state[state["trade_date"] == latest_date]
    cached_dates = pd.to_datetime(latest_rows["snapshot_date"], errors="coerce").dropna()
    cached_hashes = latest_rows["snapshot_hash"].astype(str).str.strip()
    if cached_dates.empty or cached_hashes.empty:
        return False
    cached_date = pd.Timestamp(cached_dates.max()).floor("D")
    # 新交易日使用新快照是正常增量；同一分析日内容变化才必须重建。
    if cached_date > current_date:
        return False
    return not (cached_date == current_date and (cached_hashes != current_hash).any())


def queue_sector_aggregate_state(
    frame: pd.DataFrame,
    *,
    snapshot_path: str | Path | None = None,
    state_path: str | Path = SECTOR_AGGREGATE_STATE_CACHE_PATH,
) -> None:
    """暂存本次计算的原始聚合结果，待因子落盘和校验成功后提交。"""
    if not isinstance(frame, pd.DataFrame) or frame.empty:
        return
    snapshot = Path(snapshot_path) if snapshot_path is not None else _latest_snapshot_path()
    try:
        normalized = _normalize_sector_aggregate_frame(
            frame,
            snapshot=snapshot,
            add_state_metadata=True,
            allow_partial=True,
        )
    except Exception as exc:
        print(f"[WARN] 板块聚合状态暂存失败，跳过缓存写入: {exc}")
        return
    key = str(Path(state_path).resolve())
    previous = _PENDING_SECTOR_AGGREGATE_STATES.get(key)
    if previous is not None and not previous.empty:
        normalized = _merge_sector_state_frames(previous, normalized)
    _PENDING_SECTOR_AGGREGATE_STATES[key] = _trim_sector_aggregate_state(normalized)


def discard_pending_sector_aggregate_state(
    state_path: str | Path = SECTOR_AGGREGATE_STATE_CACHE_PATH,
) -> None:
    _PENDING_SECTOR_AGGREGATE_STATES.pop(str(Path(state_path).resolve()), None)


def commit_sector_aggregate_state(
    state_path: str | Path = SECTOR_AGGREGATE_STATE_CACHE_PATH,
) -> Path:
    """原子提交板块状态；失败时保留旧 latest 文件。"""
    cache_path = Path(state_path)
    key = str(cache_path.resolve())
    pending = _PENDING_SECTOR_AGGREGATE_STATES.get(key)
    if pending is None or pending.empty:
        return cache_path
    existing, valid = _load_sector_aggregate_state_with_status(cache_path)
    merged = _merge_sector_state_frames(existing if valid else pd.DataFrame(), pending)
    merged = _trim_sector_aggregate_state(merged)
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{cache_path.stem}.", suffix=".tmp.parquet", dir=cache_path.parent
    )
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        merged.to_parquet(tmp_path, index=False)
        os.replace(tmp_path, cache_path)
        _PENDING_SECTOR_AGGREGATE_STATES.pop(key, None)
        print(
            f"[sector_aggregate.state_cache_save_done] rows={len(merged)} "
            f"last_dt={pd.Timestamp(merged['last_dt'].max()).date()} file={cache_path}"
        )
    finally:
        tmp_path.unlink(missing_ok=True)
    return cache_path


def _build_sector_factor_outputs(
    aggregated: pd.DataFrame,
    *,
    index: pd.DatetimeIndex,
    requested_factors: set[str],
) -> dict[str, object]:
    """从原始板块日度聚合表生成与历史实现一致的因子矩阵。"""
    if not isinstance(aggregated, pd.DataFrame) or aggregated.empty:
        return {"factor_dfs": {}, "factor_name_map": {}, "aggregate_frame": pd.DataFrame()}
    normalized = aggregated.copy()
    normalized["trade_date"] = pd.to_datetime(normalized["trade_date"], errors="coerce").dt.floor("D")
    normalized = normalized.dropna(subset=["trade_date"])
    normalized = normalized.drop_duplicates(["sector_code", "trade_date"], keep="last")
    normalized = normalized.set_index("trade_date")

    def _pivot(column: str) -> pd.DataFrame:
        return normalized.pivot(columns="sector_code", values=column).sort_index()

    def _rolling_percentile(frame: pd.DataFrame, window: int) -> pd.DataFrame:
        return frame.rolling(window, min_periods=window).rank(pct=True).reindex(index=index)

    factor_dfs: dict[str, pd.DataFrame] = {}
    if "industry_pb_percentile_3y_mcap" in requested_factors or "industry_pb_percentile_mcap" in requested_factors:
        pb_mcap = _pivot("pb_mcap")
        if "industry_pb_percentile_3y_mcap" in requested_factors:
            factor_dfs["industry_pb_percentile_3y_mcap"] = _rolling_percentile(
                pb_mcap, _INDUSTRY_PB_PERCENTILE_WINDOW_3Y
            )
        if "industry_pb_percentile_mcap" in requested_factors:
            factor_dfs["industry_pb_percentile_mcap"] = _rolling_percentile(
                pb_mcap, _INDUSTRY_PB_PERCENTILE_WINDOW_5Y
            )
    if "industry_pb_percentile_3y_median" in requested_factors or "industry_pb_percentile_median" in requested_factors:
        pb_median = _pivot("pb_median")
        if "industry_pb_percentile_3y_median" in requested_factors:
            factor_dfs["industry_pb_percentile_3y_median"] = _rolling_percentile(
                pb_median, _INDUSTRY_PB_PERCENTILE_WINDOW_3Y
            )
        if "industry_pb_percentile_median" in requested_factors:
            factor_dfs["industry_pb_percentile_median"] = _rolling_percentile(
                pb_median, _INDUSTRY_PB_PERCENTILE_WINDOW_5Y
            )
    if "industry_profit_yoy_mcap" in requested_factors:
        factor_dfs["industry_profit_yoy_mcap"] = _pivot("profit_improvement_mcap").reindex(index=index)
    if "industry_profit_yoy_median" in requested_factors:
        factor_dfs["industry_profit_yoy_median"] = _pivot("profit_improvement_median").reindex(index=index)
    full_name_map = get_factor_catalog()["factor_name_map"]
    return {
        "factor_dfs": factor_dfs,
        "factor_name_map": {ch: eng for ch, eng in full_name_map.items() if eng in factor_dfs},
        "aggregate_frame": normalized.reset_index(),
    }


def _build_industry_factor_bundle_chunked(
    *,
    index: pd.DatetimeIndex,
    requested_codes: set[str],
    snapshot: Path,
    valuation_glob: str,
    requested_factors: set[str],
    valuation_start_override: pd.Timestamp | None = None,
    income_timing_sql: str | None = None,
) -> dict[str, object]:
    """按年度准备逐股观测，再逐日有序聚合，限制排序聚合同时持有的分组数量。"""
    want_pb_mcap = bool(requested_factors & {"industry_pb_percentile_3y_mcap", "industry_pb_percentile_mcap"})
    want_pb_median = bool(requested_factors & {"industry_pb_percentile_3y_median", "industry_pb_percentile_median"})
    want_profit_mcap = "industry_profit_yoy_mcap" in requested_factors
    want_profit_median = "industry_profit_yoy_median" in requested_factors
    want_profit = want_profit_mcap or want_profit_median

    members = pd.read_parquet(snapshot, columns=["sector_code", "stock_code", "eligible"])
    members["sector_code"] = members["sector_code"].astype(str).str.strip().str.upper()
    members["stock_code"] = members["stock_code"].astype(str).str.strip().str.upper()
    members = members[
        members["eligible"].fillna(False).astype(bool)
        & members["stock_code"].isin(requested_codes)
        & members["sector_code"].str.endswith(".THS")
    ][["sector_code", "stock_code"]].drop_duplicates()
    if members.empty:
        return {"factor_dfs": {}, "factor_name_map": {}, "aggregate_frame": pd.DataFrame()}

    valuation_columns = [
        "UPPER(TRIM(CAST(v.htsc_code AS VARCHAR))) AS stock_code",
        "CAST(v.time AS DATE) AS trade_date",
    ]
    if want_pb_mcap or want_pb_median:
        valuation_columns.append("TRY_CAST(v.pb AS DOUBLE) AS pb")
    if want_pb_mcap or want_profit_mcap:
        valuation_columns.append("TRY_CAST(v.total_market_val AS DOUBLE) AS market_cap")
    if want_profit:
        valuation_columns.extend([
            "CAST(v.income_report_date AS DATE) AS report_date",
            "TRY_CAST(v.net_profit_parent_ttm AS DOUBLE) AS profit_ttm",
            income_timing_sql or _income_available_at_sql(valuation_glob)[0],
        ])
    daily_columns = ["md.trade_date", "md.stock_code"]
    if want_pb_mcap or want_pb_median:
        daily_columns.append("v.pb")
    if want_pb_mcap:
        daily_columns.append("v.market_cap")
    if want_profit:
        daily_columns.extend(["f.profit_ttm", "p.profit_ttm AS previous_profit_ttm"])
    if want_profit_mcap:
        daily_columns.extend([
            "v.previous_market_cap",
            "CASE WHEN p.profit_ttm IS NOT NULL AND f.profit_ttm IS NOT NULL "
            "AND ABS(f.profit_ttm) + ABS(p.profit_ttm) <> 0 "
            "THEN 2.0 * (f.profit_ttm - p.profit_ttm) / "
            "(ABS(f.profit_ttm) + ABS(p.profit_ttm)) ELSE NULL END AS profit_improvement_symmetric",
        ])
    if want_profit_median:
        daily_columns.append(
            "CASE WHEN p.profit_ttm IS NOT NULL AND p.profit_ttm <> 0 "
            "AND f.profit_ttm IS NOT NULL THEN (f.profit_ttm - p.profit_ttm) "
            "/ ABS(p.profit_ttm) ELSE NULL END AS profit_improvement"
        )
    aggregate_columns: list[str] = []
    if want_pb_mcap:
        aggregate_columns.append(
            "SUM(CASE WHEN pb > 0 AND market_cap > 0 THEN market_cap END ORDER BY stock_code) "
            "/ NULLIF(SUM(CASE WHEN pb > 0 AND market_cap > 0 THEN market_cap / pb END ORDER BY stock_code), 0) AS pb_mcap"
        )
    if want_pb_median:
        aggregate_columns.append("MEDIAN(CASE WHEN pb > 0 THEN pb END) AS pb_median")
    if want_profit_mcap:
        aggregate_columns.append(
            "SUM(CASE WHEN previous_market_cap > 0 AND profit_improvement_symmetric IS NOT NULL "
            "THEN previous_market_cap * profit_improvement_symmetric END ORDER BY stock_code) / NULLIF("
            "SUM(CASE WHEN previous_market_cap > 0 AND profit_improvement_symmetric IS NOT NULL "
            "THEN previous_market_cap END ORDER BY stock_code), 0) AS profit_improvement_mcap"
        )
    if want_profit_median:
        aggregate_columns.append("MEDIAN(profit_improvement) AS profit_improvement_median")

    requested_dates_all = pd.DataFrame({"trade_date": index.unique()})
    chunks: list[pd.DataFrame] = []
    cursor = pd.Timestamp(index.min()).floor("D")
    end_date = pd.Timestamp(index.max()).floor("D")
    while cursor <= end_date:
        chunk_end = min(end_date, cursor + pd.DateOffset(years=1) - pd.Timedelta(days=1))
        requested_dates = requested_dates_all[
            (requested_dates_all["trade_date"] >= cursor)
            & (requested_dates_all["trade_date"] <= chunk_end)
        ].copy()
        if requested_dates.empty:
            cursor = chunk_end + pd.Timedelta(days=1)
            continue
        event_start = _industry_event_start(cursor, want_profit=want_profit)
        if valuation_start_override is not None:
            event_start = min(event_start, pd.Timestamp(valuation_start_override).floor("D"))
        # 查询预算外保留每股最后两条真实估值：一条供ASOF，另一条供上一观测市值。
        # 财报事件仍读取完整可得历史，不能随年度分块或热启动点改变。
        ctes = [f"""
            valuation_history AS (
                SELECT {', '.join(valuation_columns)}
                FROM read_parquet('{valuation_glob}', union_by_name=true) v
                INNER JOIN (SELECT DISTINCT stock_code FROM industry_members) requested_stocks
                  ON UPPER(TRIM(CAST(v.htsc_code AS VARCHAR))) = requested_stocks.stock_code
                WHERE CAST(v.time AS DATE) <= DATE '{chunk_end.date()}'
                  AND CAST(v.income_announce_date AS DATE) <= CAST(v.time AS DATE)
            ),
            valuation AS (
                SELECT * FROM valuation_history WHERE trade_date >= DATE '{event_start.date()}'
                UNION ALL
                SELECT * FROM valuation_history WHERE trade_date < DATE '{event_start.date()}'
                QUALIFY ROW_NUMBER() OVER(PARTITION BY stock_code ORDER BY trade_date DESC) <= 2
            )
        """]
        if want_profit:
            ctes.append(f"""
            income_current AS (
                SELECT stock_code, report_date, trade_date, profit_ttm, income_available_at
                FROM valuation
                QUALIFY ROW_NUMBER() OVER (
                    PARTITION BY stock_code, income_available_at
                    ORDER BY trade_date DESC, report_date DESC
                ) = 1
            ),
            events AS (
                SELECT stock_code, report_date, trade_date, profit_ttm, income_available_at
                FROM valuation_history
                WHERE report_date IN (
                      SELECT DISTINCT report_date - INTERVAL '1 year' FROM valuation
                      WHERE report_date IS NOT NULL
                  )
                QUALIFY ROW_NUMBER() OVER (
                    PARTITION BY stock_code, report_date, income_available_at
                    ORDER BY trade_date DESC
                ) = 1
            )
            """)
        if want_profit_mcap:
            ctes.append("""
            valuation_with_market_cap_lag AS (
                SELECT *, LAG(market_cap) OVER (PARTITION BY stock_code ORDER BY trade_date) AS previous_market_cap
                FROM valuation
            )
            """)
        ctes.append("""
        member_dates AS (
            SELECT d.trade_date, m.stock_code
            FROM requested_dates d CROSS JOIN (SELECT DISTINCT stock_code FROM industry_members) m
        )
        """)
        previous_profit_join = """
            ASOF LEFT JOIN income_current f ON f.stock_code = md.stock_code
             AND CAST(md.trade_date AS TIMESTAMP) + INTERVAL '15 hours' >= f.income_available_at
            ASOF LEFT JOIN events p ON p.stock_code = v.stock_code
             AND p.report_date = f.report_date - INTERVAL '1 year'
             AND CAST(md.trade_date AS TIMESTAMP) + INTERVAL '15 hours' >= p.income_available_at
        """ if want_profit else ""
        daily_source = "valuation_with_market_cap_lag" if want_profit_mcap else "valuation"
        ctes.append(f"""
        daily AS (
            SELECT {', '.join(daily_columns)}
            FROM member_dates md
            ASOF LEFT JOIN {daily_source} v
              ON md.stock_code = v.stock_code AND md.trade_date >= v.trade_date
            {previous_profit_join}
            WHERE v.stock_code IS NOT NULL
        )
        """)
        conn = duckdb.connect(database=":memory:", config={"threads": 1, "memory_limit": "2GB"})
        try:
            conn.execute("SET TimeZone='Asia/Shanghai'")
            conn.register("industry_members", members)
            conn.register("requested_dates", requested_dates)
            # 个股观测与板块无关，先物化并释放ASOF临时结构，再展开同花顺成分。
            # ORDER BY stock_code保持原求和顺序；逐日分组不改变任何日期的值或窗口。
            conn.execute(f"CREATE TEMP TABLE daily_stock AS WITH {', '.join(ctes)} SELECT * FROM daily")
            daily_parts = []
            for trade_day in requested_dates["trade_date"]:
                daily_part = conn.execute(
                    f"SELECT m.sector_code, d.trade_date, {', '.join(aggregate_columns)} "
                    "FROM daily_stock d INNER JOIN industry_members m USING (stock_code) "
                    "WHERE d.trade_date = ? GROUP BY m.sector_code, d.trade_date "
                    "ORDER BY d.trade_date, m.sector_code",
                    [pd.Timestamp(trade_day)],
                ).df()
                if not daily_part.empty:
                    daily_parts.append(daily_part)
            aggregated = pd.concat(daily_parts, ignore_index=True) if daily_parts else pd.DataFrame()
        finally:
            conn.close()
        if not aggregated.empty:
            chunks.append(aggregated)
        del requested_dates, conn
        cursor = chunk_end + pd.Timedelta(days=1)

    if not chunks:
        return {"factor_dfs": {}, "factor_name_map": {}, "aggregate_frame": pd.DataFrame()}
    aggregated = pd.concat(chunks, ignore_index=True)
    del chunks
    aggregated["trade_date"] = pd.to_datetime(aggregated["trade_date"]).dt.normalize()
    aggregated = aggregated.drop_duplicates(["sector_code", "trade_date"], keep="last")
    return _build_sector_factor_outputs(
        aggregated,
        index=index,
        requested_factors=requested_factors,
    )


def select_ths_columns(columns: pd.Index) -> pd.Index:
    """保留同花顺板块代码，兼容大小写和代码两侧空白。"""
    return pd.Index([
        column
        for column in columns
        if str(column).strip().upper().endswith(".THS")
    ])


def build_momentum_factor_bundle(C: pd.DataFrame) -> dict[str, dict[str, pd.DataFrame]]:
    """生成传入板块行情的动量因子；调用方负责只传入 THS 列。"""
    index, columns = C.index, C.columns
    close = _as_float_frame(C, index=index, columns=columns)

    momentum_5d = close / close.shift(5) - 1.0
    momentum_20d = close / close.shift(20) - 1.0
    momentum_60d = close / close.shift(60) - 1.0
    momentum_120d = close / close.shift(120) - 1.0
    momentum_252d = close / close.shift(252) - 1.0
    pure_momentum = momentum_120d - momentum_20d
    pure_momentum_60d = momentum_60d - momentum_20d
    pure_momentum_252d = momentum_252d - momentum_20d
    ma60 = close.rolling(window=60, min_periods=60).mean()
    close_above_ma60 = (close > ma60).astype(float)
    annual_vol_60d = (
        close.pct_change(fill_method=None)
        .rolling(window=60, min_periods=60)
        .std()
        * np.sqrt(252.0)
    )
    sector_close = close.loc[:, select_ths_columns(close.columns)]
    annual_vol_20d = (
        sector_close.pct_change()
        .rolling(window=_SECTOR_VOLATILITY_WINDOW, min_periods=_SECTOR_VOLATILITY_WINDOW)
        .std()
        * np.sqrt(252.0)
    )
    log_vol_20d = np.log(annual_vol_20d.where(annual_vol_20d > 0.0))
    zscore_mean = log_vol_20d.rolling(
        window=_SECTOR_VOLATILITY_ZSCORE_WINDOW,
        min_periods=_SECTOR_VOLATILITY_ZSCORE_MIN_PERIODS,
    ).mean()
    zscore_std = log_vol_20d.rolling(
        window=_SECTOR_VOLATILITY_ZSCORE_WINDOW,
        min_periods=_SECTOR_VOLATILITY_ZSCORE_MIN_PERIODS,
    ).std()
    sector_volatility_zscore = (
        (log_vol_20d - zscore_mean) / zscore_std.replace(0.0, np.nan)
    ).clip(lower=-3.0, upper=3.0)

    sector_price = sector_close.where(sector_close > 0.0)
    move_8d = np.log(sector_price / sector_price.shift(_SECTOR_MOVE_WINDOW))
    move_mean = move_8d.rolling(
        window=_SECTOR_SHORT_ZSCORE_WINDOW,
        min_periods=_SECTOR_SHORT_ZSCORE_MIN_PERIODS,
    ).mean()
    move_std = move_8d.rolling(
        window=_SECTOR_SHORT_ZSCORE_WINDOW,
        min_periods=_SECTOR_SHORT_ZSCORE_MIN_PERIODS,
    ).std()
    sector_return_zscore = (
        (move_8d - move_mean) / move_std.replace(0.0, np.nan)
    ).clip(lower=-3.0, upper=3.0).where(sector_close.notna())

    sector_log_return = np.log(sector_price / sector_price.shift(1))
    sector_ewma_rms = np.sqrt(
        252.0
        * sector_log_return.pow(2).ewm(
            halflife=_SECTOR_EWMA_RMS_HALFLIFE,
            adjust=False,
            min_periods=1,
        ).mean()
    )
    sector_log_ewma_rms = np.log(sector_ewma_rms.where(sector_ewma_rms > 0.0))
    ewma_rms_mean = sector_log_ewma_rms.rolling(
        window=_SECTOR_SHORT_ZSCORE_WINDOW,
        min_periods=_SECTOR_SHORT_ZSCORE_MIN_PERIODS,
    ).mean()
    ewma_rms_std = sector_log_ewma_rms.rolling(
        window=_SECTOR_SHORT_ZSCORE_WINDOW,
        min_periods=_SECTOR_SHORT_ZSCORE_MIN_PERIODS,
    ).std()
    sector_ewma_rms_zscore = (
        (sector_log_ewma_rms - ewma_rms_mean)
        / ewma_rms_std.replace(0.0, np.nan)
    ).clip(lower=-3.0, upper=3.0).where(sector_close.notna())

    factor_dfs = {
        "momentum_5d": momentum_5d,
        "momentum_20d": momentum_20d,
        "momentum_60d": momentum_60d,
        "momentum_120d": momentum_120d,
        "momentum_252d": momentum_252d,
        "pure_momentum": pure_momentum,
        "pure_momentum_60d": pure_momentum_60d,
        "pure_momentum_252d": pure_momentum_252d,
        "close_above_ma60": close_above_ma60,
        "annual_vol_60d": annual_vol_60d,
        "sector_volatility_zscore_20d_252d": sector_volatility_zscore,
        "sector_return_zscore_8d_252d": sector_return_zscore,
        "sector_ewma_rms_zscore_252d": sector_ewma_rms_zscore,
    }
    factor_name_map = {
        "5日动量": "momentum_5d",
        "20日动量": "momentum_20d",
        "60日动量": "momentum_60d",
        "120日动量": "momentum_120d",
        "252日动量": "momentum_252d",
        "纯动量": "pure_momentum",
        "60日纯动量": "pure_momentum_60d",
        "252日纯动量": "pure_momentum_252d",
        "收盘价高于MA60": "close_above_ma60",
        "60日年化波动率": "annual_vol_60d",
        "板块20日波动率ZScore_252日": "sector_volatility_zscore_20d_252d",
        "板块8日涨跌幅ZScore_252日": "sector_return_zscore_8d_252d",
        "板块EWMA_RMS移动强度ZScore_252日": "sector_ewma_rms_zscore_252d",
    }
    return {
        "bundle_id": BUNDLE_ID,
        "factor_dfs": factor_dfs,
        "factor_name_map": factor_name_map,
        "factor_merge_policies": {
            "sector_volatility_zscore_20d_252d": {
                "preserve_columns": True,
                "preserve_nan": True,
            },
            "sector_return_zscore_8d_252d": {
                "preserve_columns": True,
                "preserve_nan": True,
            },
            "sector_ewma_rms_zscore_252d": {
                "preserve_columns": True,
                "preserve_nan": True,
            },
        },
    }


def _latest_snapshot_path() -> Path:
    root = _DEFAULT_INDUSTRY_SNAPSHOT.parent.parent
    candidates = sorted(root.glob("analysis_date=*/part-*.parquet"))
    return candidates[-1] if candidates else _DEFAULT_INDUSTRY_SNAPSHOT


def build_industry_factor_bundle(
    dates: pd.Index,
    stock_codes: pd.Index,
    snapshot_path: Path | None = None,
    valuation_glob: str = _VALUATION_GLOB,
    valid_bar: pd.DataFrame | None = None,
    target_factor_keys: set[str] | list[str] | tuple[str, ...] | None = None,
    state_cache_path: str | Path = SECTOR_AGGREGATE_STATE_CACHE_PATH,
) -> dict[str, object]:
    """按当前行业快照聚合行业 PB 和净利润改善率因子。

    行业成员固定使用快照中的 eligible 成分；利润输入按已核验可得时刻过滤，
    仅公告日期的记录从下一实际交易日开始使用。日线观察截止为北京时间15:00。
    PB和市值权重仍使用原估值链路，不能因延迟利润而一起延迟市场价格。
    valid_bar 仅为兼容统一 bundle 接口保留，不改变财务合成范围。成分股当日缺少
    估值记录时，使用截至当日最近一条有效记录，且不会从未来日期反向填充。
    DuckDB 负责读取、连接和横截面聚合，Pandas 只负责透视和滚动分位。
    """
    index = pd.DatetimeIndex(pd.to_datetime(dates)).normalize().drop_duplicates().sort_values()
    if index.empty:
        return {"factor_dfs": {}, "factor_name_map": {}}

    snapshot = snapshot_path or _latest_snapshot_path()
    if not snapshot.exists():
        return {"factor_dfs": {}, "factor_name_map": {}}

    requested_codes = {str(code).strip().upper() for code in stock_codes if str(code).strip()}
    if not requested_codes:
        return {"factor_dfs": {}, "factor_name_map": {}}

    aggregate_factor_keys = {
        "industry_pb_percentile_3y_mcap",
        "industry_pb_percentile_3y_median",
        "industry_pb_percentile_mcap",
        "industry_pb_percentile_median",
        "industry_profit_yoy_mcap",
        "industry_profit_yoy_median",
    }
    if target_factor_keys is None:
        requested_factors = set(aggregate_factor_keys)
    else:
        requested_factors = {
            str(key).strip()
            for key in target_factor_keys
            if str(key).strip() in aggregate_factor_keys
        }
    if not requested_factors:
        return {"factor_dfs": {}, "factor_name_map": {}}

    # 证据扩展列可能被增补/修订；在没有持久化证据指纹契约前，不能沿用或覆盖
    # 仅日期口径的共享缓存。该路径可隔离计算，输出明确标注缓存未续算/未提交。
    income_timing_sql, has_verified_timing_columns = (
        _income_available_at_sql(valuation_glob)
        if requested_factors & {"industry_profit_yoy_mcap", "industry_profit_yoy_median"}
        else (None, False)
    )
    persist_state = not has_verified_timing_columns
    if not persist_state:
        discard_pending_sector_aggregate_state(state_cache_path)
    # 多年历史窗口按年度分段，避免一次性物化全部估值明细；关闭开关
    # 仅用于回归对照，不作为日常运行路径。
    cached_state, cache_valid = _load_sector_aggregate_state_with_status(state_cache_path)
    cache_valid = cache_valid and persist_state and _sector_state_can_continue(cached_state, snapshot=snapshot)
    cache_min_date = (
        pd.Timestamp(cached_state["trade_date"].min()).floor("D") if cache_valid else None
    )
    cache_max_date = (
        pd.Timestamp(cached_state["trade_date"].max()).floor("D") if cache_valid else None
    )
    compute_index = index
    valuation_start_override: pd.Timestamp | None = None
    if cache_valid and cache_min_date is not None and cache_max_date is not None:
        cached_dates = set(pd.DatetimeIndex(cached_state["trade_date"]).dropna().unique())
        # 主生成器会把 3~5 年自然日预热区间传入 index；缓存尾部早于该区间
        # 的日期只是计算预热，不要求状态保存到最早查询日。若缓存覆盖范围内
        # 仍出现请求日期缺口，则不能用热缓存冒充完整历史，必须 bootstrap。
        requested_in_cache = index[(index >= cache_min_date) & (index <= cache_max_date)]
        if index.max() < cache_max_date or any(date not in cached_dates for date in requested_in_cache):
            cache_valid = False
            cached_state = pd.DataFrame()
        else:
            compute_index = index[index > cache_max_date]
            if len(compute_index) > 0:
                # ASOF 连接需要读取缓存末端之前的最近估值记录；利润同比还需上年同期。
                valuation_start_override = cache_max_date - pd.Timedelta(days=550)

    if len(compute_index) == 0 and cache_valid:
        result = _build_sector_factor_outputs(
            cached_state,
            index=index,
            requested_factors=requested_factors,
        )
        return result

    if len(compute_index) > 1 and str(os.environ.get("ZXW_SECTOR_AGG_CHUNKED", "1")).strip() != "0":
        result = _build_industry_factor_bundle_chunked(
            index=compute_index,
            requested_codes=requested_codes,
            snapshot=snapshot,
            valuation_glob=valuation_glob,
            requested_factors=requested_factors,
            valuation_start_override=valuation_start_override,
            income_timing_sql=income_timing_sql,
        )
        raw_frame = result.get("aggregate_frame", pd.DataFrame())
        if cache_valid and not cached_state.empty:
            raw_frame = pd.concat(
                [
                    cached_state.drop(
                        columns=["last_dt", "algorithm_version", "snapshot_date", "snapshot_hash"],
                        errors="ignore",
                    ),
                    raw_frame,
                ],
                ignore_index=True,
            ).drop_duplicates(["sector_code", "trade_date"], keep="last")
        output = _build_sector_factor_outputs(
            raw_frame,
            index=index,
            requested_factors=requested_factors,
        )
        if persist_state:
            queue_sector_aggregate_state(
                result.get("aggregate_frame", pd.DataFrame()),
                snapshot_path=snapshot,
                state_path=state_cache_path,
            )
        else:
            output["state_cache_status"] = "verified_timing_evidence_requires_isolated_state"
        return output
    else:
        result = None

    want_pb_mcap = bool(requested_factors & {
        "industry_pb_percentile_3y_mcap", "industry_pb_percentile_mcap"
    })
    want_pb_median = bool(requested_factors & {
        "industry_pb_percentile_3y_median", "industry_pb_percentile_median"
    })
    want_profit_mcap = "industry_profit_yoy_mcap" in requested_factors
    want_profit_median = "industry_profit_yoy_median" in requested_factors
    want_profit = want_profit_mcap or want_profit_median

    members = pd.read_parquet(snapshot, columns=["sector_code", "stock_code", "eligible"])
    members["sector_code"] = members["sector_code"].astype(str).str.strip().str.upper()
    members["stock_code"] = members["stock_code"].astype(str).str.strip().str.upper()
    members = members[
        members["eligible"].fillna(False).astype(bool)
        & members["stock_code"].isin(requested_codes)
        & members["sector_code"].str.endswith(".THS")
    ][["sector_code", "stock_code"]].drop_duplicates()
    if members.empty:
        return {"factor_dfs": {}, "factor_name_map": {}}

    # 无缓存或非年度分段路径沿用原始 SQL；有缓存时仅查询缓存末端之后的日期。
    start_date = compute_index.min()
    end_date = compute_index.max()
    requested_dates = pd.DataFrame({"trade_date": compute_index.unique()})
    # PB 的滚动历史已包含在主生成器传入的日期矩阵中；仅利润分支额外读取上年同期事件。
    event_start = _industry_event_start(start_date, want_profit=want_profit)
    if valuation_start_override is not None:
        event_start = min(event_start, pd.Timestamp(valuation_start_override).floor("D"))

    # 利润可得时间和市场价格分别对齐，避免整行延迟使市值权重失真。
    valuation_columns = [
        "UPPER(TRIM(CAST(v.htsc_code AS VARCHAR))) AS stock_code",
        "CAST(v.time AS DATE) AS trade_date",
    ]
    if want_pb_mcap or want_pb_median:
        valuation_columns.append("TRY_CAST(v.pb AS DOUBLE) AS pb")
    if want_pb_mcap or want_profit_mcap:
        valuation_columns.append("TRY_CAST(v.total_market_val AS DOUBLE) AS market_cap")
    if want_profit:
        valuation_columns.extend([
            "CAST(v.income_report_date AS DATE) AS report_date",
            "TRY_CAST(v.net_profit_parent_ttm AS DOUBLE) AS profit_ttm",
            income_timing_sql,
        ])

    daily_columns = ["md.sector_code", "md.trade_date", "md.stock_code"]
    if want_pb_mcap or want_pb_median:
        daily_columns.append("v.pb")
    if want_pb_mcap:
        daily_columns.append("v.market_cap")
    if want_profit:
        daily_columns.extend(["f.profit_ttm", "p.profit_ttm AS previous_profit_ttm"])
    if want_profit_mcap:
        daily_columns.extend([
            "v.previous_market_cap",
            """CASE
                WHEN p.profit_ttm IS NOT NULL
                 AND f.profit_ttm IS NOT NULL
                 AND ABS(f.profit_ttm) + ABS(p.profit_ttm) <> 0
                THEN 2.0 * (f.profit_ttm - p.profit_ttm)
                     / (ABS(f.profit_ttm) + ABS(p.profit_ttm))
                ELSE NULL
            END AS profit_improvement_symmetric""",
        ])
    if want_profit_median:
        # 个股改善率 = (本期利润 - 上年同期利润) / ABS(上年同期利润)。
        # 因而扭亏、亏损收窄为正，转亏、亏损扩大为负；上期为0时保持缺失。
        daily_columns.append(
            """CASE
                WHEN p.profit_ttm IS NOT NULL
                 AND p.profit_ttm <> 0
                 AND f.profit_ttm IS NOT NULL
                THEN (f.profit_ttm - p.profit_ttm) / ABS(p.profit_ttm)
                ELSE NULL
            END AS profit_improvement"""
        )

    aggregate_columns: list[str] = []
    if want_pb_mcap:
        # 板块整体PB = 有效成分总市值 / 正净资产合计，保留原整体法口径。
        aggregate_columns.append(
            """SUM(CASE WHEN pb > 0 AND market_cap > 0 THEN market_cap END ORDER BY stock_code)
                / NULLIF(SUM(CASE WHEN pb > 0 AND market_cap > 0 THEN market_cap / pb END ORDER BY stock_code), 0) AS pb_mcap"""
        )
    if want_pb_median:
        aggregate_columns.append("MEDIAN(CASE WHEN pb > 0 THEN pb END) AS pb_median")
    if want_profit_mcap:
        # 保留历史 mcap 英文键兼容下游；使用上一交易日市值权重聚合
        # 对称利润改善率，避免利润基数接近0时产生无界极端值。
        aggregate_columns.append(
            """SUM(CASE
                    WHEN previous_market_cap > 0 AND profit_improvement_symmetric IS NOT NULL
                    THEN previous_market_cap * profit_improvement_symmetric
                END ORDER BY stock_code) / NULLIF(
                SUM(CASE
                    WHEN previous_market_cap > 0 AND profit_improvement_symmetric IS NOT NULL
                    THEN previous_market_cap
                END ORDER BY stock_code),
                0
            ) AS profit_improvement_mcap"""
        )
    if want_profit_median:
        aggregate_columns.append("MEDIAN(profit_improvement) AS profit_improvement_median")

    ctes = [f"""
        valuation_history AS (
            SELECT
                {', '.join(valuation_columns)}
            FROM read_parquet('{valuation_glob}', union_by_name=true) v
            INNER JOIN (
                SELECT DISTINCT stock_code
                FROM industry_members
            ) requested_stocks
              ON UPPER(TRIM(CAST(v.htsc_code AS VARCHAR))) = requested_stocks.stock_code
            WHERE CAST(v.time AS DATE) <= DATE '{end_date.date()}'
              AND CAST(v.income_announce_date AS DATE) <= CAST(v.time AS DATE)
        ),
        valuation AS (
            SELECT * FROM valuation_history WHERE trade_date >= DATE '{event_start.date()}'
            UNION ALL
            SELECT * FROM valuation_history WHERE trade_date < DATE '{event_start.date()}'
            QUALIFY ROW_NUMBER() OVER(PARTITION BY stock_code ORDER BY trade_date DESC) <= 2
        )
    """]
    if want_profit:
        # 上年同期财报按观察日可得的最后一条匹配；不能跨整段取MAX，
        # 也不能让550个自然日的行情查询预算截掉仍需使用的历史财报。
        ctes.append(f"""
        income_current AS (
            SELECT stock_code, report_date, trade_date, profit_ttm, income_available_at
            FROM valuation
            QUALIFY ROW_NUMBER() OVER (
                PARTITION BY stock_code, income_available_at
                ORDER BY trade_date DESC, report_date DESC
            ) = 1
        ),
        events AS (
            SELECT stock_code, report_date, trade_date, profit_ttm, income_available_at
            FROM valuation_history
            WHERE report_date IN (
                  SELECT DISTINCT report_date - INTERVAL '1 year' FROM valuation
                  WHERE report_date IS NOT NULL
              )
            QUALIFY ROW_NUMBER() OVER (
                PARTITION BY stock_code, report_date, income_available_at
                ORDER BY trade_date DESC
            ) = 1
        )
        """)
    if want_profit_mcap:
        ctes.append("""
        valuation_with_market_cap_lag AS (
            SELECT
                *,
                LAG(market_cap) OVER (
                    PARTITION BY stock_code
                    ORDER BY trade_date
                ) AS previous_market_cap
            FROM valuation
        )
        """)
    ctes.append("""
        member_dates AS (
            SELECT d.trade_date, m.sector_code, m.stock_code
            FROM requested_dates d
            CROSS JOIN industry_members m
        )
    """)

    previous_profit_join = """
            ASOF LEFT JOIN income_current f
              ON f.stock_code = md.stock_code
             AND CAST(md.trade_date AS TIMESTAMP) + INTERVAL '15 hours' >= f.income_available_at
            ASOF LEFT JOIN events p
              ON p.stock_code = v.stock_code
             AND p.report_date = f.report_date - INTERVAL '1 year'
             AND CAST(md.trade_date AS TIMESTAMP) + INTERVAL '15 hours' >= p.income_available_at
    """ if want_profit else ""
    daily_source = "valuation_with_market_cap_lag" if want_profit_mcap else "valuation"
    ctes.append(f"""
        daily AS (
            SELECT
                {', '.join(daily_columns)}
            FROM member_dates md
            ASOF LEFT JOIN {daily_source} v
              ON md.stock_code = v.stock_code
             AND md.trade_date >= v.trade_date
            {previous_profit_join}
            WHERE v.stock_code IS NOT NULL
        )
    """)

    conn = duckdb.connect(database=":memory:")
    try:
        conn.execute("SET TimeZone='Asia/Shanghai'")
        conn.register("industry_members", members)
        conn.register("requested_dates", requested_dates)
        sql = f"""
        WITH {', '.join(ctes)}
        SELECT
            sector_code,
            trade_date,
            {', '.join(aggregate_columns)}
        FROM daily
        GROUP BY sector_code, trade_date
        ORDER BY trade_date, sector_code
        """
        aggregated = conn.execute(sql).df()
    finally:
        conn.close()

    if aggregated.empty:
        return {"factor_dfs": {}, "factor_name_map": {}, "aggregate_frame": pd.DataFrame()}

    aggregated["trade_date"] = pd.to_datetime(aggregated["trade_date"]).dt.normalize()
    aggregated = aggregated.drop_duplicates(["sector_code", "trade_date"], keep="last")
    computed_aggregated = aggregated.copy()
    if cache_valid and not cached_state.empty:
        aggregated = pd.concat(
            [cached_state.drop(columns=["last_dt", "algorithm_version", "snapshot_date", "snapshot_hash"], errors="ignore"), aggregated],
            ignore_index=True,
        ).drop_duplicates(["sector_code", "trade_date"], keep="last")

    output = _build_sector_factor_outputs(
        aggregated,
        index=index,
        requested_factors=requested_factors,
    )
    if persist_state:
        queue_sector_aggregate_state(
            computed_aggregated,
            snapshot_path=snapshot,
            state_path=state_cache_path,
        )
    else:
        output["state_cache_status"] = "verified_timing_evidence_requires_isolated_state"
    return output


def get_factor_lookback_config() -> dict[str, Any]:
    """返回主脚本自动规划所需的回看窗口。"""
    return {
        "bundle_id": BUNDLE_ID,
        "bundle_lookback_days": max(_DEFAULT_LOOKBACK_DAYS, max(FACTOR_LOOKBACK_DAYS.values(), default=0)),
        "factor_lookback_days": dict(FACTOR_LOOKBACK_DAYS),
        "factor_lookback_bars": {"momentum_252d": 253, "pure_momentum_252d": 253},
    }
