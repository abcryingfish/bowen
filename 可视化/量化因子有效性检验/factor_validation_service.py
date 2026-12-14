from __future__ import annotations

import json
import math
import os
import re
import sys
import threading
import time
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable

import duckdb
import pandas as pd

VIS_ROOT = Path(__file__).resolve().parents[1]
PROJECT_ROOT = VIS_ROOT.parent
SIGNAL_DAILY_BASE_PATH = Path(r"D:\database\signal_daily")
MORPH_CANDLESTICK_BASE_PATH = Path("D:\\database\\signal_daily_\u5f62\u6001") / "candlestick_no_vol"
MORPH_MANIFEST_FILE_NAME = "morph_candlestick_manifest.json"
MORPH_LEVEL_LABELS = {
    "level1": "一级形态",
    "level2": "二级形态",
    "level3": "三级形态",
}
DAILY_BASE_PATH = Path(r"D:\database\stock_basic_data_daily")
STOCK_POOL_DIR = PROJECT_ROOT / "\u534e\u6cf0\u6570\u636e\u83b7\u53d6"
UNIVERSE_CSV_PATH = STOCK_POOL_DIR / "ALL_A_\u5168\u5e02\u573a\u80a1\u7968_20260626.csv"
FACTOR_CATALOG_PATH = PROJECT_ROOT / "\u56e0\u5b50\u5206\u7c7b" / "factor_catalog.json"
RECORDS_DIR = Path(__file__).resolve().parent / "records"
FACTOR_DIR_PREFIX = "factor="
PURE_TECHNICAL_CATALOG_CACHE_FILE = "pure_technical_factor_catalog_cache.json"
MERGED_FILE_NAME = "merged.parquet"
DEFAULT_PERIODS = [1, 3, 5, 10, 20, 60]
PRICE_ADJUST_MODE = "backward_ratio"
PRICE_ADJUST_NONE = "none"
ALLOWED_PRICE_ADJUST_MODES = {PRICE_ADJUST_NONE, PRICE_ADJUST_MODE}
ALLOWED_GROUP_COUNTS = {5, 8, 10, 20}
MAX_RECORD_ITEMS = 200
MAX_JOB_ITEMS = 50
CODE_COLUMN_CANDIDATES = (
    "stock_code",
    "etf_code",
    "htsc_code",
    "code",
    "股票代码",
    "证券代码",
    "ETF代码",
    "基金代码",
)
NAME_COLUMN_CANDIDATES = ("stock_name", "etf_name", "name", "股票名称", "证券名称", "ETF名称", "基金名称")
CSV_ENCODINGS = ("utf-8-sig", "utf-8", "gb18030")
STOCK_POOL_SUFFIXES = {".csv", ".xlsx", ".xls"}
STOCK_CODE_RE = re.compile(r"^\d{6}\.(?:SH|SZ|BJ)$")

# 复制自量化因子参考页的显示名映射；本模块独立维护，避免跨业务服务依赖。
_FACTOR_DISPLAY_TO_INTERNAL: dict[str, tuple[str, ...]] = {
    "MAC总": ("mac_total",),
    "DIF": ("dif",),
    "DEA": ("dea",),
    "MAC": ("mac",),
    "红柱": ("red_bar",),
    "金叉": ("golden_cross",),
    "绿柱": ("green_bar",),
    "死叉": ("death_cross",),
    "P标弧底": ("p_mark_arc_bottom",),
    "P弧新低初": ("p_new_low_start",),
    "P新低初背离": ("p_initial_bottom_divergence",),
    "P新低延续背离": ("p_continued_bottom_divergence",),
    "P标弧顶(MAC总)": ("p_mark_arc_top",),
    "P弧新高初(MAC总)": ("p_new_high_start",),
    "P新高初背离(MAC总)": ("p_initial_top_divergence",),
    "P新高延续背离(MAC总)": ("p_continued_top_divergence",),
    "MAC总顶背离": ("top_divergence_in_mac_total",),
    "底背离": ("bottom_divergence",),
    "底背离&红柱": ("bottom_divergence_and_red_bar",),
    "底背离&金叉": ("bottom_divergence_and_golden_cross",),
    "金叉&红柱": ("golden_cross_and_red_bar",),
    "FTR": ("ftr",),
    "P标弧顶": ("p_mark_arc_top",),
    "P弧新高初": ("p_new_high_start",),
    "P新高初背离": ("p_initial_top_divergence",),
    "P新高延续背离": ("p_continued_top_divergence",),
    "顶背离": ("top_divergence",),
    "顶背离&绿柱": ("top_divergence_and_green_bar",),
    "顶背离&死叉": ("top_divergence_and_death_cross",),
    "死叉&绿柱": ("death_cross_and_green_bar",),
    "MAC卖出总": ("mac_sell_total",),
    "后穿D数": ("back_cross_d_count",),
    "最高P至今": ("highest_p_since",),
    "PHL": ("phl",),
    "U域": ("u_zone",),
    "SHL": ("shl",),
    "LHL": ("lhl",),
    "低距L": ("low_range_l",),
    "顶距H": ("top_range_h",),
    "TLL": ("tll",),
    "阴形量": ("negative_shape_volume",),
    "纯阴量": ("pure_negative_volume",),
    "前D阳顶": ("prior_d_positive_top",),
    "后穿F数": ("back_cross_f_count",),
    "后阴顶穿": ("negative_top_break",),
    "基础下笔反K时长": ("base_lower_stroke_reverse_k_duration",),
    "下笔反K": ("lower_stroke_reverse_k",),
    "阴J贯穿": ("negative_j_break",),
    "S笔反K": ("upper_stroke_reverse_k",),
    "RSV": ("rsv",),
    "K值": ("k_value",),
    "D值": ("d_value",),
    "J值": ("j_raw",),
    "J值超卖因子": ("j_oversold_factor",),
    "J值超买因子": ("j_overbought_factor",),
    "R条件": ("r_condition", "KDJ信号"),
    "KDJ信号": ("r_condition", "R条件"),
    "迷你底": ("mini_bottom",),
    "小底": ("small_bottom",),
    "大底": ("major_bottom",),
    "近历史大底": ("near_historical_bottom",),
    "历史大底": ("historical_bottom",),
    "抄底总分": ("bottom_fishing_score",),
    "逃顶总分": ("top_escape_score",),
    "平阳量": ("flat_positive_volume",),
    "后穿情形": ("back_cross_situation",),
    "MAX上笔反K": ("max_upper_stroke_reverse_k",),
    "五年底": ("five_year_bottom",),
    "两年底": ("two_year_bottom",),
    "大底抬升": ("major_bottom_lift",),
    "两五大底抬升": ("two_five_year_bottom_lift",),
    "价同比数": ("price_yoy_ratio",),
    "K同比数": ("k_yoy_ratio",),
    "年内双底": ("yearly_double_bottom",),
    "近年内双底": ("recent_yearly_double_bottom",),
    "年内底": ("yearly_bottom",),
    "近年内底": ("recent_yearly_bottom",),
    "年内双底抬升": ("yearly_double_bottom_lift",),
    "K线底数": ("kline_bottom_rank_raw",),
    "K线底基": ("kline_bottom_base",),
    "K底": ("k_bottom",),
    "相对低顶": ("relative_low_top",),
    "K底要求": ("k_bottom_requirement",),
    "K线底1": ("kline_bottom_1",),
    "K底来要求": ("k_bottom_arrival_requirement",),
    "K底来幅": ("k_bottom_arrival_base",),
    "K线底2": ("kline_bottom_2",),
    "K线底": ("kline_bottom",),
    "历史大顶": ("historical_top",),
    "五年顶": ("five_year_top",),
    "近历史大顶": ("near_historical_top",),
    "两年顶": ("two_year_top",),
    "大顶回落": ("major_top_drop",),
    "两五大顶回落": ("two_five_year_top_drop",),
    "年内双顶": ("yearly_double_top",),
    "近年内双顶": ("recent_yearly_double_top",),
    "年内顶": ("yearly_top",),
    "近年内顶": ("recent_yearly_top",),
    "年内双顶回落": ("yearly_double_top_drop",),
    "K线顶数": ("kline_top_rank_raw",),
    "K线顶基": ("kline_top_base",),
    "K顶": ("k_top",),
    "相对高底": ("relative_high_bottom",),
    "K顶要求": ("k_top_requirement",),
    "K线顶1": ("kline_top_1",),
    "K顶来要求": ("k_top_arrival_requirement",),
    "K顶来幅": ("k_top_arrival_base",),
    "K线顶2": ("kline_top_2",),
    "K线顶": ("kline_top",),
    "洪超迷你底": ("hong_ultra_mini_bottom",),
    "洪迷你底": ("hong_mini_bottom",),
    "洪小底": ("hong_small_bottom",),
    "洪大底": ("hong_major_bottom",),
    "洪近历史大底": ("hong_near_historical_bottom",),
    "洪历史大底": ("hong_historical_bottom",),
    "洪抄底总分": ("hong_bottom_fishing_score",),
    "单峰密度指标": ("single_peak_density_value", "单峰密度指标"),
    "筹码单峰密度": ("chip_single_peak_density", "筹码单峰密度"),
    "核心宽度占比指标": ("single_peak_core_ratio_value", "核心宽度占比指标"),
    "核心宽度占比条件": ("chip_single_peak_core_ratio_condition", "核心宽度占比条件"),
    "筹码单峰态": ("chip_single_peak_state", "筹码单峰态"),
    "峰中心价格": ("single_peak_center_price", "峰中心价格"),
    "成本34": ("cost_34pct_interp", "成本34"),
    "成本35": ("cost_35pct_interp", "成本35"),
    "成本66": ("cost_66pct_interp", "成本66"),
    "成本67": ("cost_67pct_interp", "成本67"),
    "低位单峰": ("chip_single_peak_low", "低位单峰"),
    "中位单峰": ("chip_single_peak_mid", "中位单峰"),
    "高位单峰": ("chip_single_peak_high", "高位单峰"),
    "替代成本价": ("single_peak_replacement_cost", "替代成本价"),
    "筹码单峰优": ("chip_single_peak_best", "筹码单峰优"),
    "集中度": ("chip_concentration", "集中度"),
    "核心集中度": ("core_chip_concentration", "核心集中度"),
    "核心占比": ("core_chip_ratio", "核心占比"),
    "筹码中心位置": ("chip_center_position", "筹码中心位置"),
    "集中度评分": ("chip_concentration_score", "集中度评分"),
    "核心集中度评分": ("core_chip_concentration_score", "核心集中度评分"),
    "核心占比评分": ("core_chip_ratio_score", "核心占比评分"),
    "集中总分": ("chip_concentration_total_score", "集中总分"),
    "RSI6": ("rsi_6", "RSI6"),
    "RSI12": ("rsi_12", "RSI12"),
    "RSI24": ("rsi_24", "RSI24"),
    "RSI48": ("rsi_48", "RSI48"),
    "RSI96": ("rsi_96", "RSI96"),
    "RSI120": ("rsi_120", "RSI120"),
    "RSI超卖": ("rsi_6_oversold", "RSI超卖"),
    "RSI超买": ("rsi_6_overbought", "RSI超买"),
    "RSI金叉": ("rsi_6_cross_up_rsi_12", "RSI金叉"),
    "RSI死叉": ("rsi_6_cross_down_rsi_12", "RSI死叉"),
    "RSI多头排列": ("rsi_multi_bullish", "RSI多头排列"),
    "RSI空头排列": ("rsi_multi_bearish", "RSI空头排列"),
    "RSI极端超卖": ("rsi_6_extreme_oversold", "RSI极端超卖"),
    "RSI买入信号": ("rsi_6_extreme_oversold", "RSI极端超卖", "RSI买入信号"),
    "RSI总分": ("rsi_total_score", "RSI总分"),
    "OBV": ("obv",),
    "OBV斜率20": ("obv_slope_20",),
    "OBV斜率60": ("obv_slope_60",),
    "OBV斜率120": ("obv_slope_120",),
    "OBV多头排列": ("obv_bullish_arrange",),
    "OBV相对位置": ("obv_position_ratio",),
    "OBV顶背离": ("obv_bearish_divergence",),
    "OBV底背离": ("obv_bullish_divergence",),
    "OBV动量20": ("obv_mom_20",),
    "OBV动量60": ("obv_mom_60",),
    "OBV加速度": ("obv_accel",),
    "OBV波动率": ("obv_volatility",),
    "OBV集中度": ("obv_concentration",),
    "OBV价共振": ("obv_price_combo",),
    "OBV突破": ("obv_breakout",),
    "OBV总分": ("obv_total_score",),
    "唐奇安下轨": ("唐奇安下轨",),
    "唐奇安下破": ("唐奇安下破",),
    "动态波动率通道": ("动态波动率通道",),
    "动态波动率下破": ("动态波动率下破",),
    "20日新高占比": ("new_high_ratio_20d", "20日新高占比"),
    "20日新低占比": ("new_low_ratio_20d", "20日新低占比"),
    "总卖出信号": ("total_sell_signal", "总卖出信号"),
    "布林上轨": ("boll_upper", "布林上轨"),
    "布林中轨": ("boll_mid", "布林中轨"),
    "布林下轨": ("boll_lower", "布林下轨"),
    "上穿上布林带": ("cross_up_boll_upper", "上穿上布林带"),
    "下穿上布林带": ("cross_down_boll_upper", "下穿上布林带"),
    "上穿下布林带": ("cross_up_boll_lower", "上穿下布林带"),
    "下穿下布林带": ("cross_down_boll_lower", "下穿下布林带"),
    "MA5": ("ma_5", "MA5"),
    "MA10": ("ma_10", "MA10"),
    "MA15": ("ma_15", "MA15"),
    "MA20": ("ma_20", "MA20"),
    "MA30": ("ma_30", "MA30"),
    "MA40": ("ma_40", "MA40"),
    "MA50": ("ma_50", "MA50"),
    "MA60": ("ma_60", "MA60"),
    "MA70": ("ma_70", "MA70"),
    "MA120": ("ma_120", "MA120"),
    "价格下穿MA5": ("dead_cross_price_ma5", "价格下穿MA5"),
    "价格下穿MA10": ("dead_cross_price_ma10", "价格下穿MA10"),
    "价格下穿MA15": ("dead_cross_price_ma15", "价格下穿MA15"),
    "价格下穿MA20": ("dead_cross_price_ma20", "价格下穿MA20"),
    "价格下穿MA30": ("dead_cross_price_ma30", "价格下穿MA30"),
    "价格下穿MA40": ("dead_cross_price_ma40", "价格下穿MA40"),
    "价格下穿MA50": ("dead_cross_price_ma50", "价格下穿MA50"),
    "价格下穿MA60": ("dead_cross_price_ma60", "价格下穿MA60"),
    "价格下穿MA70": ("dead_cross_price_ma70", "价格下穿MA70"),
    "价格下穿MA120": ("dead_cross_price_ma120", "价格下穿MA120"),
    "MA5下穿MA10": ("dead_cross_ma5_ma10", "MA5下穿MA10"),
    "MA5下穿MA15": ("dead_cross_ma5_ma15", "MA5下穿MA15"),
    "MA15下穿MA20": ("dead_cross_ma15_ma20", "MA15下穿MA20"),
    "量比20": ("volume_ratio_20", "量比20"),
    "小放量下跌": ("small_volume_drop", "小放量下跌"),
    "中放量下跌": ("medium_volume_drop", "中放量下跌"),
    "大放量下跌": ("large_volume_drop", "大放量下跌"),
    "放量下跌": ("volume_drop_signal", "放量下跌"),
    "放量1.2倍": ("volume_surge_1_2x", "放量1.2倍"),
    "放量1.5倍": ("volume_surge_1_5x", "放量1.5倍"),
    "放量1.8倍": ("volume_surge_1_8x", "放量1.8倍"),
    "放量2倍": ("volume_surge_2x", "放量2倍"),
    "放量3倍": ("volume_surge_3x", "放量3倍"),
    "次买入信号": ("total_buy_signal",),
    "总买入信号": ("total_buy_signal",),  # 兼容已保存的旧名称
    "总买入信号改": ("total_buy_signal_adjusted",),
    "总买入信号（去两弱）": ("total_buy_signal_no_two_weak",),
    "总买入超强底": ("super_strong_bottom",),
    "强底": ("tdx_strong_bottom",),
    "超强底": ("tdx_super_strong_bottom",),
    "五日内六级": ("tdx_five_day_level6",),
    "五日内六级（去掉集中总）": ("tdx_five_day_level6_no_concentration",),
    "MAC总信号": ("tdx_signal_e",),
    "K线底信号": ("tdx_signal_k",),
    "集中总信号": ("tdx_signal_a",),
    "筹码峰信号": ("tdx_signal_b",),
    "均线类信号": ("tdx_signal_i",),
    "KDJ超卖R信号": ("tdx_signal_r",),
    "ZXW因子": ("zxw_factor", "ZXW因子"),
    "ZXW因子+破30日均线": ("zxw_factor_below_ma30",),
    "ZXW因子+破60日均线": ("zxw_factor_below_ma60",),
    "卖出因子（1.5-60）": ("sell_factor_1_5_60",),
    "卖出因子（2-60）": ("sell_factor_2_60",),
    "卖出因子（1.5-120）": ("sell_factor_1_5_120",),
    "卖出因子（无量能过滤）": ("sell_factor_no_volume_filter",),
    "卖出信号（个股与二级行业15日背离）": ("sell_stock_industry_divergence_15d",),
    "卖出因子（2-120）": ("sell_factor_2_120",),
}

_jobs_lock = threading.Lock()
_jobs: dict[str, dict[str, Any]] = {}


class FactorValidationError(Exception):
    pass


class FactorValidationNotFoundError(FactorValidationError):
    pass


class FactorValidationInputError(FactorValidationError):
    pass


def _error_payload(exc: Exception) -> dict[str, str]:
    if isinstance(exc, FactorValidationInputError):
        code = "INVALID_ARGUMENT"
    elif isinstance(exc, FactorValidationNotFoundError):
        code = "DATA_NOT_FOUND"
    elif isinstance(exc, FactorValidationError):
        code = "FACTOR_VALIDATION_ERROR"
    else:
        code = "INTERNAL_ERROR"
    return {"code": code, "message": str(exc)}


def _job_public_view(job: dict[str, Any]) -> dict[str, Any]:
    return dict(job)


def _set_factor_validation_job(job_id: str, **updates: Any) -> None:
    with _jobs_lock:
        job = _jobs.get(job_id)
        if not job:
            return
        job.update(updates)
        job["updated_at"] = int(time.time())


def create_factor_validation_job(
    payload: dict[str, Any],
    runner: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    job_id = uuid.uuid4().hex[:16]
    now = int(time.time())
    job = {
        "job_id": job_id,
        "status": "queued",
        "stage": "排队中",
        "message": "任务已提交，等待后台线程启动",
        "progress": 1,
        "created_at": now,
        "updated_at": now,
        "started_at": None,
        "finished_at": None,
        "elapsed_seconds": 0,
        "request": dict(payload),
        "result": None,
        "error": None,
    }
    with _jobs_lock:
        _jobs[job_id] = job
        stale_ids = sorted(_jobs, key=lambda key: _jobs[key].get("created_at", 0), reverse=True)[MAX_JOB_ITEMS:]
        for stale_id in stale_ids:
            _jobs.pop(stale_id, None)

    worker = threading.Thread(
        target=_run_factor_validation_job,
        args=(job_id, dict(payload), runner or run_factor_validation),
        daemon=True,
        name=f"factor-validation-{job_id}",
    )
    worker.start()
    return _job_public_view(job)


def _run_factor_validation_job(
    job_id: str,
    payload: dict[str, Any],
    runner: Callable[[dict[str, Any]], dict[str, Any]],
) -> None:
    started = time.time()
    _set_factor_validation_job(
        job_id,
        status="running",
        stage="计算中",
        message="正在读取因子和行情数据，长区间会占用较多时间",
        progress=10,
        started_at=int(started),
    )
    try:
        result = runner(payload)
        finished = time.time()
        _set_factor_validation_job(
            job_id,
            status="done",
            stage="完成",
            message="计算完成",
            progress=100,
            finished_at=int(finished),
            elapsed_seconds=round(finished - started, 3),
            result=result,
            error=None,
        )
    except Exception as exc:  # noqa: BLE001
        finished = time.time()
        _set_factor_validation_job(
            job_id,
            status="failed",
            stage="失败",
            message=str(exc),
            progress=100,
            finished_at=int(finished),
            elapsed_seconds=round(finished - started, 3),
            result=None,
            error=_error_payload(exc),
        )


def get_factor_validation_job(job_id: str) -> dict[str, Any]:
    safe_id = re.sub(r"[^0-9A-Za-z_-]", "", str(job_id or "").strip())
    if not safe_id:
        raise FactorValidationInputError("任务 id 无效")
    with _jobs_lock:
        job = _jobs.get(safe_id)
        if not job:
            raise FactorValidationNotFoundError("任务不存在或服务已重启")
        view = _job_public_view(job)
    if view.get("started_at") and view.get("status") == "running":
        view["elapsed_seconds"] = round(time.time() - float(view["started_at"]), 3)
    return view


def apply_ohlc_adj_to_price_df(price_df: pd.DataFrame, **kwargs: Any) -> pd.DataFrame:
    bt_dir = str(PROJECT_ROOT / "backtrader")
    if bt_dir not in sys.path:
        sys.path.append(bt_dir)
    from models.zxw_data_pipeline.zxw_view_results_full import apply_ohlc_adj_to_price_df as _apply

    return _apply(price_df, **kwargs)


def _sanitize_factor_dir_name(factor_name: str) -> str:
    safe_name = re.sub(r'[\\/:*?"<>|]', "_", str(factor_name).strip())
    safe_name = safe_name.rstrip(" .")
    return safe_name or "未命名因子"


def _list_partition_data_files(partition_dir: Path) -> list[str]:
    if not partition_dir.is_dir():
        return []
    paths: list[str] = []
    merged = partition_dir / MERGED_FILE_NAME
    if merged.is_file():
        paths.append(merged.as_posix())
    for item in sorted(partition_dir.glob("part_*.parquet")):
        if item.is_file():
            paths.append(item.as_posix())
    return paths


def _iter_year_month(start: pd.Timestamp, end: pd.Timestamp) -> list[tuple[int, int]]:
    cur = pd.Timestamp(start.year, start.month, 1)
    last = pd.Timestamp(end.year, end.month, 1)
    out: list[tuple[int, int]] = []
    while cur <= last:
        out.append((int(cur.year), int(cur.month)))
        cur += pd.DateOffset(months=1)
    return out


def _build_month_partition_paths(base_path: Path, start: pd.Timestamp, end: pd.Timestamp) -> list[str]:
    paths: list[str] = []
    for year, month in _iter_year_month(start, end):
        paths.extend(_list_partition_data_files(base_path / f"year={year}" / f"month={month:02d}"))
    return paths


def _build_factor_partition_paths(factor_name: str, start: pd.Timestamp, end: pd.Timestamp) -> list[str]:
    factor_dir = _sanitize_factor_dir_name(factor_name)
    if factor_dir in {"次买入信号", "总买入信号"} and (SIGNAL_DAILY_BASE_PATH / "factor=total_buy_signal").is_dir():
        factor_dir = "total_buy_signal"
    factor_base = SIGNAL_DAILY_BASE_PATH / f"{FACTOR_DIR_PREFIX}{factor_dir}"
    if not factor_base.exists():
        return []
    return _build_month_partition_paths(factor_base, start, end)


def _parse_morph_factor_name(factor_name: str) -> tuple[str, str] | None:
    parts = str(factor_name or "").strip().split("/", 2)
    if len(parts) != 3 or parts[0] != "morph" or not parts[1] or not parts[2]:
        return None
    return parts[1], parts[2]


def _load_morph_manifest() -> dict[str, Any]:
    path = MORPH_CANDLESTICK_BASE_PATH / MORPH_MANIFEST_FILE_NAME
    if not path.is_file():
        return {"patterns": {}}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise FactorValidationError(f"形态 manifest 读取失败: {exc}") from exc
    return payload if isinstance(payload, dict) else {"patterns": {}}


def _load_available_morph_factors() -> list[str]:
    event_dir = MORPH_CANDLESTICK_BASE_PATH / "events"
    event_paths = sorted(
        {
            *[path.as_posix() for path in event_dir.rglob("merged.parquet")],
            *[path.as_posix() for path in event_dir.rglob("part_*.parquet")],
        }
    ) if event_dir.is_dir() else []
    if event_paths:
        placeholders = ", ".join("?" for _ in event_paths)
        con = duckdb.connect(database=":memory:")
        try:
            rows = con.execute(
                f"""
                SELECT DISTINCT
                    TRIM(CAST(signal_name AS VARCHAR)) AS signal_name,
                    TRIM(CAST(level AS VARCHAR)) AS level
                FROM read_parquet([{placeholders}], union_by_name=true)
                WHERE signal_name IS NOT NULL
                  AND level IS NOT NULL
                  AND TRIM(CAST(signal_name AS VARCHAR)) <> ''
                  AND TRIM(CAST(level AS VARCHAR)) <> ''
                """,
                event_paths,
            ).fetchall()
        finally:
            con.close()
        return sorted({f"morph/{level}/{name}" for name, level in rows})

    patterns = _load_morph_manifest().get("patterns") or {}
    factors = [
        f"morph/{meta.get('level')}/{name}"
        for name, meta in patterns.items()
        if isinstance(meta, dict) and str(meta.get("level") or "").strip() and str(name).strip()
    ]
    return sorted(set(factors))


def _build_morph_factor_labels(morph_factors: list[str]) -> dict[str, str]:
    patterns = _load_morph_manifest().get("patterns") or {}
    labels: dict[str, str] = {}
    for factor_name in morph_factors:
        parts = _parse_morph_factor_name(factor_name)
        if not parts:
            labels[factor_name] = factor_name
            continue
        level, signal_name = parts
        meta = patterns.get(signal_name) or {}
        display_name = str(meta.get("display_name") or signal_name)
        level_label = MORPH_LEVEL_LABELS.get(level, level)
        labels[factor_name] = f"{level_label} / {display_name}"
    return labels


def _build_morph_event_partition_paths(start: pd.Timestamp, end: pd.Timestamp) -> list[str]:
    return _build_month_partition_paths(MORPH_CANDLESTICK_BASE_PATH / "events", start, end)


def _read_morph_factor_frame(
    level: str,
    pattern: str,
    start: pd.Timestamp,
    end: pd.Timestamp,
    codes: list[str],
) -> pd.DataFrame:
    paths = _build_morph_event_partition_paths(start, end)
    if not paths:
        raise FactorValidationNotFoundError(f"未找到形态因子分区: {level}/{pattern}")
    placeholders = ", ".join("?" for _ in paths)
    con = duckdb.connect(database=":memory:")
    try:
        df = con.execute(
            f"""
            SELECT
                UPPER(TRIM(CAST(htsc_code AS VARCHAR))) AS htsc_code,
                CAST(COALESCE(
                    TRY_CAST(start_time AS TIMESTAMP),
                    TO_TIMESTAMP(TRY_CAST(start_time AS BIGINT))
                ) AS DATE) AS time,
                TRY_CAST(value AS DOUBLE) AS value
            FROM read_parquet([{placeholders}], union_by_name=true)
            WHERE htsc_code IS NOT NULL
              AND CAST(level AS VARCHAR) = ?
              AND CAST(signal_name AS VARCHAR) = ?
            """,
            [*paths, level, pattern],
        ).fetchdf()
    finally:
        con.close()
    if df.empty:
        raise FactorValidationNotFoundError(f"形态因子没有可用数据: {level}/{pattern}")
    code_set = set(codes)
    df["htsc_code"] = df["htsc_code"].astype(str).str.strip().str.upper()
    df["time"] = pd.to_datetime(df["time"], errors="coerce").dt.normalize()
    df["value"] = pd.to_numeric(df["value"], errors="coerce")
    df = df[df["htsc_code"].isin(code_set) & df["time"].between(start, end)]
    return (
        df.dropna(subset=["htsc_code", "time"])
        .groupby(["time", "htsc_code"], as_index=False, sort=False)["value"]
        .max()
    )


def _load_available_factors() -> list[str]:
    if not SIGNAL_DAILY_BASE_PATH.exists():
        return []
    names: list[str] = []
    for item in SIGNAL_DAILY_BASE_PATH.iterdir():
        if item.is_dir() and item.name.startswith(FACTOR_DIR_PREFIX):
            name = item.name[len(FACTOR_DIR_PREFIX) :].strip()
            if name:
                names.append(name)
    return sorted(set(names))


def _build_factor_display_label_map(available_factors: list[str]) -> dict[str, str]:
    available_set = set(available_factors)
    label_map: dict[str, str] = {name: name for name in available_factors}
    for display_name, aliases in _FACTOR_DISPLAY_TO_INTERNAL.items():
        if display_name in available_set:
            label_map[display_name] = display_name
        for alias in aliases:
            if alias in available_set and (alias not in label_map or label_map[alias] == alias):
                label_map[alias] = display_name
    return label_map


def _load_pure_technical_factor_labels(base_path: Path) -> dict[str, str]:
    path = Path(base_path) / "_meta" / PURE_TECHNICAL_CATALOG_CACHE_FILE
    if not path.is_file():
        return {}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    labels = payload.get("factor_labels")
    return labels if isinstance(labels, dict) else {}


def _load_factor_catalog(available_factors: list[str]) -> list[dict[str, Any]]:
    available = set(available_factors)
    if not FACTOR_CATALOG_PATH.exists():
        return [{"group_id": "all", "group_name": "全部因子", "children": available_factors}]
    try:
        raw = json.loads(FACTOR_CATALOG_PATH.read_text(encoding="utf-8"))
    except Exception:
        raw = {}
    groups: list[dict[str, Any]] = []
    grouped: set[str] = set()
    for item in raw.get("groups", []) if isinstance(raw, dict) else []:
        if not isinstance(item, dict):
            continue
        children = [str(x).strip() for x in item.get("children", []) if str(x).strip() in available]
        if not children:
            continue
        groups.append(
            {
                "group_id": str(item.get("group_id") or "group").strip(),
                "group_name": str(item.get("group_name") or item.get("group_id") or "未命名").strip(),
                "children": children,
            }
        )
        grouped.update(children)
    ungrouped = [name for name in available_factors if name not in grouped]
    if ungrouped:
        groups.append({"group_id": "ungrouped", "group_name": "未分类", "children": ungrouped})
    if not groups:
        groups.append({"group_id": "all", "group_name": "全部因子", "children": available_factors})
    return groups


def list_factor_validation_factors() -> dict[str, Any]:
    ordinary_factors = _load_available_factors()
    morph_factors = _load_available_morph_factors()
    factors = sorted(set([*ordinary_factors, *morph_factors]))
    groups = _load_factor_catalog(ordinary_factors)
    if morph_factors:
        groups.append({"group_id": "morph", "group_name": "形态面", "children": morph_factors})
    factor_labels = _build_factor_display_label_map(ordinary_factors)
    available = set(ordinary_factors)
    factor_labels.update(
        {
            str(factor_id): str(label)
            for factor_id, label in _load_pure_technical_factor_labels(SIGNAL_DAILY_BASE_PATH).items()
            if str(factor_id) in available and str(label).strip()
        }
    )
    factor_labels.update(_build_morph_factor_labels(morph_factors))
    return {
        "factors": factors,
        "groups": groups,
        "factor_labels": factor_labels,
        "meta": {
            "count": len(factors),
            "base_path": str(SIGNAL_DAILY_BASE_PATH),
            "server_time": int(time.time()),
        },
    }


def _parse_date(value: Any, field_name: str) -> pd.Timestamp:
    if value is None or str(value).strip() == "":
        raise FactorValidationInputError(f"{field_name} 不能为空")
    ts = pd.to_datetime(str(value).strip(), errors="coerce")
    if pd.isna(ts):
        raise FactorValidationInputError(f"{field_name} 日期格式无效")
    return pd.Timestamp(ts).normalize()


def _parse_periods(value: Any) -> list[int]:
    if value is None:
        return list(DEFAULT_PERIODS)
    raw = value if isinstance(value, list) else str(value).split(",")
    periods: list[int] = []
    for item in raw:
        try:
            parsed = int(item)
        except (TypeError, ValueError):
            continue
        if parsed > 0 and parsed not in periods:
            periods.append(parsed)
    return periods or list(DEFAULT_PERIODS)


def _parse_positive_int(value: Any, default: int, field_name: str) -> int:
    if value is None or str(value).strip() == "":
        return default
    try:
        parsed = int(value)
    except (TypeError, ValueError) as exc:
        raise FactorValidationInputError(f"{field_name} 必须是整数") from exc
    if parsed <= 0:
        raise FactorValidationInputError(f"{field_name} 必须大于 0")
    return parsed


def _parse_price_adjust_mode(value: Any) -> str:
    mode = str(value or PRICE_ADJUST_NONE).strip()
    if mode not in ALLOWED_PRICE_ADJUST_MODES:
        raise FactorValidationInputError("price_adjust_mode 仅支持 none/backward_ratio")
    return mode


def _normalize_stock_code(value: Any) -> str:
    return str(value or "").strip().upper()


def _resolve_stock_pool_path(file_name: Any, pool_dir: Path = STOCK_POOL_DIR) -> Path:
    name = str(file_name or "").strip()
    if not name:
        return UNIVERSE_CSV_PATH
    if Path(name).name != name:
        raise FactorValidationInputError("stock_pool_file 只能传文件名，不能包含路径")
    path = (pool_dir / name).resolve()
    root = pool_dir.resolve()
    if root not in path.parents:
        raise FactorValidationInputError("stock_pool_file 不在股票池目录内")
    if path.suffix.lower() not in STOCK_POOL_SUFFIXES:
        raise FactorValidationInputError("股票池文件仅支持 csv/xlsx/xls")
    return path


def list_stock_pool_files(pool_dir: Path = STOCK_POOL_DIR) -> dict[str, Any]:
    if not pool_dir.exists():
        raise FactorValidationNotFoundError(f"股票池目录不存在: {pool_dir}")
    items = []
    for path in sorted(pool_dir.iterdir(), key=lambda item: item.name.lower()):
        if not path.is_file() or path.suffix.lower() not in STOCK_POOL_SUFFIXES:
            continue
        items.append({
            "name": path.name,
            "label": path.stem,
            "extension": path.suffix.lower(),
            "size": path.stat().st_size,
            "mtime": int(path.stat().st_mtime),
            "is_default": path.resolve() == UNIVERSE_CSV_PATH.resolve(),
        })
    return {"root": str(pool_dir), "count": len(items), "items": items}


def _read_universe_file(path: Path) -> pd.DataFrame:
    if not path.exists():
        raise FactorValidationNotFoundError(f"股票池文件不存在: {path}")
    suffix = path.suffix.lower()
    if suffix in {".xlsx", ".xls"}:
        try:
            return pd.read_excel(path)
        except Exception as exc:  # noqa: BLE001
            raise FactorValidationInputError(f"股票池 Excel 读取失败: {path.name} | {exc}") from exc
    if suffix != ".csv":
        raise FactorValidationInputError("股票池文件仅支持 csv/xlsx/xls")
    last_exc: Exception | None = None
    for encoding in CSV_ENCODINGS:
        try:
            return pd.read_csv(path, encoding=encoding)
        except UnicodeDecodeError as exc:
            last_exc = exc
    raise FactorValidationInputError(f"股票池 CSV 编码无法识别: {last_exc}") from last_exc


def _first_existing_column(columns: list[str], candidates: tuple[str, ...]) -> str | None:
    normalized = {str(col).strip().lower(): col for col in columns}
    for candidate in candidates:
        found = normalized.get(candidate.lower())
        if found is not None:
            return found
    return None


def _load_universe_items(path: Path = UNIVERSE_CSV_PATH) -> list[dict[str, str]]:
    df = _read_universe_file(path)
    columns = [str(col).strip() for col in df.columns]
    code_col = _first_existing_column(columns, CODE_COLUMN_CANDIDATES)
    if not code_col:
        raise FactorValidationInputError("股票池文件缺少 stock_code/etf_code/htsc_code/code/股票代码 列")
    name_col = _first_existing_column(columns, NAME_COLUMN_CANDIDATES)

    work = pd.DataFrame({"code": df[code_col].map(_normalize_stock_code)})
    work["name"] = df[name_col].fillna("").astype(str).str.strip() if name_col else ""
    work = work.loc[work["code"].str.contains(STOCK_CODE_RE, regex=True, na=False)]
    work = work.drop_duplicates(subset=["code"], keep="first").sort_values("code")
    items = [{"code": str(row.code), "name": str(row.name)} for row in work.itertuples(index=False)]
    if not items:
        raise FactorValidationNotFoundError("股票池文件没有有效股票代码")
    return items


def list_universe_stocks(
    path: Path = UNIVERSE_CSV_PATH,
    query: str | None = None,
    limit: int | None = None,
) -> dict[str, Any]:
    items = _load_universe_items(path)
    keyword = str(query or "").strip().lower()
    if keyword:
        items = [
            item for item in items
            if keyword in item["code"].lower() or keyword in item["name"].lower()
        ]
    if limit and limit > 0:
        items = items[:limit]
    return {
        "stock_pool": "ALL_A",
        "source": str(path),
        "count": len(items),
        "items": items,
    }


def _load_universe_codes(path: Path = UNIVERSE_CSV_PATH) -> list[str]:
    return [item["code"] for item in _load_universe_items(path)]


def _coerce_payload_codes(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        raw_items = re.split(r"[\s,;，；]+", value)
    elif isinstance(value, (list, tuple, set)):
        raw_items = list(value)
    else:
        raw_items = [value]
    codes: list[str] = []
    seen: set[str] = set()
    for raw in raw_items:
        code = _normalize_stock_code(raw)
        if not STOCK_CODE_RE.match(code) or code in seen:
            continue
        seen.add(code)
        codes.append(code)
    return codes


def resolve_universe_codes(
    payload: dict[str, Any],
    path: Path = UNIVERSE_CSV_PATH,
    pool_dir: Path = STOCK_POOL_DIR,
) -> list[str]:
    selected_path = _resolve_stock_pool_path(payload.get("stock_pool_file"), pool_dir) if payload.get("stock_pool_file") else path
    all_codes = _load_universe_codes(selected_path)
    selected = _coerce_payload_codes(payload.get("stock_codes") or payload.get("stock_code"))
    if not selected:
        return all_codes
    available = set(all_codes)
    codes = [code for code in selected if code in available]
    if not codes:
        raise FactorValidationNotFoundError("选中的股票不在股票池 CSV 中")
    return codes


def _read_factor_frame(factor_name: str, start: pd.Timestamp, end: pd.Timestamp, codes: list[str]) -> pd.DataFrame:
    paths = _build_factor_partition_paths(factor_name, start, end)
    if not paths:
        raise FactorValidationNotFoundError(f"未找到因子分区: {factor_name}")
    placeholders = ", ".join("?" for _ in paths)
    con = duckdb.connect(database=":memory:")
    try:
        df = con.execute(
            f"""
            SELECT
                UPPER(TRIM(CAST(htsc_code AS VARCHAR))) AS htsc_code,
                CAST(COALESCE(TRY_CAST(time AS TIMESTAMP), TO_TIMESTAMP(TRY_CAST(time AS BIGINT))) AS DATE) AS time,
                TRY_CAST(value AS DOUBLE) AS value
            FROM read_parquet([{placeholders}], union_by_name=true)
            WHERE htsc_code IS NOT NULL
            """,
            paths,
        ).fetchdf()
    finally:
        con.close()
    if df.empty:
        raise FactorValidationNotFoundError(f"因子没有可用数据: {factor_name}")
    code_set = set(codes)
    df["htsc_code"] = df["htsc_code"].astype(str).str.strip().str.upper()
    df["time"] = pd.to_datetime(df["time"], errors="coerce").dt.normalize()
    df["value"] = pd.to_numeric(df["value"], errors="coerce")
    df = df[df["htsc_code"].isin(code_set) & df["time"].between(start, end)]
    return df.dropna(subset=["htsc_code", "time"]).drop_duplicates(["time", "htsc_code"], keep="last")


def _read_price_frame(
    start: pd.Timestamp,
    end: pd.Timestamp,
    codes: list[str],
    max_period: int,
    price_adjust_mode: str,
) -> pd.DataFrame:
    price_end = end + pd.Timedelta(days=max_period * 3 + 14)
    paths = _build_month_partition_paths(DAILY_BASE_PATH, start, price_end)
    if not paths:
        raise FactorValidationNotFoundError("未找到日频行情分区")
    placeholders = ", ".join("?" for _ in paths)
    con = duckdb.connect(database=":memory:")
    try:
        df = con.execute(
            f"""
            SELECT
                UPPER(TRIM(CAST(htsc_code AS VARCHAR))) AS htsc_code,
                CAST(time AS DATE) AS time,
                TRY_CAST(close AS DOUBLE) AS close
            FROM read_parquet([{placeholders}], union_by_name=true)
            WHERE htsc_code IS NOT NULL
              AND close IS NOT NULL
            """,
            paths,
        ).fetchdf()
    finally:
        con.close()
    code_set = set(codes)
    df["htsc_code"] = df["htsc_code"].astype(str).str.strip().str.upper()
    df["time"] = pd.to_datetime(df["time"], errors="coerce").dt.normalize()
    df["close"] = pd.to_numeric(df["close"], errors="coerce")
    df = df[df["htsc_code"].isin(code_set)]
    df = df.dropna(subset=["htsc_code", "time", "close"]).drop_duplicates(["time", "htsc_code"], keep="last")
    if df.empty:
        return df
    if price_adjust_mode == PRICE_ADJUST_NONE:
        return df
    adjusted = apply_ohlc_adj_to_price_df(
        df,
        target_codes=codes,
        query_start_date=start.strftime("%Y-%m-%d"),
        query_end_exclusive=(price_end + pd.Timedelta(days=1)).strftime("%Y-%m-%d"),
        adj_mode=price_adjust_mode,
    )
    adjusted["htsc_code"] = adjusted["htsc_code"].astype(str).str.strip().str.upper()
    adjusted["time"] = pd.to_datetime(adjusted["time"], errors="coerce").dt.normalize()
    adjusted["close"] = pd.to_numeric(adjusted["close"], errors="coerce")
    return adjusted.dropna(subset=["htsc_code", "time", "close"]).drop_duplicates(["time", "htsc_code"], keep="last")


def _safe_float(value: Any) -> float | None:
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(parsed):
        return None
    return parsed


def _round_float(value: Any, digits: int = 6) -> float | None:
    parsed = _safe_float(value)
    return None if parsed is None else round(parsed, digits)


def _pearson(x: pd.Series, y: pd.Series) -> float | None:
    valid = pd.DataFrame({"x": x, "y": y}).dropna()
    if len(valid) < 2 or valid["x"].nunique() < 2 or valid["y"].nunique() < 2:
        return None
    return _safe_float(valid["x"].corr(valid["y"], method="pearson"))


def _spearman(x: pd.Series, y: pd.Series) -> float | None:
    valid = pd.DataFrame({"x": x, "y": y}).dropna()
    if len(valid) < 2 or valid["x"].nunique() < 2 or valid["y"].nunique() < 2:
        return None
    return _safe_float(valid["x"].rank(method="average").corr(valid["y"].rank(method="average"), method="pearson"))


def _build_forward_returns(price_df: pd.DataFrame, periods: list[int]) -> pd.DataFrame:
    out_parts: list[pd.DataFrame] = []
    for code, sub in price_df.sort_values(["htsc_code", "time"]).groupby("htsc_code", sort=False):
        tmp = sub[["time", "htsc_code", "close"]].copy().sort_values("time")
        for period in periods:
            tmp[f"ret_{period}"] = tmp["close"].shift(-period) / tmp["close"] - 1.0
        out_parts.append(tmp.drop(columns=["close"]))
    return pd.concat(out_parts, ignore_index=True) if out_parts else pd.DataFrame()


def _quality_metrics(factor_df: pd.DataFrame, universe_size: int) -> dict[str, Any]:
    clean = factor_df.copy()
    clean["is_valid"] = pd.to_numeric(clean["value"], errors="coerce").map(lambda v: bool(pd.notna(v) and math.isfinite(float(v))))
    rows: list[dict[str, Any]] = []
    for ts, sub in clean.groupby("time"):
        valid = pd.to_numeric(sub.loc[sub["is_valid"], "value"], errors="coerce").dropna()
        abnormal_count = 0
        if len(valid) > 0:
            median = valid.median()
            mad = (valid - median).abs().median()
            if pd.notna(mad) and float(mad) > 0:
                lo = median - 5 * mad
                hi = median + 5 * mad
            else:
                lo = valid.quantile(0.001)
                hi = valid.quantile(0.999)
            abnormal_count = int(((valid < lo) | (valid > hi)).sum())
        valid_count = int(len(valid))
        rows.append(
            {
                "date": pd.Timestamp(ts).strftime("%Y-%m-%d"),
                "valid_stock_count": valid_count,
                "coverage": valid_count / universe_size if universe_size else None,
                "abnormal_ratio": abnormal_count / valid_count if valid_count else 0.0,
            }
        )
    if not rows:
        return {"daily": [], "avg_valid_stock_count": 0.0, "avg_coverage": 0.0, "avg_abnormal_ratio": 0.0, "empty_dates": []}
    daily = pd.DataFrame(rows)
    return {
        "daily": rows,
        "avg_valid_stock_count": _round_float(daily["valid_stock_count"].mean(), 2),
        "avg_coverage": _round_float(daily["coverage"].mean(), 6),
        "avg_abnormal_ratio": _round_float(daily["abnormal_ratio"].mean(), 6),
        "empty_dates": daily.loc[daily["valid_stock_count"].eq(0), "date"].tolist(),
    }


def _ic_metrics(panel: pd.DataFrame, periods: list[int], rolling_window: int) -> tuple[list[dict[str, Any]], dict[str, list[dict[str, Any]]], dict[str, list[dict[str, Any]]]]:
    summary: list[dict[str, Any]] = []
    series_by_period: dict[str, list[dict[str, Any]]] = {}
    rolling_by_period: dict[str, list[dict[str, Any]]] = {}
    for period in periods:
        ret_col = f"ret_{period}"
        daily_rows: list[dict[str, Any]] = []
        for ts, sub in panel.dropna(subset=["value", ret_col]).groupby("time"):
            ic = _pearson(sub["value"], sub[ret_col])
            rank_ic = _spearman(sub["value"], sub[ret_col])
            daily_rows.append(
                {
                    "date": pd.Timestamp(ts).strftime("%Y-%m-%d"),
                    "ic": _round_float(ic),
                    "rank_ic": _round_float(rank_ic),
                    "count": int(len(sub)),
                }
            )
        series_df = pd.DataFrame(daily_rows)
        if series_df.empty:
            series_by_period[str(period)] = []
            rolling_by_period[str(period)] = []
            summary.append({"period": period, "ic_mean": None, "rank_ic_mean": None, "icir": None, "win_rate": None, "count": 0})
            continue
        series_df["cum_ic"] = pd.to_numeric(series_df["ic"], errors="coerce").fillna(0.0).cumsum()
        ic_values = pd.to_numeric(series_df["ic"], errors="coerce").dropna()
        rank_values = pd.to_numeric(series_df["rank_ic"], errors="coerce").dropna()
        ic_std = ic_values.std(ddof=1)
        summary.append(
            {
                "period": period,
                "ic_mean": _round_float(ic_values.mean()),
                "rank_ic_mean": _round_float(rank_values.mean()),
                "icir": _round_float(ic_values.mean() / ic_std if len(ic_values) > 1 and ic_std else None),
                "win_rate": _round_float((ic_values > 0).mean() if len(ic_values) else None),
                "count": int(len(ic_values)),
            }
        )
        series_by_period[str(period)] = [
            {
                "date": str(row.date),
                "ic": _round_float(row.ic),
                "rank_ic": _round_float(row.rank_ic),
                "cum_ic": _round_float(row.cum_ic),
                "count": int(row.count),
            }
            for row in series_df.itertuples(index=False)
        ]
        roll = series_df.copy()
        roll["rolling_ic"] = pd.to_numeric(roll["ic"], errors="coerce").rolling(rolling_window, min_periods=2).mean()
        roll["rolling_rank_ic"] = pd.to_numeric(roll["rank_ic"], errors="coerce").rolling(rolling_window, min_periods=2).mean()
        roll["rolling_ic_std"] = pd.to_numeric(roll["ic"], errors="coerce").rolling(rolling_window, min_periods=2).std()
        roll["rolling_icir"] = roll["rolling_ic"] / roll["rolling_ic_std"]
        rolling_by_period[str(period)] = [
            {
                "date": str(row.date),
                "rolling_ic": _round_float(row.rolling_ic),
                "rolling_rank_ic": _round_float(row.rolling_rank_ic),
                "rolling_icir": _round_float(row.rolling_icir),
            }
            for row in roll.itertuples(index=False)
        ]
    return summary, series_by_period, rolling_by_period


def _assign_groups(values: pd.Series, group_count: int) -> pd.Series:
    ranks = values.rank(method="first")
    valid_count = int(values.notna().sum())
    if valid_count <= 0:
        return pd.Series([pd.NA] * len(values), index=values.index)
    groups = ((ranks - 1) / max(valid_count, 1) * group_count).apply(lambda v: int(v) + 1 if pd.notna(v) else pd.NA)
    return groups.clip(upper=group_count)


def _group_returns(panel: pd.DataFrame, periods: list[int], group_count: int) -> dict[str, Any]:
    result: dict[str, Any] = {}
    work = panel.copy()
    work["group"] = work.groupby("time", group_keys=False)["value"].apply(lambda s: _assign_groups(s, group_count))
    for period in periods:
        ret_col = f"ret_{period}"
        groups: list[dict[str, Any]] = []
        for group_id in range(1, group_count + 1):
            sub = work[work["group"].eq(group_id)].dropna(subset=[ret_col])
            daily = sub.groupby("time")[ret_col].mean().sort_index()
            cum = (1.0 + daily.fillna(0.0)).cumprod() - 1.0
            groups.append(
                {
                    "group": group_id,
                    "count": int(len(sub)),
                    "mean_return": _round_float(sub[ret_col].mean()),
                    "series": [
                        {"date": pd.Timestamp(idx).strftime("%Y-%m-%d"), "cum_return": _round_float(value)}
                        for idx, value in cum.items()
                    ],
                }
            )
        result[str(period)] = {"groups": groups}
    return result


def _event_study(panel: pd.DataFrame, periods: list[int], rolling_window: int) -> dict[str, Any]:
    factor_values = pd.to_numeric(panel["value"], errors="coerce")
    non_null = factor_values.dropna()
    is_binary = bool(len(non_null) > 0 and set(non_null.unique()).issubset({0.0, 1.0}))
    work = panel.copy()
    if is_binary:
        events = work[pd.to_numeric(work["value"], errors="coerce") > 0].copy()
        mode = "binary_positive"
    else:
        thresholds = work.groupby("time")["value"].transform(lambda s: pd.to_numeric(s, errors="coerce").quantile(0.8))
        events = work[pd.to_numeric(work["value"], errors="coerce") >= thresholds].copy()
        mode = "continuous_top_20pct"
    summary: list[dict[str, Any]] = []
    rolling: dict[str, list[dict[str, Any]]] = {}
    for period in periods:
        ret_col = f"ret_{period}"
        sub = events.dropna(subset=[ret_col])
        returns = pd.to_numeric(sub[ret_col], errors="coerce").dropna()
        summary.append(
            {
                "period": period,
                "event_count": int(len(returns)),
                "mean_return": _round_float(returns.mean()),
                "median_return": _round_float(returns.median()),
                "win_rate": _round_float((returns > 0).mean() if len(returns) else None),
            }
        )
        daily = sub.groupby("time")[ret_col].mean().sort_index()
        roll = daily.rolling(rolling_window, min_periods=1).mean()
        rolling[str(period)] = [
            {"date": pd.Timestamp(idx).strftime("%Y-%m-%d"), "rolling_mean_return": _round_float(value)}
            for idx, value in roll.items()
        ]
    return {"mode": mode, "summary": summary, "rolling": rolling}


def calculate_factor_validation(
    factor_df: pd.DataFrame,
    price_df: pd.DataFrame,
    universe_codes: list[str],
    factor_name: str,
    start_date: str,
    end_date: str,
    periods: list[int],
    rolling_window: int,
    group_count: int,
    price_adjust_mode: str = PRICE_ADJUST_NONE,
) -> dict[str, Any]:
    if group_count not in ALLOWED_GROUP_COUNTS:
        raise FactorValidationInputError("分组数仅支持 5、8、10、20")
    factor = factor_df.copy()
    price = price_df.copy()
    factor["htsc_code"] = factor["htsc_code"].astype(str).str.strip().str.upper()
    factor["time"] = pd.to_datetime(factor["time"], errors="coerce").dt.normalize()
    factor["value"] = pd.to_numeric(factor["value"], errors="coerce")
    price["htsc_code"] = price["htsc_code"].astype(str).str.strip().str.upper()
    price["time"] = pd.to_datetime(price["time"], errors="coerce").dt.normalize()
    price["close"] = pd.to_numeric(price["close"], errors="coerce")
    returns = _build_forward_returns(price, periods)
    panel = factor.merge(returns, on=["time", "htsc_code"], how="left")
    quality = _quality_metrics(factor, len(set(universe_codes)))
    ic_summary, ic_series, rolling_ic = _ic_metrics(panel, periods, rolling_window)
    group_returns = _group_returns(panel, periods, group_count)
    event_study = _event_study(panel, periods, rolling_window)
    return {
        "quality": quality,
        "ic_summary": ic_summary,
        "ic_series": ic_series,
        "rolling_ic": rolling_ic,
        "group_returns": group_returns,
        "event_study": event_study,
        "meta": {
            "factor": factor_name,
            "stock_pool": "ALL_A",
            "start_date": start_date,
            "end_date": end_date,
            "periods": periods,
            "rolling_window": rolling_window,
            "group_count": group_count,
            "price_adjust_mode": price_adjust_mode,
            "factor_rows": int(len(factor)),
            "price_rows": int(len(price)),
            "server_time": int(time.time()),
        },
    }


def run_factor_validation(payload: dict[str, Any]) -> dict[str, Any]:
    factor_name = str(payload.get("factor") or "").strip()
    if not factor_name:
        raise FactorValidationInputError("factor 不能为空")
    end = _parse_date(payload.get("end_date") or datetime.now().strftime("%Y-%m-%d"), "end_date")
    default_start = (end - pd.DateOffset(years=3)).strftime("%Y-%m-%d")
    start = _parse_date(payload.get("start_date") or default_start, "start_date")
    if start > end:
        raise FactorValidationInputError("start_date 不能大于 end_date")
    periods = _parse_periods(payload.get("periods"))
    rolling_window = _parse_positive_int(payload.get("rolling_window"), 60, "rolling_window")
    group_count = _parse_positive_int(payload.get("group_count"), 5, "group_count")
    price_adjust_mode = _parse_price_adjust_mode(payload.get("price_adjust_mode"))
    if group_count not in ALLOWED_GROUP_COUNTS:
        raise FactorValidationInputError("group_count 仅支持 5、8、10、20")
    codes = resolve_universe_codes(payload)
    morph_parts = _parse_morph_factor_name(factor_name)
    factor_df = (
        _read_morph_factor_frame(*morph_parts, start, end, codes)
        if morph_parts
        else _read_factor_frame(factor_name, start, end, codes)
    )
    price_df = _read_price_frame(start, end, codes, max(periods), price_adjust_mode)
    if factor_df.empty:
        raise FactorValidationNotFoundError("所选股票池和时间段内没有因子数据")
    if price_df.empty:
        raise FactorValidationNotFoundError("所选股票池和时间段内没有行情数据")
    result = calculate_factor_validation(
        factor_df=factor_df,
        price_df=price_df,
        universe_codes=codes,
        factor_name=factor_name,
        start_date=start.strftime("%Y-%m-%d"),
        end_date=end.strftime("%Y-%m-%d"),
        periods=periods,
        rolling_window=rolling_window,
        group_count=group_count,
        price_adjust_mode=price_adjust_mode,
    )
    result["meta"]["selected_stock_count"] = len(codes)
    stock_pool_file = str(payload.get("stock_pool_file") or "").strip()
    if stock_pool_file:
        result["meta"]["stock_pool"] = stock_pool_file
        result["meta"]["stock_pool_file"] = stock_pool_file
    if _coerce_payload_codes(payload.get("stock_codes") or payload.get("stock_code")):
        result["meta"]["stock_pool"] = "SELECTED_CSV"
    return result


def _record_path(record_id: str, records_dir: Path = RECORDS_DIR) -> Path:
    safe_id = re.sub(r"[^0-9A-Za-z_-]", "", str(record_id or "").strip())
    if not safe_id:
        raise FactorValidationInputError("记录 id 无效")
    return records_dir / f"{safe_id}.json"


def save_factor_validation_record(payload: dict[str, Any], records_dir: Path = RECORDS_DIR) -> dict[str, Any]:
    records_dir.mkdir(parents=True, exist_ok=True)
    record_id = str(payload.get("id") or uuid.uuid4().hex[:16])
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    record = dict(payload)
    record["id"] = record_id
    record["created_at"] = str(payload.get("created_at") or now)
    path = _record_path(record_id, records_dir)
    path.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
    return record


def list_factor_validation_records(records_dir: Path = RECORDS_DIR) -> dict[str, Any]:
    records_dir.mkdir(parents=True, exist_ok=True)
    items: list[dict[str, Any]] = []
    for path in sorted(records_dir.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True):
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            continue
        if isinstance(payload, dict):
            items.append(payload)
        if len(items) >= MAX_RECORD_ITEMS:
            break
    return {"items": items, "meta": {"count": len(items), "records_dir": str(records_dir), "server_time": int(time.time())}}


def delete_factor_validation_record(record_id: str, records_dir: Path = RECORDS_DIR) -> dict[str, Any]:
    path = _record_path(record_id, records_dir)
    if not path.exists():
        raise FactorValidationNotFoundError("记录不存在")
    path.unlink()
    return {"deleted": True, "id": record_id}
