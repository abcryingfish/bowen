# -*- coding: utf-8 -*-
"""ZXW策略技术因子生成脚本。

本文件由同名 notebook 按 cell 顺序机械转换生成，业务逻辑保持不变。
运行前请确认 D:\\database 相关数据路径可用；脚本会按原 notebook 逻辑读写因子数据。
"""

try:
    from IPython.display import display
except Exception:
    def display(obj=None, *args, **kwargs):
        if obj is not None:
            print(obj)


# %% cell 1
import duckdb
import pandas as pd
from typing import Optional, Iterable
import numpy as np
import os
import re
import json
import importlib
import subprocess
import time
import uuid
import sys
from pathlib import Path
from datetime import datetime, timedelta
import polars as pl

# 直接运行本文件时sys.path仅含ZXW因子目录；盘前以包名写入的Numba缓存
# 反序列化还需要导入ZXW因子.*。追加工程根，不覆盖site-packages优先级。
_project_root = str(Path(__file__).resolve().parents[1])
if _project_root not in sys.path:
    sys.path.append(_project_root)

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

from MACD因子 import get_factor_lookback_config as get_macd_lookback_config
from KDJ因子 import get_factor_lookback_config as get_kdj_lookback_config
from 抄底因子 import get_factor_lookback_config as get_bottom_fishing_lookback_config
from 洪抄底 import get_factor_lookback_config as get_hong_bottom_fishing_lookback_config
from RSI import get_factor_lookback_config as get_rsi_lookback_config
from OBV因子 import get_factor_lookback_config as get_obv_lookback_config
from 唐奇安下通道 import get_factor_lookback_config as get_donchian_lower_lookback_config
from 动态波动率通道 import get_factor_lookback_config as get_dynamic_volatility_channel_lookback_config
from V2信号波峰波谷 import (
    FACTOR_ID as V2_PEAK_VALLEY_SIGNAL_FACTOR_ID,
    build_v2_peak_valley_signal_bundle,
    get_factor_lookback_config as get_v2_peak_valley_signal_lookback_config,
    plan_v2_peak_valley_signal_refresh,
)
from 筹码结构因子 import get_factor_lookback_config as get_chip_structure_lookback_config
from 新HL占比 import get_factor_lookback_config as get_new_hl_ratio_lookback_config
from 布林带策略 import get_factor_lookback_config as get_boll_strategy_lookback_config
from 次买入信号_独立全量 import get_factor_lookback_config as get_total_buy_signal_lookback_config
from 总卖出信号 import get_factor_lookback_config as get_total_sell_signal_lookback_config
from 卖出MACD import get_factor_lookback_config as get_macd_sell_lookback_config
from 总卖出信号测试 import get_factor_lookback_config as get_total_sell_pair_test_lookback_config
from 卖出因子_量能 import get_factor_lookback_config as get_sell_factor_volume_lookback_config
import 卖出因子_无量能过滤 as sell_no_volume
import 个股行业背离卖出 as stock_industry_divergence
import 个股行业独立上涨卖出 as stock_industry_independent_rise
from 均线因子 import get_factor_lookback_config as get_moving_average_lookback_config
from 均线因子 import build_ma_class_zxw_bundle
from 放量下跌因子 import get_factor_lookback_config as get_volume_drop_lookback_config
from 通达信强底信号 import get_factor_lookback_config as get_tdx_bottom_alert_lookback_config
from 板块动量策略常用因子 import get_factor_lookback_config as get_momentum_common_lookback_config
from 股票动量风格评分 import get_factor_lookback_config as get_stock_momentum_style_lookback_config
from 低波因子 import get_factor_lookback_config as get_low_volatility_lookback_config
from 股票低波风格评分 import get_factor_lookback_config as get_stock_low_volatility_style_lookback_config
from 流动性因子 import get_factor_lookback_config as get_liquidity_lookback_config
from 股票流动性综合评分 import get_factor_lookback_config as get_stock_liquidity_composite_lookback_config
from 股票市场数据因子 import get_factor_lookback_config as get_stock_market_data_lookback_config
from 股票纯市值风格评分 import get_factor_lookback_config as get_stock_size_style_pure_lookback_config
from 股票基本面原始因子 import get_factor_lookback_config as get_stock_fundamental_raw_lookback_config
from 股票价值标准化因子 import get_factor_lookback_config as get_stock_value_normalized_lookback_config
from 股票价值模型综合评分 import get_factor_lookback_config as get_stock_value_model_lookback_config
from 股票价值模型行业标准化评分 import get_factor_lookback_config as get_stock_value_model_industry_normalized_lookback_config
from 股票价值模型多板块标准化评分 import get_factor_lookback_config as get_stock_value_model_multi_board_normalized_lookback_config
from 股票成长原始因子 import get_factor_lookback_config as get_stock_growth_raw_lookback_config
from 股票成长标准化因子 import get_factor_lookback_config as get_stock_growth_normalized_lookback_config
from 股票成长行业标准化因子 import get_factor_lookback_config as get_stock_growth_industry_normalized_lookback_config
from 股票成长多板块标准化因子 import get_factor_lookback_config as get_stock_growth_multi_board_normalized_lookback_config
from 股票红利原始因子 import get_factor_lookback_config as get_stock_dividend_raw_lookback_config
from 股票红利标准化因子 import get_factor_lookback_config as get_stock_dividend_normalized_lookback_config
from MACD因子 import build_d_class_factor_bundle
from KDJ因子 import build_kdj_factor_bundle
from 抄底因子 import build_bottom_fishing_factor_bundle
from 洪抄底 import build_bottom_fishing_factor_bundle as build_hong_bottom_fishing_factor_bundle
from RSI import build_rsi_factor_bundle
from OBV因子 import build_obv_factor_bundle
from 唐奇安下通道 import build_donchian_lower_channel_factor_bundle
from 动态波动率通道 import build_dynamic_volatility_channel_factor_bundle
from 筹码结构因子 import build_chip_structure_factor_bundle, clear_chip_structure_bundle_cache
from 新HL占比 import build_new_hl_ratio_factor_bundle
from 布林带策略 import build_boll_strategy_factor_bundle
from 次买入信号_独立全量 import build_total_buy_signal_bundle
from 总卖出信号 import build_total_sell_signal_bundle
from 卖出MACD import build_macd_sell_factor_bundle
from 总卖出信号测试 import build_total_sell_pair_test_bundle
from 卖出因子_量能 import build_sell_factor_volume_bundle
from 均线因子 import build_moving_average_factor_bundle
from 放量下跌因子 import build_volume_drop_factor_bundle
from 通达信强底信号 import build_tdx_bottom_alert_bundle
from 板块动量策略常用因子 import (
    build_industry_factor_bundle,
    build_momentum_factor_bundle,
    commit_sector_aggregate_state,
    discard_pending_sector_aggregate_state,
)
from 股票动量风格评分 import (
    FACTOR_NAME_MAP as MOMENTUM_STYLE_FACTOR_NAME_MAP,
    build_stock_momentum_style_bundle,
)
from 低波因子 import build_low_volatility_factor_bundle
from 股票低波风格评分 import (
    FACTOR_NAME_MAP as LOW_VOLATILITY_STYLE_FACTOR_NAME_MAP,
    build_stock_low_volatility_style_bundle,
)
from 流动性因子 import build_liquidity_factor_bundle
from 股票流动性综合评分 import (
    FACTOR_NAME_MAP as LIQUIDITY_COMPOSITE_FACTOR_NAME_MAP,
    build_stock_liquidity_composite_bundle,
)
from 股票市场数据因子 import build_stock_market_data_factor_bundle
from 股票纯市值风格评分 import (
    FACTOR_NAME_MAP as SIZE_STYLE_PURE_FACTOR_NAME_MAP,
    build_stock_size_style_pure_bundle,
)
from 股票基本面原始因子 import build_stock_fundamental_raw_factor_bundle
from 股票价值标准化因子 import (
    DERIVED_FACTOR_NAME_MAP as VALUE_NORMALIZED_FACTOR_NAME_MAP,
    build_stock_value_normalized_factor_bundle,
)
from 股票价值模型综合评分 import (
    FACTOR_NAME_MAP as VALUE_MODEL_FACTOR_NAME_MAP,
    MODEL_START_DATE as VALUE_MODEL_START_DATE,
    build_stock_value_model_composite_score_bundle,
)
from 股票价值模型行业标准化评分 import (
    FACTOR_NAME_MAP as VALUE_MODEL_INDUSTRY_NORMALIZED_FACTOR_NAME_MAP,
    MODEL_START_DATE as VALUE_MODEL_INDUSTRY_NORMALIZED_START_DATE,
    build_stock_value_model_industry_normalized_score_bundle,
)
from 股票价值模型多板块标准化评分 import (
    FACTOR_NAME_MAP as VALUE_MODEL_MULTI_BOARD_NORMALIZED_FACTOR_NAME_MAP,
    MODEL_START_DATE as VALUE_MODEL_MULTI_BOARD_NORMALIZED_START_DATE,
    build_stock_value_model_multi_board_normalized_score_bundle,
)
from 股票成长原始因子 import build_stock_growth_raw_factor_bundle
from 股票成长标准化因子 import (
    DERIVED_FACTOR_NAME_MAP as GROWTH_NORMALIZED_FACTOR_NAME_MAP,
    build_stock_growth_normalized_factor_bundle,
)
from 股票成长行业标准化因子 import (
    FACTOR_NAME_MAP as GROWTH_INDUSTRY_NORMALIZED_FACTOR_NAME_MAP,
    MODEL_START_DATE as GROWTH_INDUSTRY_NORMALIZED_START_DATE,
    build_stock_growth_industry_normalized_factor_bundle,
)
from 股票成长多板块标准化因子 import (
    FACTOR_NAME_MAP as GROWTH_MULTI_BOARD_NORMALIZED_FACTOR_NAME_MAP,
    MODEL_START_DATE as GROWTH_MULTI_BOARD_NORMALIZED_START_DATE,
    build_stock_growth_multi_board_normalized_factor_bundle,
)
from 股票红利原始因子 import build_stock_dividend_raw_factor_bundle
from 股票红利标准化因子 import (
    DERIVED_FACTOR_NAME_MAP as DIVIDEND_NORMALIZED_FACTOR_NAME_MAP,
    build_stock_dividend_normalized_factor_bundle,
)
from 纯技术面因子_bundle import (
    RETIRED_FACTOR_IDS,
    get_factor_lookback_config as get_pure_technical_lookback_config,
    iter_pure_technical_factor_bundles,
)
from 因子热缓存管理 import (
    update_factor_cache_manifest, IndependentFactorState,
    factor_prefix_provenance, assert_factor_prefix_unchanged, factor_implementation_signature,
    load_independent_input_contract,commit_independent_input_contract,market_input_prefixes,
    compute_numerical_checkpoint, numeric_checkpoint_signature, freeze_factor_payload,
    load_factor_production_scope, factor_production_scope_summary,
    run_resumable_factor_batch, resume_input_digest, FactorResumeJournal,
    clear_completed_factor_resume_journals,
)
from valid_bar_utils import compute_bundles_with_valid_bar
from peak_valley_expost_annotation_v2 import (
    V2_FACTOR_NAME_MAP,
    build_peak_valley_expost_v2_label_bundle,
    plan_peak_valley_v2_refresh,
)
BASE_PATH = r"D:\database\stock_basic_data_daily"   # 配置：股票日频数据根目录（只保留 year/month 分区）
INDEX_BASE_PATH = r"D:\database\index_data_daily"   # 指数日频数据根目录
ETF_BASE_PATH = r"D:\database\ETF_basic_data_daily"   # ETF 日频数据根目录
MARKET_DAILY_SOURCE_PATHS = [BASE_PATH, INDEX_BASE_PATH, ETF_BASE_PATH]
VIEW_NAME = "stock_day_merged"
PEAK_VALLEY_V2_LABEL_OUTPUT_BASE_DIR = r"D:\database\signal_daily_label"

# =========================
# 运行参数（统一入口）
# =========================
RUN_MODE = "auto"  # 固定自动模式：按缺失检测补写，不做人工 full/incremental 切换
# 仅配置起点；终点固定为运行当天的本机日历日（无需再填 END_DATE）
START_DATE = "2010-01-01"
# 已有正常因子的累计零点来自2010年历史。写入范围不能截断递推预热：
# OBV等若改从2016年初始化，会把此前正确历史与后续增量接成两套零点。
FULL_HISTORY_START_DATE = "2010-01-01"

# None 表示全市场（自动排除 .YKRS）。可通过环境变量
# ZXW_TARGET_CODES（逗号分隔）限制单次增量批次，供大范围修复时分批运行。
TARGET_CODES: Optional[list[str]] = None

# 选择需要执行的因子文件（bundle）
# 默认全量启用：一次性补齐全部因子
SELECTED_BUNDLES = [
    "stock_industry_independent_rise",
    "sell_factor_no_volume_filter",
    "stock_industry_divergence",
    "macd",
    "kdj",
    "bottom_fishing",
    "hong_bottom_fishing",
    "rsi",
    "obv",
    "donchian_lower",
    "dynamic_volatility_channel",
    "v2_peak_valley_signal",
    "chip_structure",
    "new_hl_ratio",
    "boll_strategy",
    "total_buy_signal",
    "total_sell_signal",
    "macd_sell",
    "total_sell_pair_test",
    "sell_factor_volume",
    "moving_average",
    "volume_drop",
    "tdx_bottom_alert",
    "momentum_common",
    "stock_momentum_style",
    "low_volatility",
    "stock_low_volatility_style_score",
    "liquidity",
    "stock_liquidity_composite",
    "stock_market_data",
    "stock_size_style_pure",
    "stock_fundamental_raw",
    "stock_value_normalized",
    "stock_value_model",
    "stock_value_model_industry_normalized",
    "stock_value_model_multi_board_normalized",
    "stock_growth_raw",
    "stock_growth_normalized",
    "stock_growth_industry_normalized",
    "stock_growth_multi_board_normalized",
    "stock_dividend_raw",
    "stock_dividend_normalized",
    "pure_technical",
]

# 独立下载脚本维护、但仍属于统一日频因子契约的外部因子。
# 这里复制稳定 ID 映射，避免主生成器反向依赖工具脚本。
EXTERNAL_MANAGED_FACTOR_NAME_MAP = {
    "历史人气排名": "history_rank",
    "历史排名变化": "history_rank_change",
    "历史排名变化排名": "history_rank_change_rank",
    "人气热度分数": "hot_rank_score",
    "当日排名变化": "daily_rank_change",
    "小时排名变化": "hourly_rank_change",
    "市场股票总数": "market_stock_count",
    "新粉丝占比变化": "new_uid_change_rank",
    "新粉丝占比（%）": "new_uid_rate",
    "老粉丝占比变化": "old_uid_change_rank",
    "老粉丝占比（%）": "old_uid_rate",
}

# 可选：仅回补指定因子；None 表示按已启用 bundle 的全部因子自动补写
TARGET_FACTORS: Optional[list[str]] = None


def _parse_env_list(name: str) -> list[str] | None:
    raw = os.environ.get(name)
    if raw is None:
        return None
    return [token.strip() for token in raw.split(",") if token.strip()]


_repair_start_raw = os.environ.get("ZXW_REPAIR_START_DATE", "").strip()
_repair_end_raw = os.environ.get("ZXW_REPAIR_END_DATE", "").strip()
if bool(_repair_start_raw) != bool(_repair_end_raw):
    raise ValueError("ZXW_REPAIR_START_DATE 与 ZXW_REPAIR_END_DATE 必须同时设置")
REPAIR_MODE = bool(_repair_start_raw)
REPAIR_START_DATE = _repair_start_raw if REPAIR_MODE else None
REPAIR_END_DATE = _repair_end_raw if REPAIR_MODE else None

_env_selected_bundles = _parse_env_list("ZXW_REPAIR_BUNDLES")
if _env_selected_bundles is not None:
    SELECTED_BUNDLES = [bundle.lower() for bundle in _env_selected_bundles]
_env_target_factors = _parse_env_list("ZXW_REPAIR_FACTORS")
if _env_target_factors is not None:
    TARGET_FACTORS = _env_target_factors
_env_target_codes = _parse_env_list("ZXW_TARGET_CODES")
if _env_target_codes is not None:
    TARGET_CODES = [code.upper() for code in _env_target_codes]
SCOPED_RUN = bool(
    REPAIR_MODE
    or _env_selected_bundles is not None
    or _env_target_factors is not None
    or _env_target_codes is not None
)
if SCOPED_RUN:
    # 历史/子集运行只消费现有筹码状态，禁止把部分代码或旧日期提交成
    # 全局 latest。无状态续算会按当前批次完整输入 bootstrap。
    os.environ["ZXW_CHIP_STATE_CACHE"] = "0"

LOOKBACK_BUFFER_DAYS = 20
# 历史补齐时单个执行计划的最大计算跨度；只切分计算，不改变因子写入范围。
MAX_COMPUTE_WINDOW_YEARS = 2
CHIP_CODE_BATCH_SIZE = 200
PURE_TECHNICAL_CODE_BATCH_SIZE = int(os.environ.get("ZXW_PURE_CODE_BATCH_SIZE", "0"))
# 200 只股票的正常预热窗口需要超过默认 50000 cells，才能首次生成持久化状态。
os.environ.setdefault("ZXW_CHIP_STATE_BOOTSTRAP_MAX_CELLS", str(CHIP_CODE_BATCH_SIZE * 1500))

BUNDLE_LOOKBACK_LOADERS = {
    "sell_factor_no_volume_filter": sell_no_volume.get_factor_lookback_config,
    "stock_industry_divergence": stock_industry_divergence.get_factor_lookback_config,
    "stock_industry_independent_rise": stock_industry_independent_rise.get_factor_lookback_config,
    "macd": get_macd_lookback_config,
    "kdj": get_kdj_lookback_config,
    "bottom_fishing": get_bottom_fishing_lookback_config,
    "hong_bottom_fishing": get_hong_bottom_fishing_lookback_config,
    "rsi": get_rsi_lookback_config,
    "obv": get_obv_lookback_config,
    "donchian_lower": get_donchian_lower_lookback_config,
    "dynamic_volatility_channel": get_dynamic_volatility_channel_lookback_config,
    "v2_peak_valley_signal": get_v2_peak_valley_signal_lookback_config,
    "chip_structure": get_chip_structure_lookback_config,
    "new_hl_ratio": get_new_hl_ratio_lookback_config,
    "boll_strategy": get_boll_strategy_lookback_config,
    "total_buy_signal": get_total_buy_signal_lookback_config,
    "total_sell_signal": get_total_sell_signal_lookback_config,
    "macd_sell": get_macd_sell_lookback_config,
    "total_sell_pair_test": get_total_sell_pair_test_lookback_config,
    "sell_factor_volume": get_sell_factor_volume_lookback_config,
    "moving_average": get_moving_average_lookback_config,
    "volume_drop": get_volume_drop_lookback_config,
    "tdx_bottom_alert": get_tdx_bottom_alert_lookback_config,
    "momentum_common": get_momentum_common_lookback_config,
    "stock_momentum_style": get_stock_momentum_style_lookback_config,
    "low_volatility": get_low_volatility_lookback_config,
    "stock_low_volatility_style_score": get_stock_low_volatility_style_lookback_config,
    "liquidity": get_liquidity_lookback_config,
    "stock_liquidity_composite": get_stock_liquidity_composite_lookback_config,
    "stock_market_data": get_stock_market_data_lookback_config,
    "stock_size_style_pure": get_stock_size_style_pure_lookback_config,
    "stock_fundamental_raw": get_stock_fundamental_raw_lookback_config,
    "stock_value_normalized": get_stock_value_normalized_lookback_config,
    "stock_value_model": get_stock_value_model_lookback_config,
    "stock_value_model_industry_normalized": get_stock_value_model_industry_normalized_lookback_config,
    "stock_value_model_multi_board_normalized": get_stock_value_model_multi_board_normalized_lookback_config,
    "stock_growth_raw": get_stock_growth_raw_lookback_config,
    "stock_growth_normalized": get_stock_growth_normalized_lookback_config,
    "stock_growth_industry_normalized": get_stock_growth_industry_normalized_lookback_config,
    "stock_growth_multi_board_normalized": get_stock_growth_multi_board_normalized_lookback_config,
    "stock_dividend_raw": get_stock_dividend_raw_lookback_config,
    "stock_dividend_normalized": get_stock_dividend_normalized_lookback_config,
    "pure_technical": get_pure_technical_lookback_config,
}

BUNDLE_MODULE_NAMES = {
    "sell_factor_no_volume_filter": "卖出因子_无量能过滤",
    "stock_industry_divergence": "个股行业背离卖出",
    "stock_industry_independent_rise": "个股行业独立上涨卖出",
    "macd": "MACD因子",
    "kdj": "KDJ因子",
    "bottom_fishing": "抄底因子",
    "hong_bottom_fishing": "洪抄底",
    "rsi": "RSI",
    "obv": "OBV因子",
    "donchian_lower": "唐奇安下通道",
    "dynamic_volatility_channel": "动态波动率通道",
    "v2_peak_valley_signal": "V2信号波峰波谷",
    "chip_structure": "筹码结构因子",
    "new_hl_ratio": "新HL占比",
    "boll_strategy": "布林带策略",
    "total_buy_signal": "次买入信号_独立全量",
    "total_sell_signal": "总卖出信号",
    "macd_sell": "卖出MACD",
    "total_sell_pair_test": "总卖出信号测试",
    "sell_factor_volume": "卖出因子_量能",
    "moving_average": "均线因子",
    "volume_drop": "放量下跌因子",
    "tdx_bottom_alert": "通达信强底信号",
    "momentum_common": "板块动量策略常用因子",
    "stock_momentum_style": "股票动量风格评分",
    "low_volatility": "低波因子",
    "stock_low_volatility_style_score": "股票低波风格评分",
    "liquidity": "流动性因子",
    "stock_liquidity_composite": "股票流动性综合评分",
    "stock_market_data": "股票市场数据因子",
    "stock_size_style_pure": "股票纯市值风格评分",
    "stock_fundamental_raw": "股票基本面原始因子",
    "stock_value_normalized": "股票价值标准化因子",
    "stock_value_model": "股票价值模型综合评分",
    "stock_value_model_industry_normalized": "股票价值模型行业标准化评分",
    "stock_value_model_multi_board_normalized": "股票价值模型多板块标准化评分",
    "stock_growth_raw": "股票成长原始因子",
    "stock_growth_normalized": "股票成长标准化因子",
    "stock_growth_industry_normalized": "股票成长行业标准化因子",
    "stock_growth_multi_board_normalized": "股票成长多板块标准化因子",
    "stock_dividend_raw": "股票红利原始因子",
    "stock_dividend_normalized": "股票红利标准化因子",
    "pure_technical": "纯技术面因子_bundle",
}

AUTO_PLAN_FROM_FACTOR_LIBRARY = True
FACTOR_LIBRARY_BASE_DIR = r"D:\database\signal_daily"
CATALOG_CACHE_PATH = os.path.join(FACTOR_LIBRARY_BASE_DIR, "_meta", "bundle_factor_catalog_cache.json")
POST_WRITE_DERIVED_BUNDLES = {
    "sell_factor_no_volume_filter",
    "stock_industry_divergence",
    "stock_industry_independent_rise",
    "stock_momentum_style",
    "stock_low_volatility_style_score",
    "stock_liquidity_composite",
    "stock_size_style_pure",
    "stock_value_normalized",
    "stock_value_model",
    "stock_value_model_industry_normalized",
    "stock_value_model_multi_board_normalized",
    "stock_growth_normalized",
    "stock_growth_industry_normalized",
    "stock_growth_multi_board_normalized",
    "stock_dividend_normalized",
}

# 行业因子输出代码为 .THS 行业代码，不参与股票行情代码覆盖率检查。
NON_STOCK_FACTOR_KEYS = {
    "sector_volatility_zscore_20d_252d",
    "sector_return_zscore_8d_252d",
    "sector_ewma_rms_zscore_252d",
    "industry_pb_percentile_3y_mcap",
    "industry_pb_percentile_3y_median",
    "industry_pb_percentile_mcap",
    "industry_pb_percentile_median",
    "industry_profit_yoy_mcap",
    "industry_profit_yoy_median",
}

SECTOR_MARKET_FACTOR_KEYS = {
    "momentum_5d",
    "momentum_20d",
    "momentum_60d",
    "momentum_120d",
    "momentum_252d",
    "pure_momentum",
    "pure_momentum_60d",
    "pure_momentum_252d",
    "close_above_ma60",
    "annual_vol_60d",
}
SECTOR_ONLY_MARKET_FACTOR_KEYS = {
    "sector_volatility_zscore_20d_252d",
    "sector_return_zscore_8d_252d",
    "sector_ewma_rms_zscore_252d",
}
SECTOR_AGGREGATE_FACTOR_KEYS = {
    "industry_pb_percentile_3y_mcap",
    "industry_pb_percentile_3y_median",
    "industry_pb_percentile_mcap",
    "industry_pb_percentile_median",
    "industry_profit_yoy_mcap",
    "industry_profit_yoy_median",
}

# 行业聚合因子的输出代码是 .THS；计算输入仍需使用股票成分代码。
THS_ONLY_FACTOR_KEYS = set(SECTOR_AGGREGATE_FACTOR_KEYS)
STOCK_ONLY_FACTOR_KEYS = {
    "tdx_signal_a",  # 集中总信号：直接依赖个股筹码，不适用于指数/ETF/板块。
    "tdx_signal_b",  # 筹码峰信号：直接依赖个股筹码。
    "total_market_value",
    "floating_market_value",
    "free_float_market_value",
    "ln_free_float_market_value",
    "turnover_rate",
    "avg_trading_value_20d",
    "avg_trading_value_60d",
    "avg_turnover_20d",
    "avg_turnover_60d",
    "amihud_20d",
    "trading_value_volatility_20d",
    "zero_trading_value_ratio_20d",
    "annual_vol_20d",
    "annual_vol_60d",
    "annual_vol_252d",
    "downside_vol_20d",
    "downside_vol_60d",
    "max_drawdown_60d",
    "atr_volatility_14d",
    "volatility_ratio_20_60d",
    "return_on_equity_ttm",
    "sales_gross_margin_ttm",
    "operating_cashflow_to_revenue_ttm",
    "debt_to_asset_ratio",
    "revenue_cagr_3y_ttm",
    "revenue_growth_yoy_ttm",
    "operating_profit_growth_yoy_ttm",
    "adjusted_net_profit_growth_yoy_ttm",
    "basic_eps_growth_yoy_ttm",
    "operating_cashflow_growth_yoy_ttm",
    "revenue_growth_acceleration_ttm",
    "adjusted_net_profit_growth_acceleration_ttm",
    "return_on_equity_change_yoy_ttm",
    "sales_gross_margin_change_yoy_ttm",
    "research_expense_growth_yoy_ttm",
    "research_expense_to_revenue_ttm",
    "price_to_book_ratio",
    "cash_dividend_per_share_ttm_adjusted",
    "realized_dividend_yield_ttm",
    "cash_dividend_event_count_3y",
    "cash_dividend_active_year_ratio_5y",
    "cash_dividend_consecutive_years",
    "cash_dividend_cagr_3y",
    "cash_dividend_cut_count_5y",
}
STOCK_ONLY_FACTOR_KEYS.update(GROWTH_NORMALIZED_FACTOR_NAME_MAP.values())
STOCK_ONLY_FACTOR_KEYS.add(sell_no_volume.FACTOR_ID)
STOCK_ONLY_FACTOR_KEYS.add(stock_industry_divergence.FACTOR_ID)
STOCK_ONLY_FACTOR_KEYS.update(stock_industry_independent_rise.FACTOR_IDS)
STOCK_ONLY_FACTOR_KEYS.update(DIVIDEND_NORMALIZED_FACTOR_NAME_MAP.values())
STOCK_ONLY_FACTOR_KEYS.update(VALUE_NORMALIZED_FACTOR_NAME_MAP.values())
STOCK_ONLY_FACTOR_KEYS.update(VALUE_MODEL_FACTOR_NAME_MAP.values())
STOCK_ONLY_FACTOR_KEYS.update(SIZE_STYLE_PURE_FACTOR_NAME_MAP.values())
STOCK_ONLY_FACTOR_KEYS.update(MOMENTUM_STYLE_FACTOR_NAME_MAP.values())
STOCK_ONLY_FACTOR_KEYS.update(LOW_VOLATILITY_STYLE_FACTOR_NAME_MAP.values())
STOCK_ONLY_FACTOR_KEYS.update(LIQUIDITY_COMPOSITE_FACTOR_NAME_MAP.values())
SECTOR_OUTPUT_FACTOR_KEYS = THS_ONLY_FACTOR_KEYS | SECTOR_ONLY_MARKET_FACTOR_KEYS
BATCH_WATERMARK_FILE = "factor_batch_watermark.json"


def _batch_watermark_path(base_dir: str) -> Path:
    return Path(base_dir) / "_meta" / BATCH_WATERMARK_FILE


def _load_batch_watermark(base_dir: str) -> dict[str, object] | None:
    path = _batch_watermark_path(base_dir)
    if not path.is_file():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"整批完成水位文件无效: {path}") from exc
    if not isinstance(payload, dict):
        raise ValueError(f"整批完成水位必须是 JSON 对象: {path}")
    return payload


def _get_batch_complete_date(base_dir: str) -> pd.Timestamp | None:
    payload = _load_batch_watermark(base_dir)
    if payload is None:
        return None
    if payload.get("status") != "complete":
        raise ValueError("整批完成水位 status 必须为 complete")
    raw_date = payload.get("last_complete_date")
    try:
        complete_date = pd.Timestamp(raw_date).floor("D")
    except (TypeError, ValueError) as exc:
        raise ValueError("整批完成水位 last_complete_date 无效") from exc
    if pd.isna(complete_date):
        raise ValueError("整批完成水位 last_complete_date 无效")
    return complete_date


def _write_batch_watermark_atomic(base_dir: str, payload: dict[str, object]) -> Path:
    path = _batch_watermark_path(base_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = path.parent / f".{path.stem}.{os.getpid()}.tmp"
    try:
        temp_path.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        os.replace(temp_path, path)
    finally:
        if temp_path.exists():
            temp_path.unlink()
    return path


_pending_batch_watermarks: dict[str, dict[str, object]] = {}


def _stage_batch_watermark(base_dir: str, payload: dict[str, object]) -> Path:
    """最大日期合格只暂存水位，覆盖率验收完成后才发布。"""
    payload = dict(payload)
    if globals().get("PRODUCTION_SCOPE"):
        payload["production_scope"] = factor_production_scope_summary(PRODUCTION_SCOPE)
    _pending_batch_watermarks[str(base_dir)] = payload
    return _batch_watermark_path(base_dir)


def _commit_staged_batch_watermark(base_dir: str, manifest: dict[str, object]) -> Path:
    payload = _pending_batch_watermarks.get(str(base_dir))
    if (manifest.get("status") != "complete"
            or manifest.get("incomplete_factors") or manifest.get("recent_coverage_issues")):
        raise RuntimeError("全量因子覆盖验收未通过，保留原完成水位，拒绝发布完成状态")
    if (not payload or payload.get("last_complete_date") != manifest.get("asof_date")
            or payload.get("factor_count") != manifest.get("factor_count")):
        raise RuntimeError("水位候选与全量因子清单不一致，拒绝发布完成状态")
    path = _write_batch_watermark_atomic(base_dir, payload)
    _pending_batch_watermarks.pop(str(base_dir))
    print(f"整批因子覆盖验收通过，完成水位已发布: {payload['last_complete_date']}")
    return path


def _validate_factor_frames_for_batch(
    *,
    factor_dfs_dict: dict[str, pd.DataFrame],
    factor_name_map_dict: dict[str, str],
    target_date: pd.Timestamp,
    all_market_codes: set[str],
    ths_codes: set[str],
    ths_only_factor_keys: set[str],
) -> dict[str, int]:
    target_dt = pd.Timestamp(target_date).floor("D")
    _ = (all_market_codes, ths_codes)
    checked_keys: set[str] = set()
    all_market_factor_count = 0
    ths_factor_count = 0

    for factor_name, raw_key in factor_name_map_dict.items():
        factor_key = str(raw_key).strip()
        if not factor_key or factor_key in checked_keys:
            continue
        if factor_key not in factor_dfs_dict:
            raise ValueError(f"{factor_name} 因子矩阵未生成，不能推进整批完成水位")
        checked_keys.add(factor_key)
        frame = factor_dfs_dict[factor_key]
        if not isinstance(frame, pd.DataFrame) or frame.empty:
            raise ValueError(f"{factor_name} 因子矩阵为空，不能推进整批完成水位")
        frame_dates = pd.DatetimeIndex(pd.to_datetime(frame.index)).floor("D")
        if target_dt not in frame_dates:
            raise ValueError(f"{factor_name} 未计算到目标日期 {target_dt.date()}")

        if factor_key in ths_only_factor_keys:
            ths_factor_count += 1
        else:
            all_market_factor_count += 1

    if not checked_keys:
        raise ValueError("本次没有可校验的因子，不能推进整批完成水位")
    return {
        "factor_count": len(checked_keys),
        "all_market_factor_count": all_market_factor_count,
        "ths_factor_count": ths_factor_count,
    }


def _split_total_buy_state_plans(plans, caches, stock_codes):
    """已验证的独立延续状态只读新增行情；缺种子证券独立初始化。"""
    result = []
    for plan in plans:
        plan_caches = (caches if plan.get("bundle") == "total_buy_signal"
                       else globals().get("_tdx_state_caches", {}) if plan.get("bundle") == "tdx_bottom_alert"
                       else {})
        if not plan_caches:
            result.append(plan)
            continue
        write_start = pd.Timestamp(plan.get("write_start", plan["plan_start"]))
        grouped = {}
        for code in plan["codes"]:
            states = [cache.before(code, write_start) for cache in plan_caches.values()]
            ready = (code in stock_codes or bool(globals().get("_daily_checkpoint_caches"))) and all(states)
            dates = {item["last_dt"] for item in states if item}
            start = (pd.Timestamp(next(iter(dates))) + pd.Timedelta(days=1)
                     if ready and len(dates) == 1 else None)
            grouped.setdefault(start, []).append(code)
        for start, codes in grouped.items():
            item = {**plan, "codes": codes}
            if start is not None:
                item.update(query_start=start, lookback_days=0, requires_full_history=False,
                            scope="stock_composite_incremental")
            result.append(item)
    return result


def _split_daily_checkpoint_plans(plans):
    """有状态技术组按各股种子拆分；首次初始化只影响缺种子的证券。"""
    result=[]
    for plan in plans:
        stores=globals().get("_daily_checkpoint_caches",{}).get(plan.get("bundle"),{})
        if not stores or plan.get("scope") in {"stock_canonical_close","ths_aggregate"}:
            result.append(plan);continue
        write_start=pd.Timestamp(plan.get("write_start",plan["plan_start"]))
        grouped={}
        for code in plan["codes"]:
            state_keys=set(plan["target_keys"])
            if plan.get("bundle")=="moving_average":state_keys|={"ma_30","ma_60"}
            relevant=[store for key,store in stores.items() if key in state_keys]
            seeds=[store.before(code,write_start) for store in relevant]
            start=None
            if seeds and all(seeds):
                if any(seed!=seeds[0] for seed in seeds[1:]):
                    raise ValueError(f"独立技术状态不一致: {plan['bundle']}/{code}")
                seed=seeds[0]
                start=(pd.Timestamp(seed["payload"]["read_start"]) if "read_start" in seed["payload"]
                       else pd.Timestamp(seed["last_dt"])+pd.Timedelta(days=1))
            grouped.setdefault(start,[]).append(code)
        for start,codes in grouped.items():
            item={**plan,"codes":codes}
            if start is not None:
                item.update(query_start=start,lookback_days=0,requires_full_history=False,
                    scope="daily_checkpoint:"+str(plan["bundle"]))
            result.append(item)
    return result


def _split_canonical_close_plans(plans, stock_codes):
    """既有V6收盘因子只规划目标日；股票与非股票保持各自计算口径。"""
    aligned = set(globals().get("CLOSE_ALIGNED_FACTOR_KEYS", set()))
    boundary = globals().get("CLOSE_ALIGNMENT_START_DATE")
    result = []
    for plan in plans:
        # 完整日更先从筹码缓存续算一次，V6复用其结果；子集仍保持只读。
        if plan.get("bundle") == "chip_structure" and (
                globals().get("SCOPED_RUN", True)
                or not globals().get("_daily_checkpoint_source_contract")):
            result.append(plan)
            continue
        start = pd.Timestamp(plan.get("write_start", plan["plan_start"]))
        direct = set(plan["target_keys"]) & aligned
        stocks = sorted(set(plan["codes"]) & set(stock_codes))
        if not direct or not stocks or boundary is None or start < boundary:
            result.append(plan)
            continue
        result.append({**plan, "codes": stocks, "target_keys": sorted(direct),
            "scope": "stock_canonical_close", "query_start": start,
            "lookback_days": 0, "requires_full_history": False})
        remaining = sorted(set(plan["target_keys"]) - direct)
        if remaining:
            result.append({**plan, "codes": stocks, "target_keys": remaining})
        nonstocks = sorted(set(plan["codes"]) - set(stock_codes))
        if nonstocks:
            result.append({**plan, "codes": nonstocks})
    return (_split_daily_checkpoint_plans(result)
            if globals().get("_daily_checkpoint_caches") else result)


def _build_factor_scope_execution_plans(
    *,
    factor_plan_df: pd.DataFrame,
    bundle_factor_catalog: dict[str, dict[str, str]],
    selected_bundles: list[str],
    standard_market_codes: set[str],
    stock_codes: set[str],
    sector_codes: set[str],
    factor_lookback_days: dict[str, int],
    buffer_days: int,
    all_market_codes: set[str] | None = None,
) -> list[dict[str, object]]:
    """按因子输入范围生成相互独立的执行计划。"""
    if not isinstance(factor_plan_df, pd.DataFrame) or factor_plan_df.empty:
        return []

    needed = factor_plan_df[
        factor_plan_df["status"].isin(["missing", "stale"])
        & factor_plan_df["plan_start"].notna()
        & factor_plan_df["plan_end"].notna()
    ].copy()
    if needed.empty:
        return []

    needed_by_key = {
        str(row["factor_en"]).strip(): row
        for _, row in needed.iterrows()
        if str(row.get("factor_en", "")).strip()
    }
    stock_only_factor_keys = globals().get(
        "STOCK_ONLY_FACTOR_KEYS",
        {
            "total_market_value",
            "floating_market_value",
            "free_float_market_value",
            "ln_free_float_market_value",
            "turnover_rate",
            "return_on_equity_ttm",
            "sales_gross_margin_ttm",
            "operating_cashflow_to_revenue_ttm",
            "debt_to_asset_ratio",
            "revenue_cagr_3y_ttm",
            "revenue_growth_yoy_ttm",
            "operating_profit_growth_yoy_ttm",
            "adjusted_net_profit_growth_yoy_ttm",
            "basic_eps_growth_yoy_ttm",
            "operating_cashflow_growth_yoy_ttm",
            "revenue_growth_acceleration_ttm",
            "adjusted_net_profit_growth_acceleration_ttm",
            "return_on_equity_change_yoy_ttm",
            "sales_gross_margin_change_yoy_ttm",
            "research_expense_growth_yoy_ttm",
            "research_expense_to_revenue_ttm",
            "price_to_book_ratio",
        },
    )
    normalized_scope_codes = {
        "standard_market": {
            str(code).strip().upper() for code in standard_market_codes if str(code).strip()
        },
        "all_market": {
            str(code).strip().upper()
            for code in (all_market_codes or (set(standard_market_codes) | set(sector_codes)))
            if str(code).strip()
        },
        "stock_market": {
            str(code).strip().upper() for code in stock_codes if str(code).strip()
        },
        "sector_market": {
            str(code).strip().upper() for code in sector_codes if str(code).strip()
        },
        "sector_aggregate": {
            str(code).strip().upper() for code in stock_codes if str(code).strip()
        },
        "ths_aggregate": {
            str(code).strip().upper() for code in stock_codes if str(code).strip()
        },
    }
    grouped_plans: dict[tuple[object, ...], dict[str, object]] = {}
    post_write_bundles = globals().get(
        "POST_WRITE_DERIVED_BUNDLES",
        {"stock_growth_normalized", "stock_dividend_normalized"},
    )
    for raw_bundle in selected_bundles:
        bundle = str(raw_bundle).strip().lower()
        if bundle in post_write_bundles:
            continue
        factor_map = bundle_factor_catalog.get(bundle, {})
        bundle_targets = {
            str(eng).strip()
            for eng in factor_map.values()
            if str(eng).strip() in needed_by_key
        }
        if not bundle_targets:
            continue

        for factor_key in sorted(bundle_targets):
            row = needed_by_key[factor_key]
            if factor_key in stock_only_factor_keys:
                scope = "stock_market"
            elif factor_key in SECTOR_ONLY_MARKET_FACTOR_KEYS:
                scope = "sector_market"
            elif factor_key in THS_ONLY_FACTOR_KEYS:
                scope = "ths_aggregate"
            else:
                scope = "all_market"

            codes = sorted(normalized_scope_codes[scope])
            if not codes:
                continue
            plan_start = pd.Timestamp(row["plan_start"]).floor("D")
            write_start_value = row.get("write_start", row["plan_start"])
            write_start = pd.Timestamp(write_start_value).floor("D")
            plan_end = pd.Timestamp(row["plan_end"]).floor("D")
            lookback_days = int(factor_lookback_days.get(factor_key, 0) or 0)
            requires_full_history = lookback_days >= 10000
            # 全历史因子会登记很大的逻辑回看窗口（例如 50000 天），
            # 但不能因此把行情读取起点推到源数据起点之前。
            source_start_value = globals().get(
                "FULL_HISTORY_START_DATE" if requires_full_history else "START_DATE",
                globals().get("START_DATE"),
            )
            raw_query_start = plan_start - pd.Timedelta(days=lookback_days + int(buffer_days))
            query_start = (
                max(pd.Timestamp(source_start_value).floor("D"), raw_query_start)
                if source_start_value
                else raw_query_start
            )
            group_key = (
                bundle,
                scope,
                tuple(codes),
                plan_start,
                write_start,
                plan_end,
            )
            if group_key not in grouped_plans:
                grouped_plans[group_key] = {
                    "bundle": bundle,
                    "scope": scope,
                    "target_keys": [],
                    "codes": codes,
                    "plan_start": plan_start,
                    "write_start": write_start,
                    "plan_end": plan_end,
                    "query_start": query_start,
                    "lookback_days": lookback_days,
                    "requires_full_history": requires_full_history,
                }
            else:
                grouped_plans[group_key]["query_start"] = min(
                    pd.Timestamp(grouped_plans[group_key]["query_start"]).floor("D"),
                    query_start,
                )
                grouped_plans[group_key]["lookback_days"] = max(
                    int(grouped_plans[group_key]["lookback_days"]),
                    lookback_days,
                )
            grouped_plans[group_key]["target_keys"].append(factor_key)

    plans = list(grouped_plans.values())
    if globals().get("CLOSE_ALIGNED_FACTOR_KEYS"):
        plans = _split_canonical_close_plans(plans, stock_codes)
    if globals().get("_total_buy_hold_caches") or globals().get("_tdx_state_caches"):
        direct = [plan for plan in plans if plan.get("scope") == "stock_canonical_close"]
        plans = direct + _split_total_buy_state_plans(
            [plan for plan in plans if plan.get("scope") != "stock_canonical_close"],
            globals().get("_total_buy_hold_caches", {}), stock_codes)
    return plans


def _extend_execution_plans_for_real_bars(
    execution_plans: list[dict[str, object]],
    *,
    connection,
    market_view: str,
    stock_codes: set[str],
    lookback_loaders: dict,
) -> list[dict[str, object]]:
    """D24：仅对显式登记的逐股K线依赖补读；坏字段所在日期仍占真实位置。"""
    plans = [dict(plan) for plan in execution_plans]
    stocks = {str(code).strip().upper() for code in stock_codes}
    requests = []
    configs = {}
    for plan_index, plan in enumerate(plans):
        if (pd.Timestamp(plan["plan_end"]) <= pd.Timestamp("2026-04-30")
                or str(plan.get("scope", "")) in {"ths_aggregate", "stock_canonical_close", "stock_composite_incremental"}
                or str(plan.get("scope", "")).startswith("daily_checkpoint:")
                or plan.get("requires_full_history", False)):
            continue
        bundles = plan.get("bundles", [plan.get("bundle", "")])
        targets = set(plan.get("target_keys", []))
        required_bars = 0
        for bundle in bundles:
            loader = lookback_loaders.get(bundle)
            if loader is None:
                continue
            if bundle not in configs:
                configs[bundle] = loader()
            for key, bars in configs[bundle].get("factor_lookback_bars", {}).items():
                if not targets or key in targets:
                    required_bars = max(required_bars, int(bars))
        if required_bars <= 1:
            continue
        baseline = pd.Timestamp(plan.get("calendar_query_start", plan["query_start"])).floor("D")
        plan["calendar_query_start"] = baseline
        plan_codes = {str(value).strip().upper() for value in plan.get("codes", []) if str(value).strip()}
        # 本次只优化股票读取；其他证券保留此前全历史兜底，不能一起缩短输入。
        non_stock_codes = plan_codes - stocks
        if non_stock_codes:
            full_start = pd.Timestamp(globals().get(
                "FULL_HISTORY_START_DATE", globals().get("START_DATE", "2010-01-01")
            )).floor("D")
            preserved = dict(plan.get("real_bar_query_start_by_code", {}))
            for code in non_stock_codes:
                preserved[code] = min(baseline, full_start)
            plan["real_bar_query_start_by_code"] = preserved
            plan["query_start"] = min(pd.Timestamp(plan["query_start"]), full_start)
        for code in sorted(plan_codes & stocks):
            requests.append({
                "request_id": len(requests), "plan_index": plan_index,
                "htsc_code": code, "query_start": baseline,
                "plan_start": pd.Timestamp(plan["plan_start"]).floor("D"),
                # 目标日当前一根+此前N-1根，目标日停牌则由后续首个真实日承接。
                "required_prior": required_bars - 1,
            })
    if not requests:
        return plans
    request_frame = pd.DataFrame(requests)
    view_sql = '"' + str(market_view).replace('"', '""') + '"'
    registered = []
    try:
        connection.register("_zxw_real_bar_requests", request_frame)
        registered.append("_zxw_real_bar_requests")
        counts = connection.execute(f"""
            SELECT q.request_id, COUNT(DISTINCT CAST(s.time AS DATE)) AS observed_prior
            FROM _zxw_real_bar_requests q LEFT JOIN {view_sql} s
              ON UPPER(TRIM(CAST(s.htsc_code AS VARCHAR))) = q.htsc_code
             AND CAST(s.time AS DATE) >= CAST(q.query_start AS DATE)
             AND CAST(s.time AS DATE) < CAST(q.plan_start AS DATE)
            GROUP BY q.request_id
        """).df()
        checked = request_frame.merge(counts, on="request_id", validate="one_to_one")
        missing = checked.loc[checked.observed_prior < checked.required_prior].copy()
        if missing.empty:
            return plans
        connection.register("_zxw_real_bar_missing", missing)
        registered.append("_zxw_real_bar_missing")
        # 只有预算不足的股票进入补读。按真实日期计数，不按价格非空过滤损坏K线。
        history = connection.execute(f"""
            WITH dates AS (
                SELECT DISTINCT q.request_id, q.required_prior, CAST(s.time AS DATE) AS trade_date
                FROM _zxw_real_bar_missing q JOIN {view_sql} s
                  ON UPPER(TRIM(CAST(s.htsc_code AS VARCHAR))) = q.htsc_code
                 AND CAST(s.time AS DATE) < CAST(q.plan_start AS DATE)
            ), ranked AS (
                SELECT *, ROW_NUMBER() OVER (PARTITION BY request_id ORDER BY trade_date DESC) AS rn
                FROM dates
            )
            SELECT request_id, MIN(trade_date) AS earliest_needed,
                   COUNT(*) AS available_prior
            FROM ranked WHERE rn <= required_prior GROUP BY request_id
        """).df()
        checked_missing = missing.merge(history, on="request_id", how="left", validate="one_to_one")
        for row in checked_missing.to_dict("records"):
            plan = plans[int(row["plan_index"])]
            code = row["htsc_code"]
            if pd.notna(row["earliest_needed"]):
                earliest = pd.Timestamp(row["earliest_needed"]).floor("D")
                if earliest < row["query_start"]:
                    overrides = dict(plan.get("real_bar_query_start_by_code", {}))
                    overrides[code] = earliest
                    plan["real_bar_query_start_by_code"] = overrides
                    plan["query_start"] = min(pd.Timestamp(plan["query_start"]), earliest)
            available = int(row["available_prior"]) if pd.notna(row["available_prior"]) else 0
            if available < int(row["required_prior"]):
                gaps = dict(plan.get("real_bar_history_short", {}))
                gaps[code] = {"available_prior": available, "required_prior": int(row["required_prior"])}
                plan["real_bar_history_short"] = gaps
        logger = globals().get("factor_log")
        if callable(logger):
            logger("execution.real_bar_history", checked=len(requests),
                   expanded=sum(len(p.get("real_bar_query_start_by_code", {})) for p in plans),
                   history_short={str(i): p["real_bar_history_short"] for i, p in enumerate(plans) if p.get("real_bar_history_short")})
        return plans
    finally:
        for name in reversed(registered):
            connection.unregister(name)


def _build_execution_code_windows(execution_plans: list[dict[str, object]]) -> pd.DataFrame:
    earliest_by_code: dict[str, pd.Timestamp] = {}
    for plan in execution_plans:
        # 板块聚合只需要日期轴和估值源，不应把完整成分股历史行情
        # 拉入共享 OHLC 矩阵；否则每个个股批次都会重复加载多年数据。
        if str(plan.get("scope", "")).strip().lower() == "ths_aggregate":
            continue
        query_start = pd.Timestamp(plan.get("calendar_query_start", plan["query_start"])).floor("D")
        per_code_starts = plan.get("real_bar_query_start_by_code", {})
        for raw_code in plan.get("codes", []):
            code = str(raw_code).strip().upper()
            if not code:
                continue
            code_start = pd.Timestamp(per_code_starts.get(code, query_start)).floor("D")
            current = earliest_by_code.get(code)
            if current is None or code_start < current:
                earliest_by_code[code] = code_start
    return pd.DataFrame(
        [
            {"htsc_code": code, "query_start": query_start}
            for code, query_start in sorted(earliest_by_code.items())
        ],
        columns=["htsc_code", "query_start"],
    )


def _group_execution_plans_for_compute(
    execution_plans: list[dict[str, object]],
) -> list[dict[str, object]]:
    """只合并输入窗口完全一致的计划；全历史 bundle 必须独立执行。"""
    code_batched_bundles = {
        "chip_structure",
        "bottom_fishing",
        "hong_bottom_fishing",
        "total_buy_signal",
        "total_sell_pair_test",
        "sell_factor_volume",
        "tdx_bottom_alert",
    }
    grouped: dict[tuple[object, ...], dict[str, object]] = {}
    for plan in execution_plans:
        bundle = str(plan.get("bundle", "")).strip().lower()
        scope = str(plan.get("scope", "market")).strip()
        codes = sorted({
            str(code).strip().upper()
            for code in plan.get("codes", [])
            if str(code).strip()
        })
        if not bundle or not codes:
            continue
        query_start = pd.Timestamp(plan["query_start"]).floor("D")
        plan_start = pd.Timestamp(plan["plan_start"]).floor("D")
        write_start = pd.Timestamp(plan.get("write_start", plan["plan_start"])).floor("D")
        plan_end = pd.Timestamp(plan["plan_end"]).floor("D")
        requires_full_history = bool(plan.get("requires_full_history", False))
        isolation_key = bundle if (requires_full_history or bundle in code_batched_bundles
            or bundle in globals().get("_daily_checkpoint_caches",{})) else "rolling"
        group_key = (
            scope,
            tuple(codes),
            query_start,
            plan_start,
            write_start,
            plan_end,
            isolation_key,
        )
        if group_key not in grouped:
            grouped[group_key] = {
                "bundles": [],
                "scope": scope,
                "target_keys": [],
                "codes": codes,
                "query_start": query_start,
                "plan_start": plan_start,
                "write_start": write_start,
                "plan_end": plan_end,
                "lookback_days": int(plan.get("lookback_days", 0) or 0),
                "requires_full_history": requires_full_history,
            }
        item = grouped[group_key]
        if bundle not in item["bundles"]:
            item["bundles"].append(bundle)
        item["target_keys"].extend(
            str(key).strip()
            for key in plan.get("target_keys", [])
            if str(key).strip()
        )
        item["lookback_days"] = max(
            int(item.get("lookback_days", 0) or 0),
            int(plan.get("lookback_days", 0) or 0),
        )

    for item in grouped.values():
        item["target_keys"] = sorted(set(item["target_keys"]))
    return list(grouped.values())


def _split_execution_batches_by_codes(
    execution_batches: list[dict[str, object]],
    *,
    batch_size: int = 200,
) -> list[dict[str, object]]:
    """对已登记的逐证券独立 bundle 分批；横截面计算仍保留完整证券池。"""
    code_batched_bundles = {
        "chip_structure",
        "bottom_fishing",
        "hong_bottom_fishing",
        "total_buy_signal",
        "total_sell_pair_test",
        "sell_factor_volume",
        "tdx_bottom_alert",
        "pure_technical",
    }
    size = max(1, int(batch_size))
    result: list[dict[str, object]] = []
    for plan in execution_batches:
        bundles = {
            str(bundle).strip().lower()
            for bundle in plan.get("bundles", [])
            if str(bundle).strip()
        }
        codes = sorted({
            str(code).strip().upper()
            for code in plan.get("codes", [])
            if str(code).strip()
        })
        if not codes or not bundles or not bundles.issubset(code_batched_bundles):
            result.append(plan)
            continue
        for start in range(0, len(codes), size):
            chunk = dict(plan)
            chunk["codes"] = codes[start:start + size]
            chunk["code_batch_index"] = start // size + 1
            chunk["code_batch_total"] = (len(codes) + size - 1) // size
            result.append(chunk)
    return result


def _split_execution_batches_by_window(
    execution_batches: list[dict[str, object]],
    *,
    max_years: int = MAX_COMPUTE_WINDOW_YEARS,
) -> list[dict[str, object]]:
    """按日期切分过长执行计划，并为每个分片保留足够的回看预热区间。"""
    years = max(1, int(max_years))
    source_start_value = globals().get("START_DATE")
    source_start = pd.Timestamp(source_start_value).floor("D") if source_start_value else None
    result: list[dict[str, object]] = []
    for plan in execution_batches:
        plan_start = pd.Timestamp(plan["plan_start"]).floor("D")
        plan_end = pd.Timestamp(plan["plan_end"]).floor("D")
        if plan_start >= plan_end:
            result.append(plan)
            continue
        cursor = plan_start
        while cursor <= plan_end:
            chunk_end = min(
                plan_end,
                cursor + pd.DateOffset(years=years) - pd.Timedelta(days=1),
            )
            lookback_days = int(plan.get("lookback_days", 0) or 0)
            raw_query_start = cursor - pd.Timedelta(days=lookback_days + LOOKBACK_BUFFER_DAYS)
            local_start = source_start
            if lookback_days >= 10000 and globals().get("FULL_HISTORY_START_DATE"):
                local_start = pd.Timestamp(globals()["FULL_HISTORY_START_DATE"]).floor("D")
            query_start = max(local_start, raw_query_start) if local_start is not None else raw_query_start
            chunk = dict(plan)
            chunk["plan_start"] = cursor
            chunk["plan_end"] = chunk_end
            chunk["write_start"] = max(cursor, pd.Timestamp(plan.get("write_start", plan_start)).floor("D"))
            chunk["query_start"] = query_start
            scope = str(plan.get("scope", ""))
            if scope == "stock_canonical_close":
                # 同版收盘结果只需要写入日期，不能再次添加历史预热。
                chunk["query_start"] = chunk["write_start"]
            elif scope == "stock_composite_incremental" or scope.startswith("daily_checkpoint:"):
                # 种子已确定递推/有限窗口起点；通用分块不能扩大或截断它。
                chunk["query_start"] = pd.Timestamp(plan["query_start"]).floor("D")
            # 每个分块重新核对自己的真实K线依赖，不能继承首块的计数或起点。
            for metadata_key in ("calendar_query_start", "real_bar_query_start_by_code", "real_bar_history_short"):
                chunk.pop(metadata_key, None)
            result.append(chunk)
            cursor = chunk_end + pd.Timedelta(days=1)
    return result


def _prepare_execution_market_long(source: pd.DataFrame) -> pd.DataFrame:
    """一次性标准化行情长表并建立代码、日期索引，供所有执行批次复用。"""
    required_columns = [
        "time",
        "htsc_code",
        "open",
        "high",
        "low",
        "close",
        "volume",
    ]
    missing_columns = set(required_columns) - set(source.columns)
    if missing_columns:
        raise KeyError(f"行情长表缺少列: {sorted(missing_columns)}")

    prepared = source.loc[:, required_columns].copy()
    prepared["close_unadjusted"] = (
        source["close_unadjusted"] if "close_unadjusted" in source.columns else source["close"]
    )
    prepared["htsc_code"] = prepared["htsc_code"].astype(str).str.strip().str.upper()
    prepared["time"] = pd.to_datetime(prepared["time"], errors="coerce").dt.floor("D")
    prepared = prepared[
        prepared["time"].notna()
        & prepared["htsc_code"].ne("")
        & prepared["htsc_code"].ne("NAN")
    ]
    prepared = prepared.drop_duplicates(subset=["htsc_code", "time"], keep="last")
    return prepared.set_index(["htsc_code", "time"]).sort_index()


def _build_execution_plan_market_frames(
    source: pd.DataFrame,
    *,
    codes: list[str] | set[str] | tuple[str, ...],
    query_start: pd.Timestamp,
    plan_end: pd.Timestamp,
    trading_dates: pd.DatetimeIndex | None = None,
) -> dict[str, pd.DataFrame] | None:
    """只把单个执行批次需要的长表切片展开为宽矩阵。"""
    if not isinstance(source, pd.DataFrame) or source.empty:
        return None
    if not isinstance(source.index, pd.MultiIndex) or list(source.index.names) != ["htsc_code", "time"]:
        raise ValueError("执行行情长表必须先通过 _prepare_execution_market_long 建立索引")
    required_columns = {"open", "high", "low", "close", "close_unadjusted", "volume"}
    missing_columns = required_columns - set(source.columns)
    if missing_columns:
        raise KeyError(f"行情长表缺少列: {sorted(missing_columns)}")

    normalized_codes = {
        str(code).strip().upper() for code in codes if str(code).strip()
    }
    if not normalized_codes:
        return None
    start_dt = pd.Timestamp(query_start).floor("D")
    end_dt = pd.Timestamp(plan_end).floor("D")
    code_level = source.index.levels[source.index.names.index("htsc_code")]
    available_codes = sorted(normalized_codes & set(code_level.astype(str)))
    if not available_codes:
        return None

    try:
        local = source.loc[
            pd.IndexSlice[available_codes, start_dt:end_dt],
            ["open", "high", "low", "close", "close_unadjusted", "volume"],
        ].reset_index()
    except KeyError:
        return None
    if local.empty:
        return None
    wide = (
        local.set_index(["time", "htsc_code"])[
            ["open", "high", "low", "close", "close_unadjusted", "volume"]
        ]
        .sort_index()
        .unstack("htsc_code")
    )
    # 是否存在真实行情行，与该行价格是否有效是两件事。实际坏价/缺值
    # 不能按停牌空格压缩掉，也不能以前一日价格或0替代后继续计算。
    valid_bar = local.assign(__observed=True).pivot(
        index="time", columns="htsc_code", values="__observed"
    ).reindex(index=wide.index, columns=wide["close"].columns).fillna(False).astype(bool)
    if trading_dates is not None:
        # 指数基点等非交易日原始行保留主键，但不能占用技术指标的一根K线。
        dates = pd.DatetimeIndex(trading_dates).normalize()
        valid_bar.loc[~valid_bar.index.isin(dates), :] = False
    prices = {key: wide[name].astype(float) for key, name in
              (("O", "open"), ("H", "high"), ("L", "low"), ("C", "close"))}
    prices = {key: value.where(np.isfinite(value) & value.gt(0)) for key, value in prices.items()}
    return {
        **{key: value.where(valid_bar, value.where(valid_bar).ffill()) for key, value in prices.items()},
        "C_UNADJUSTED": wide["close_unadjusted"].astype(float),
        "V": wide["volume"].astype(float).where(valid_bar, 0.0),
        "valid_bar": valid_bar,
    }


def _bundle_module_signature(selected_bundles: list[str]) -> dict[str, str]:
    signature: dict[str, str] = {}
    for bundle in selected_bundles:
        key = str(bundle).strip().lower()
        loader = BUNDLE_LOOKBACK_LOADERS.get(key)
        if loader is None:
            continue
        module_name = BUNDLE_MODULE_NAMES.get(key) or getattr(loader, "__module__", "")
        file_sig = ""
        try:
            mod = importlib.import_module(module_name)
            module_file = getattr(mod, "__file__", None)
            if module_file and os.path.exists(module_file):
                st = os.stat(module_file)
                file_sig = f"{Path(module_file).name}:{st.st_mtime_ns}"
        except Exception:
            pass
        signature[key] = f"{module_name}|{file_sig}"
    return signature


def _load_catalog_cache(cache_path: str) -> dict:
    if not os.path.exists(cache_path):
        return {}
    try:
        with open(cache_path, "r", encoding="utf-8") as f:
            data = json.load(f)
            return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_catalog_cache(cache_path: str, payload: dict) -> None:
    try:
        os.makedirs(os.path.dirname(cache_path), exist_ok=True)
        with open(cache_path, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
    except Exception:
        pass


def _factor_storage_name_map(
    bundle_key: str,
    factor_name_map: dict[str, str],
) -> dict[str, str]:
    """规范化中文展示名到稳定 factor_id 的映射。"""
    _ = bundle_key
    return {
        str(display_name).strip(): str(factor_id).strip()
        for display_name, factor_id in factor_name_map.items()
        if str(display_name).strip() and str(factor_id).strip()
    }


def _write_factor_identity_catalog(
    base_dir: str,
    bundle_catalog: dict[str, dict[str, str]],
    *,
    retired_factor_ids: set[str] | None = None,
) -> Path:
    """原子写入英文存储 ID 与中文展示标签，供前端统一读取。"""
    retired = {
        str(factor_id).strip()
        for factor_id in (retired_factor_ids or set())
        if str(factor_id).strip()
    }
    aliases: dict[str, list[str]] = {}
    factor_bundles: dict[str, list[str]] = {}
    for bundle_name, factor_map in bundle_catalog.items():
        for display_name, factor_id in factor_map.items():
            display = str(display_name).strip()
            stable_id = str(factor_id).strip()
            if not display or not stable_id or stable_id in retired:
                continue
            aliases.setdefault(stable_id, [])
            if display not in aliases[stable_id]:
                aliases[stable_id].append(display)
            factor_bundles.setdefault(stable_id, [])
            if str(bundle_name) not in factor_bundles[stable_id]:
                factor_bundles[stable_id].append(str(bundle_name))

    path = Path(base_dir) / "_meta" / "factor_identity_catalog.json"
    if path.is_file():
        try:
            existing_payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            existing_payload = {}
        existing_aliases = existing_payload.get("factor_aliases", {})
        if isinstance(existing_aliases, dict):
            for factor_id, names in existing_aliases.items():
                stable_id = str(factor_id).strip()
                if not stable_id or stable_id in retired or not isinstance(names, list):
                    continue
                aliases.setdefault(stable_id, [])
                for name in names:
                    display = str(name).strip()
                    if display and display not in aliases[stable_id]:
                        aliases[stable_id].append(display)
        existing_bundles = existing_payload.get("factor_bundles", {})
        if isinstance(existing_bundles, dict):
            for factor_id, bundle_names in existing_bundles.items():
                stable_id = str(factor_id).strip()
                if not stable_id or stable_id in retired or not isinstance(bundle_names, list):
                    continue
                factor_bundles.setdefault(stable_id, [])
                for bundle_name in bundle_names:
                    normalized_bundle = str(bundle_name).strip()
                    if normalized_bundle and normalized_bundle not in factor_bundles[stable_id]:
                        factor_bundles[stable_id].append(normalized_bundle)

    payload = {
        "version": 1,
        "storage": "stable_english_factor_id",
        "factor_labels": {factor_id: names[0] for factor_id, names in aliases.items()},
        "factor_aliases": aliases,
        "factor_bundles": factor_bundles,
        "retired_factor_ids": sorted(retired),
    }
    meta_dir = Path(base_dir) / "_meta"
    meta_dir.mkdir(parents=True, exist_ok=True)
    path = meta_dir / "factor_identity_catalog.json"
    temp_path = path.with_suffix(".json.tmp")
    with open(temp_path, "w", encoding="utf-8", newline="\n") as stream:
        json.dump(payload, stream, ensure_ascii=False, indent=2)
        stream.write("\n")
    os.replace(temp_path, path)
    return path


def _compute_selected_bundles_for_planning(O, H, L, C, V, selected_bundles, T=None):
    selected_bundle_set = {str(x).strip().lower() for x in selected_bundles}
    bundle_outputs = []

    if "macd" in selected_bundle_set:
        bundle_outputs.append(build_d_class_factor_bundle(O=O, H=H, L=L, C=C))
    if "kdj" in selected_bundle_set:
        bundle_outputs.append(build_kdj_factor_bundle(O=O, H=H, L=L, C=C))
    if "bottom_fishing" in selected_bundle_set:
        bundle_outputs.append(build_bottom_fishing_factor_bundle(O=O, H=H, L=L, C=C))
    if "hong_bottom_fishing" in selected_bundle_set:
        bundle_outputs.append(build_hong_bottom_fishing_factor_bundle(O=O, H=H, L=L, C=C))
    if "rsi" in selected_bundle_set:
        bundle_outputs.append(build_rsi_factor_bundle(C=C))
    if "obv" in selected_bundle_set:
        bundle_outputs.append(build_obv_factor_bundle(C=C, V=V))
    if "donchian_lower" in selected_bundle_set:
        bundle_outputs.append(build_donchian_lower_channel_factor_bundle(C=C, n=10))
    if "dynamic_volatility_channel" in selected_bundle_set:
        bundle_outputs.append(
            build_dynamic_volatility_channel_factor_bundle(
                H=H,
                L=L,
                C=C,
                high_window=20,
                atr_window=14,
                atr_multiplier=1.5,
            )
        )
    if "v2_peak_valley_signal" in selected_bundle_set:
        bundle_outputs.append(build_v2_peak_valley_signal_bundle(C=C))
    if "chip_structure" in selected_bundle_set:
        _chip_stock_codes = {
            str(code).strip().upper()
            for code in globals().get("_stock_source_code_set", set())
            if str(code).strip()
        }
        _chip_columns = [
            code for code in C.columns
            if str(code).strip().upper() in _chip_stock_codes
        ]
        bundle_outputs.append(
            build_chip_structure_factor_bundle(
                H=H.loc[:, _chip_columns],
                L=L.loc[:, _chip_columns],
                C=C.loc[:, _chip_columns],
                V=V.loc[:, _chip_columns],
                T=T.loc[:, _chip_columns] if T is not None else None,
            )
        )
    if "new_hl_ratio" in selected_bundle_set:
        bundle_outputs.append(build_new_hl_ratio_factor_bundle(C=C, window=20))
    if "boll_strategy" in selected_bundle_set:
        bundle_outputs.append(build_boll_strategy_factor_bundle(C=C, window=20, k=2.0))
    if "total_buy_signal" in selected_bundle_set:
        bundle_outputs.append(build_total_buy_signal_bundle(O=O, H=H, L=L, C=C, V=V))
    if "total_sell_signal" in selected_bundle_set:
        bundle_outputs.append(build_total_sell_signal_bundle(C=C))
    if "macd_sell" in selected_bundle_set:
        bundle_outputs.append(build_macd_sell_factor_bundle(O=O, H=H, L=L, C=C))
    if "total_sell_pair_test" in selected_bundle_set:
        bundle_outputs.append(build_total_sell_pair_test_bundle(O=O, H=H, L=L, C=C, V=V))
    if "sell_factor_volume" in selected_bundle_set:
        bundle_outputs.append(build_sell_factor_volume_bundle(O=O, H=H, L=L, C=C, V=V))
    if "moving_average" in selected_bundle_set:
        bundle_outputs.append(build_moving_average_factor_bundle(C=C, windows=(5, 10, 15, 20, 30, 40, 50, 60, 70, 120)))
    if "volume_drop" in selected_bundle_set:
        bundle_outputs.append(build_volume_drop_factor_bundle(C=C, V=V, volume_window=20))
    if "tdx_bottom_alert" in selected_bundle_set:
        bundle_outputs.append(build_tdx_bottom_alert_bundle(O=O, H=H, L=L, C=C, V=V, valid_bar=C.notna()))
    if "low_volatility" in selected_bundle_set:
        bundle_outputs.append(build_low_volatility_factor_bundle(C=C, H=H, L=L))

    return bundle_outputs


def _build_bundle_catalog_with_synthetic_data(selected_bundles: list[str]) -> dict[str, dict[str, str]]:
    bundle_keys = [str(x).strip().lower() for x in selected_bundles if str(x).strip()]
    catalog: dict[str, dict[str, str]] = {}

    # 1) 优先使用 bundle 模块里预声明的 get_factor_catalog（零计算开销）
    for bundle_key in bundle_keys:
        loader = BUNDLE_LOOKBACK_LOADERS.get(bundle_key)
        if loader is None:
            continue
        module_name = BUNDLE_MODULE_NAMES.get(bundle_key) or getattr(loader, "__module__", "")
        try:
            mod = importlib.import_module(module_name)
            get_catalog = getattr(mod, "get_factor_catalog", None)
            if callable(get_catalog):
                meta = get_catalog()
                factor_map = _factor_storage_name_map(
                    bundle_key,
                    dict(meta.get("factor_name_map", {})),
                )
                if factor_map:
                    catalog[bundle_key] = factor_map
        except Exception:
            pass

    remaining = [b for b in bundle_keys if b not in catalog]
    if not remaining:
        return catalog

    # 2) 尝试从本地缓存读取历史探测结果
    signature = _bundle_module_signature(remaining)
    cache_payload = _load_catalog_cache(CATALOG_CACHE_PATH)
    if cache_payload.get("signature") == signature:
        cache_catalog = cache_payload.get("catalog", {})
        if isinstance(cache_catalog, dict):
            for bundle_key in remaining:
                item = cache_catalog.get(bundle_key)
                if isinstance(item, dict) and item:
                    catalog[bundle_key] = _factor_storage_name_map(
                        bundle_key,
                        dict(item),
                    )

    remaining = [b for b in remaining if b not in catalog]
    if not remaining:
        return catalog

    # 3) 对缺失项才做 synthetic 回退探测，且降样本减少耗时
    sample_rows = 120
    sample_cols = 12
    idx = pd.date_range(end=pd.Timestamp.today().floor("D"), periods=sample_rows, freq="D")
    cols = [f"S{i:04d}.SZ" for i in range(sample_cols)]

    rng = np.random.default_rng(20260512)
    base = pd.DataFrame(rng.normal(loc=100.0, scale=5.0, size=(sample_rows, sample_cols)), index=idx, columns=cols)
    O = base.copy()
    C = base + pd.DataFrame(rng.normal(loc=0.0, scale=1.0, size=(sample_rows, sample_cols)), index=idx, columns=cols)
    high_pad = np.abs(pd.DataFrame(rng.normal(loc=1.0, scale=0.3, size=(sample_rows, sample_cols)), index=idx, columns=cols))
    low_pad = np.abs(pd.DataFrame(rng.normal(loc=1.0, scale=0.3, size=(sample_rows, sample_cols)), index=idx, columns=cols))
    H = np.maximum(O, C) + high_pad
    L = np.minimum(O, C) - low_pad
    V = pd.DataFrame(rng.integers(1000, 100000, size=(sample_rows, sample_cols)), index=idx, columns=cols).astype(float)

    computed_catalog: dict[str, dict[str, str]] = {}
    for bundle_key in remaining:
        try:
            outputs = _compute_selected_bundles_for_planning(
                O=O,
                H=H,
                L=L,
                C=C,
                V=V,
                selected_bundles=[bundle_key],
            )
            merged_name_map: dict[str, str] = {}
            for item in outputs:
                merged_name_map.update(item.get("factor_name_map", {}))
            merged_name_map = _factor_storage_name_map(
                bundle_key,
                merged_name_map,
            )
            if merged_name_map:
                catalog[bundle_key] = merged_name_map
                computed_catalog[bundle_key] = merged_name_map
        except Exception as exc:
            print(f"[WARN] 预估 bundle 因子目录失败，已跳过: {bundle_key}，原因: {exc}")

    if computed_catalog:
        _save_catalog_cache(
            CATALOG_CACHE_PATH,
            {
                "signature": signature,
                "catalog": computed_catalog,
            },
        )

    return catalog


def _normalize_date_str(date_text: str) -> str:
    dt = datetime.strptime(str(date_text).strip(), "%Y-%m-%d")
    return dt.strftime("%Y-%m-%d")


def _existing_market_daily_globs(source_paths: Iterable[str | Path]) -> list[str]:
    globs: list[str] = []
    for source_path in source_paths:
        root = Path(source_path)
        if not root.exists():
            print(f"[WARN] 日线数据源不存在，已跳过: {root}")
            continue
        pattern = root / "year=*" / "month=*" / "merged.parquet"
        if not list(root.glob("year=*/month=*/merged.parquet")):
            print(f"[WARN] 日线数据源无 merged.parquet，已跳过: {root}")
            continue
        globs.append(str(pattern).replace("\\", "/"))
    return globs


def _market_daily_view_sql(view_name: str, source_globs: list[str], allowed_codes=None) -> str:
    if not source_globs:
        raise ValueError("没有可用日线数据源，无法创建技术因子视图")
    path_list = "[" + ", ".join("'" + str(path).replace("'", "''") + "'" for path in source_globs) + "]"
    scope_filter = ""
    if allowed_codes is not None:
        if not allowed_codes:
            raise ValueError("股票因子生产范围不能为空")
        literals = ",".join("'" + str(code).replace("'", "''") + "'" for code in sorted(allowed_codes))
        scope_filter = f" AND UPPER(TRIM(CAST(htsc_code AS VARCHAR))) IN ({literals})"
    return f"""
CREATE OR REPLACE VIEW {view_name} AS
SELECT *
FROM read_parquet({path_list}, hive_partitioning=1, union_by_name=true)
-- 公告核验：宏润建设2021-05-24开市停牌、05-26复牌；源占位行保留，计算轴排除。
-- 不用成交量为0或价格异常代替停牌证据，不能删掉有交易但输入损坏的行。
WHERE NOT (htsc_code = '002062.SZ'
           AND CAST(time AS DATE) >= DATE '2021-05-24'
           AND CAST(time AS DATE) < DATE '2021-05-26')
{scope_filter}
"""


def _load_codes_from_market_globs(source_globs: list[str]) -> set[str]:
    if not source_globs:
        return set()
    path_list = "[" + ", ".join("'" + str(path).replace("'", "''") + "'" for path in source_globs) + "]"
    sql = f"""
    SELECT DISTINCT UPPER(TRIM(CAST(htsc_code AS VARCHAR))) AS htsc_code
    FROM read_parquet({path_list}, hive_partitioning=1, union_by_name=true)
    WHERE htsc_code IS NOT NULL
      AND UPPER(TRIM(CAST(htsc_code AS VARCHAR))) NOT LIKE '%.YKRS'
    """
    try:
        df_codes = con.execute(sql).df()
    except Exception:
        return set()
    return {str(code).strip().upper() for code in df_codes["htsc_code"].astype(str) if str(code).strip()}


def _sanitize_factor_dir_name(factor_name: str) -> str:
    invalid_chars = '\\/:*?"<>|'
    safe_name = "".join(
        "_" if char in invalid_chars else char
        for char in str(factor_name).strip()
    )
    return safe_name.rstrip(" .") or "未命名因子"


def _factor_processed_date_path(base_dir: str, factor_name: str) -> Path:
    safe_name = _sanitize_factor_dir_name(factor_name)
    return Path(base_dir) / f"factor={safe_name}" / "_meta" / "processed_through.json"


def _load_factor_processed_date(
    base_dir: str,
    factor_name: str,
) -> pd.Timestamp | None:
    path = _factor_processed_date_path(base_dir, factor_name)
    if not path.is_file():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"因子处理水位文件无效: {path}") from exc
    raw_date = payload.get("last_processed_date")
    try:
        processed_date = pd.Timestamp(raw_date).floor("D")
    except (TypeError, ValueError) as exc:
        raise ValueError(f"因子处理水位日期无效: {path}") from exc
    if pd.isna(processed_date):
        raise ValueError(f"因子处理水位日期无效: {path}")
    return processed_date


def _write_factor_processed_date_atomic(
    base_dir: str,
    factor_name: str,
    processed_date: pd.Timestamp,
) -> Path:
    path = _factor_processed_date_path(base_dir, factor_name)
    path.parent.mkdir(parents=True, exist_ok=True)
    target_date = pd.Timestamp(processed_date).floor("D")
    if pd.isna(target_date):
        raise ValueError("因子处理水位日期无效")
    existing_date = _load_factor_processed_date(base_dir, factor_name)
    if existing_date is not None:
        target_date = max(existing_date, target_date)
    payload = {
        "last_processed_date": target_date.strftime("%Y-%m-%d"),
        "updated_at": datetime.now().isoformat(timespec="seconds"),
    }
    temp_path = path.with_name(
        f".{path.name}.{os.getpid()}.{time.time_ns()}.tmp"
    )
    try:
        with temp_path.open("w", encoding="utf-8", newline="\n") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp_path, path)
    finally:
        if temp_path.exists():
            temp_path.unlink()
    return path


def _collect_latest_factor_partition_paths(
    base_dir: str,
    factor_names: set[str] | None = None,
) -> list[str]:
    base_path = Path(base_dir)
    if factor_names:
        factor_dirs = [base_path / f"factor={_sanitize_factor_dir_name(name)}" for name in sorted(factor_names)]
    else:
        factor_dirs = sorted(base_path.glob("factor=*")) if base_path.exists() else []

    latest_paths: list[str] = []
    for factor_dir in factor_dirs:
        latest_files: list[Path] = []
        month_dirs: list[tuple[int, int, Path]] = []
        for month_dir in factor_dir.glob("year=*/month=*"):
            try:
                year = int(month_dir.parent.name.split("=", 1)[1])
                month = int(month_dir.name.split("=", 1)[1])
            except (IndexError, ValueError):
                continue
            month_dirs.append((year, month, month_dir))
        for _, _, month_dir in sorted(month_dirs, reverse=True):
            merged_path = month_dir / "merged.parquet"
            part_paths = [
                path
                for path in sorted(month_dir.glob("part_*.parquet"))
                if re.fullmatch(
                    r"part_(?:\d+_){1,2}[0-9a-f]+\.parquet",
                    path.name,
                    flags=re.IGNORECASE,
                )
            ]
            if merged_path.is_file():
                latest_files = [merged_path, *part_paths]
            elif part_paths:
                latest_files = part_paths
            if latest_files:
                break
        latest_paths.extend(str(path) for path in latest_files)
    return latest_paths


def _load_factor_last_date_map(base_dir: str) -> dict[str, pd.Timestamp]:
    """读取 parquet 日期与稀疏因子处理日期，并取每个因子的较大值。"""
    paths = _collect_latest_factor_partition_paths(base_dir)
    out: dict[str, pd.Timestamp] = {}
    if paths:
        readable_paths: list[str] = []
        for parquet_path in paths:
            try:
                file_size = Path(parquet_path).stat().st_size
            except OSError as exc:
                print(f"[WARN] 因子水位跳过不可访问文件: {parquet_path} ({exc})")
                continue
            if file_size < 12:
                print(
                    f"[WARN] 因子水位跳过过小 Parquet: {parquet_path} "
                    f"(bytes={file_size})"
                )
                continue
            readable_paths.append(parquet_path)

        def load_path_group(path_group: list[str]) -> None:
            if not path_group:
                return
            placeholders = ", ".join(["?"] * len(path_group))
            sql = f"""
            SELECT
                CAST(factor AS VARCHAR) AS factor_partition,
                MAX(CAST(time AS DATE)) AS max_dt
            FROM read_parquet([{placeholders}], hive_partitioning=1, union_by_name=true)
            GROUP BY 1
            """
            try:
                df_map = con.execute(sql, path_group).df()
            except Exception as exc:
                if len(path_group) == 1:
                    print(f"[WARN] 因子水位跳过损坏 Parquet: {path_group[0]} ({exc})")
                    return
                midpoint = len(path_group) // 2
                load_path_group(path_group[:midpoint])
                load_path_group(path_group[midpoint:])
                return

            for _, row in df_map.iterrows():
                factor_partition = str(row.get("factor_partition", "")).strip()
                max_dt = row.get("max_dt")
                if not factor_partition or pd.isna(max_dt):
                    continue
                latest_date = pd.Timestamp(max_dt).floor("D")
                current = out.get(factor_partition)
                out[factor_partition] = (
                    max(current, latest_date) if current is not None else latest_date
                )

        load_path_group(readable_paths)

    base_path = Path(base_dir)
    factor_dirs = sorted(base_path.glob("factor=*")) if base_path.exists() else []
    for factor_dir in factor_dirs:
        factor_name = factor_dir.name.split("=", 1)[-1]
        processed_date = _load_factor_processed_date(base_dir, factor_name)
        if processed_date is None:
            continue
        current = out.get(factor_name)
        out[factor_name] = (
            max(current, processed_date) if current is not None else processed_date
        )
    return out


def _get_factor_last_date(
    base_dir: str,
    factor_cn_name: str,
    factor_last_dt_map: Optional[dict[str, pd.Timestamp]] = None,
) -> pd.Timestamp | None:
    safe_name = _sanitize_factor_dir_name(factor_cn_name)
    key = f"{safe_name}"
    if factor_last_dt_map and key in factor_last_dt_map:
        return pd.Timestamp(factor_last_dt_map[key]).floor("D")

    parquet_date: pd.Timestamp | None = None
    paths = _collect_latest_factor_partition_paths(base_dir, {safe_name})
    if paths:
        placeholders = ", ".join(["?"] * len(paths))
        try:
            q = f"""
            SELECT MAX(CAST(time AS DATE)) AS max_dt
            FROM read_parquet([{placeholders}], hive_partitioning=1, union_by_name=true)
            """
            df_max = con.execute(q, paths).df()
        except Exception:
            df_max = pd.DataFrame()
        if not df_max.empty and not pd.isna(df_max.iloc[0, 0]):
            parquet_date = pd.Timestamp(df_max.iloc[0, 0]).floor("D")
    processed_date = _load_factor_processed_date(base_dir, safe_name)
    candidates = [date for date in (parquet_date, processed_date) if date is not None]
    return max(candidates) if candidates else None


def _resolve_non_stock_fallback_target_codes(
    *,
    auto_plan: bool,
    target_codes: Optional[list[str]],
    prequery_target_codes: list[str],
    selected_bundles: list[str],
    non_stock_source_codes: set[str],
    needs_all_codes_for_date_tail: bool,
) -> list[str]:
    if (
        auto_plan
        and not target_codes
        and not prequery_target_codes
        and selected_bundles
        and non_stock_source_codes
        and not needs_all_codes_for_date_tail
    ):
        return sorted(non_stock_source_codes)
    return list(prequery_target_codes)


def build_factor_fill_plan(
    factor_dfs_dict: dict[str, pd.DataFrame],
    factor_name_map_dict: dict[str, str],
    selected_bundles: list[str],
    start_date: str,
    end_date: str,
    base_dir: str,
    buffer_days: int,
    manual_targets: Optional[list[str]] = None,
    available_factor_keys: Optional[set[str]] = None,
    factor_last_dt_map: Optional[dict[str, pd.Timestamp]] = None,
    batch_complete_date: Optional[pd.Timestamp] = None,
) -> pd.DataFrame:
    start_dt = pd.Timestamp(start_date).floor("D")
    end_dt = pd.Timestamp(end_date).floor("D")
    _ = batch_complete_date
    _, factor_windows = _load_lookback_registry(selected_bundles)
    full_history_factor_keys = _load_full_history_factor_keys(selected_bundles)

    target_tokens = {str(x).strip() for x in (manual_targets or []) if str(x).strip()}
    target_english = set(target_tokens)
    for ch_name, eng_name in factor_name_map_dict.items():
        if str(ch_name).strip() in target_tokens:
            target_english.add(str(eng_name).strip())

    usable_factor_keys = {str(x).strip() for x in (available_factor_keys or set()) if str(x).strip()}
    if not usable_factor_keys:
        usable_factor_keys = {str(k).strip() for k in factor_dfs_dict.keys()}

    rows: list[dict[str, object]] = []
    planned_factor_ids: set[str] = set()
    for ch_name, eng_name in factor_name_map_dict.items():
        eng_key = str(eng_name).strip()
        if eng_key not in usable_factor_keys:
            continue
        if target_english and eng_key not in target_english:
            continue
        if eng_key in planned_factor_ids:
            continue
        planned_factor_ids.add(eng_key)

        lookback_days = int(factor_windows.get(eng_key, 0) or 0)
        last_dt = _get_factor_last_date(
            base_dir=base_dir,
            factor_cn_name=eng_key,
            factor_last_dt_map=factor_last_dt_map,
        )
        recovery_dt = globals().get("_factor_cache_recovery_dates", {}).get(eng_key)
        if recovery_dt is not None and last_dt is not None:
            last_dt = min(pd.Timestamp(last_dt), pd.Timestamp(recovery_dt))
        if last_dt is None:
            plan_start = start_dt
            write_start = start_dt
            status = "missing"
            reason = "因子目录不存在或无历史数据"
        elif last_dt < end_dt:
            write_start = last_dt + pd.Timedelta(days=1)
            if eng_key in full_history_factor_keys and lookback_days < 10000:
                plan_start = start_dt
                reason = f"因子水位={last_dt.date()}，标记为全历史因子，重新计算至{end_dt.date()}"
            else:
                # >=10000 的窗口已让 query_start 回到固定历史起点。
                # 写入计划仍从缺口开始，避免拆出多段没有待写结果的旧年份。
                plan_start = max(start_dt, write_start)
                reason = f"因子水位={last_dt.date()}，需尾部补到{end_dt.date()}"
            status = "stale"
        else:
            plan_start = None
            write_start = None
            status = "up_to_date"
            reason = f"因子水位={last_dt.date()}，已覆盖目标区间"

        rows.append(
            {
                "factor_cn": str(ch_name),
                "factor_en": eng_key,
                "lookback_days": lookback_days,
                "last_dt": last_dt,
                "status": status,
                "reason": reason,
                "plan_start": plan_start,
                "write_start": write_start,
                "plan_end": end_dt if plan_start is not None else None,
            }
        )

    if not rows:
        return pd.DataFrame(
            columns=["factor_cn", "factor_en", "lookback_days", "last_dt", "status", "reason", "plan_start", "write_start", "plan_end"]
        )

    plan_df = pd.DataFrame(rows)
    plan_df = plan_df.sort_values(["status", "factor_cn"], ascending=[True, True]).reset_index(drop=True)
    return plan_df


def _load_full_history_factor_keys(selected_bundles: list[str]) -> set[str]:
    """读取需要在过期时从 START_DATE 重算的因子键。"""
    full_history_keys: set[str] = set()
    lookback_loaders = globals().get("BUNDLE_LOOKBACK_LOADERS", {})
    for bundle in selected_bundles:
        key = str(bundle).strip().lower()
        loader = lookback_loaders.get(key)
        if loader is None:
            continue
        config = loader()
        for factor_key in config.get("full_history_factor_keys", []):
            normalized_key = str(factor_key).strip()
            if normalized_key:
                full_history_keys.add(normalized_key)
    return full_history_keys


def _load_lookback_registry(selected_bundles: list[str]) -> tuple[dict[str, int], dict[str, int]]:
    bundle_windows: dict[str, int] = {}
    factor_windows: dict[str, int] = {}
    real_bar_policy_active = pd.Timestamp(globals().get("END_DATE", "2026-05-01")) > pd.Timestamp("2026-04-30")
    # 组合会在自己的查询窗口内重算这些依赖。仅修正独立因子的窗口，
    # 不能阻止组合再次用短历史初始化同一条计算链。
    dependencies = {
        "total_buy_signal": ("macd", "kdj", "bottom_fishing", "chip_structure"),
        "tdx_bottom_alert": ("macd", "kdj", "bottom_fishing", "moving_average", "chip_structure"),
        "sell_factor_volume": ("macd", "kdj", "bottom_fishing"),
        "total_sell_signal": ("new_hl_ratio", "boll_strategy"),
        "total_sell_pair_test": ("kdj", "bottom_fishing", "rsi", "total_sell_signal", "moving_average"),
    }
    # 固定自然日预算不能保证停牌后的真实K线数量，也不能保持递推/浮点
    # 状态的初始化点。无已验收续算种子的技术因子从实际历史起点读取；
    # 这里只扩展计算预热，计划的写入范围仍保持不变。
    full_input_bundles = {
        "macd", "macd_sell", "kdj", "bottom_fishing", "hong_bottom_fishing",
        "rsi", "obv", "donchian_lower", "dynamic_volatility_channel", "new_hl_ratio",
        "boll_strategy", "moving_average", "volume_drop", "momentum_common",
        "low_volatility", "liquidity", "pure_technical", "total_buy_signal",
        "tdx_bottom_alert", "total_sell_signal", "total_sell_pair_test", "sell_factor_volume",
    }
    for bundle in selected_bundles:
        key = str(bundle).strip().lower()
        loader = BUNDLE_LOOKBACK_LOADERS.get(key)
        if loader is None:
            continue
        config = loader()
        dependency_window = max((
            int(BUNDLE_LOOKBACK_LOADERS[dep]().get("bundle_lookback_days", 0) or 0)
            for dep in dependencies.get(key, ()) if dep in BUNDLE_LOOKBACK_LOADERS
        ), default=0)
        declared_dependency_window = dependency_window
        if key in full_input_bundles:
            dependency_window = max(dependency_window, 50000)
        bundle_windows[key] = max(int(config.get("bundle_lookback_days", 0) or 0), dependency_window)
        for factor_name, window in dict(config.get("factor_lookback_days", {})).items():
            factor_key = str(factor_name).strip()
            if not factor_key:
                continue
            # 仅显式登记根数的有限窗口改为按需补足；其他字段保留全历史兜底。
            factor_dependency_window = (
                declared_dependency_window
                if real_bar_policy_active and factor_key in config.get("factor_lookback_bars", {})
                else dependency_window
            )
            factor_windows[factor_key] = max(int(window or 0), factor_dependency_window,
                                             int(factor_windows.get(factor_key, 0)))
    return bundle_windows, factor_windows


def _compute_required_lookback_days(
    bundles: list[str],
    target_factors: Optional[list[str]] = None,
) -> int:
    bundle_windows, factor_windows = _load_lookback_registry(bundles)
    bundle_max = max(bundle_windows.values(), default=0)

    factor_keys = [str(x).strip() for x in (target_factors or []) if str(x).strip()]
    if factor_keys:
        factor_max = max((int(factor_windows.get(k, 0)) for k in factor_keys), default=0)
        if factor_max <= 0:
            factor_max = bundle_max
        real_bar_keys = {
            factor_key for bundle in bundles
            if bundle in BUNDLE_LOOKBACK_LOADERS
            for factor_key in BUNDLE_LOOKBACK_LOADERS[bundle]().get("factor_lookback_bars", {})
        }
        if set(factor_keys).issubset(real_bar_keys):
            return factor_max + int(LOOKBACK_BUFFER_DAYS)
    else:
        factor_max = bundle_max

    return max(bundle_max, factor_max) + int(LOOKBACK_BUFFER_DAYS)


def _format_date_range(start_dt: pd.Timestamp, end_dt: pd.Timestamp) -> str:
    start_date = pd.Timestamp(start_dt).floor("D").date()
    end_date = pd.Timestamp(end_dt).floor("D").date()
    return f"{start_date} ~ {end_date}"


def _format_factor_name_lines(
    factor_names: list[str],
    *,
    per_line: int = 8,
) -> list[str]:
    names = [str(name).strip() for name in factor_names if str(name).strip()]
    if not names:
        return ["[因子] 无"]
    width = max(1, int(per_line))
    chunks = [names[index:index + width] for index in range(0, len(names), width)]
    total = len(chunks)
    return [
        f"[因子 {index}/{total}] " + "、".join(chunk)
        for index, chunk in enumerate(chunks, start=1)
    ]


def _format_execution_plan_lines(
    *,
    plan_idx: int,
    plan_total: int,
    bundle_label: str,
    scope: str,
    target_keys: list[str],
    code_count: int,
    query_start: pd.Timestamp,
    plan_start: pd.Timestamp,
    plan_end: pd.Timestamp,
) -> list[str]:
    lines = [
        f"[计划] 批次 {plan_idx}/{plan_total}：{bundle_label}/{scope}，"
        f"因子={len(target_keys)}，代码={int(code_count)}",
        f"[区间] 计算={_format_date_range(query_start, plan_end)}，"
        f"写入={_format_date_range(plan_start, plan_end)}",
    ]
    lines.extend(_format_factor_name_lines(target_keys))
    return lines


def _format_batch_finish_line(
    *,
    plan_idx: int,
    plan_total: int,
    bundle_label: str,
    scope: str,
    factor_count: int,
    elapsed_seconds: float,
) -> str:
    return (
        f"[完成] 批次 {plan_idx}/{plan_total}：{bundle_label}/{scope}，"
        f"生成={int(factor_count)}，耗时={float(elapsed_seconds):.2f}秒"
    )


def _format_save_progress_line(
    *,
    task_idx: int,
    task_total: int,
    factor_name: str,
    start_dt: pd.Timestamp,
    end_dt: pd.Timestamp,
    written_months: int,
    written_rows: int,
    elapsed_seconds: float,
    storage_path: str | Path,
) -> str:
    return (
        f"[保存完成] {task_idx}/{task_total} {factor_name}，"
        f"区间={_format_date_range(start_dt, end_dt)}，"
        f"落盘位置={storage_path}，"
        f"月份={int(written_months)}，行数={int(written_rows)}，"
        f"耗时={float(elapsed_seconds):.2f}秒"
    )


selected_bundle_set = {str(x).strip().lower() for x in SELECTED_BUNDLES}

START_DATE = _normalize_date_str(START_DATE)
if REPAIR_MODE:
    REPAIR_START_DATE = _normalize_date_str(str(REPAIR_START_DATE))
    REPAIR_END_DATE = _normalize_date_str(str(REPAIR_END_DATE))

con = duckdb.connect()   # 初始化 DuckDB 连接
PRODUCTION_SCOPE = load_factor_production_scope(FACTOR_LIBRARY_BASE_DIR)
if PRODUCTION_SCOPE:
    _production_factor_ids = set(PRODUCTION_SCOPE["factor_ids"])
    TARGET_FACTORS = sorted(_production_factor_ids if TARGET_FACTORS is None
                            else _production_factor_ids.intersection(TARGET_FACTORS))
    if not TARGET_FACTORS:
        raise ValueError("请求字段不在已授权既有股票因子范围内")
    if TARGET_CODES and not set(TARGET_CODES).issubset(PRODUCTION_SCOPE["stock_codes"]):
        raise ValueError("请求代码不在已授权既有股票范围内；禁止自动扩范围")
    print(f"[生产范围] 仅既有股票 {len(PRODUCTION_SCOPE['stock_codes'])} 只，"
          f"受管字段 {len(_production_factor_ids)} 个；单字段股票范围见 factor_scope_overrides")
MARKET_DAILY_SOURCE_GLOBS = _existing_market_daily_globs(MARKET_DAILY_SOURCE_PATHS)
con.execute(_market_daily_view_sql(VIEW_NAME, MARKET_DAILY_SOURCE_GLOBS,
    allowed_codes=PRODUCTION_SCOPE["stock_codes"] if PRODUCTION_SCOPE else None))

_source_max_dt = con.execute(f"""
SELECT MAX(CAST(time AS DATE)) AS max_dt
FROM {VIEW_NAME}
WHERE UPPER(TRIM(CAST(htsc_code AS VARCHAR))) NOT LIKE '%.YKRS'
""").fetchone()[0]
if _source_max_dt is None:
    raise ValueError("stock_basic_data_daily 无可用日线数据，无法确定 END_DATE")
_source_code_set = set(
    con.execute(f"""
    SELECT DISTINCT UPPER(TRIM(CAST(htsc_code AS VARCHAR))) AS htsc_code
    FROM {VIEW_NAME}
    WHERE UPPER(TRIM(CAST(htsc_code AS VARCHAR))) NOT LIKE '%.YKRS'
    """).df()["htsc_code"].astype(str).tolist()
)
_stock_source_code_set = _load_codes_from_market_globs(_existing_market_daily_globs([BASE_PATH]))
if PRODUCTION_SCOPE:
    if not set(PRODUCTION_SCOPE["stock_codes"]).issubset(_stock_source_code_set):
        raise ValueError("生产范围包含不属于真实股票源的代码，拒绝计算")
    _stock_source_code_set &= set(PRODUCTION_SCOPE["stock_codes"])
_non_stock_source_code_set = _source_code_set - _stock_source_code_set
_technical_calendar_globs = _existing_market_daily_globs([BASE_PATH])
if not _technical_calendar_globs:
    raise ValueError("技术因子缺少真实股票交易日历，不能使用指数基点推断交易日")
EXECUTION_TECHNICAL_DATE_INDEX = pd.DatetimeIndex(con.execute(
    "SELECT DISTINCT CAST(time AS DATE) AS trade_date "
    "FROM read_parquet(?, union_by_name=true, hive_partitioning=true) "
    "WHERE time IS NOT NULL ORDER BY trade_date", [_technical_calendar_globs]
).df()["trade_date"]).normalize()
_sector_source_code_set = {
    code for code in _source_code_set if str(code).strip().upper().endswith(".THS")
}
_standard_market_source_code_set = _source_code_set - _sector_source_code_set
_today_dt = pd.Timestamp(datetime.now().date()).floor("D")
_source_end_dt = pd.Timestamp(_source_max_dt).floor("D")
END_DATE = min(_today_dt, _source_end_dt).strftime("%Y-%m-%d")
_requested_end_raw = os.environ.get("ZXW_END_DATE", "").strip()
if _requested_end_raw:
    _requested_end = pd.Timestamp(_normalize_date_str(_requested_end_raw)).floor("D")
    if _requested_end > min(_today_dt, _source_end_dt):
        raise ValueError(f"指定终点超过可用行情终点: {_requested_end.date()}")
    if REPAIR_MODE and _requested_end != pd.Timestamp(REPAIR_END_DATE).floor("D"):
        raise ValueError("ZXW_END_DATE 与 ZXW_REPAIR_END_DATE 必须一致")
    END_DATE = _requested_end.strftime("%Y-%m-%d")
if REPAIR_MODE:
    _repair_start_dt = pd.Timestamp(REPAIR_START_DATE).floor("D")
    _repair_end_dt = pd.Timestamp(REPAIR_END_DATE).floor("D")
    if _repair_start_dt > _repair_end_dt:
        raise ValueError(f"修复起点不能晚于终点: {REPAIR_START_DATE} > {REPAIR_END_DATE}")
    if _repair_end_dt > min(_today_dt, _source_end_dt):
        raise ValueError(
            f"修复终点超过可用行情终点: {REPAIR_END_DATE} > "
            f"{min(_today_dt, _source_end_dt).date()}"
        )
    END_DATE = _repair_end_dt.strftime("%Y-%m-%d")
    print(
        f"[定向修复] 写入区间={REPAIR_START_DATE} ~ {REPAIR_END_DATE}，"
        f"bundle={SELECTED_BUNDLES}，指定因子={TARGET_FACTORS or '全部'}"
    )
if datetime.strptime(START_DATE, "%Y-%m-%d").date() > datetime.strptime(END_DATE, "%Y-%m-%d").date():
    raise ValueError(f"START_DATE（{START_DATE}）不能晚于源数据终点（{END_DATE}）")


def _update_pure_technical_factors(end_date: str) -> None:
    runner_path = Path(__file__).resolve().parent / "纯技术面因子" / "将所有的技术面进行使用.py"
    command = [
        sys.executable,
        "-u",
        str(runner_path),
        "--start-date",
        "2010-01-01",
        "--end-date",
        str(end_date),
        "--output-base-dir",
        FACTOR_LIBRARY_BASE_DIR,
        "--code-batch-size",
        str(PURE_TECHNICAL_CODE_BATCH_SIZE),
        "--max-save-workers",
        "4",
        "--compact-workers",
        "4",
        "--skip-missing-code-check",
    ]
    if REPAIR_MODE:
        command.extend(
            [
                "--repair-start-date",
                str(REPAIR_START_DATE),
                "--repair-end-date",
                str(REPAIR_END_DATE),
            ]
        )
    if SCOPED_RUN:
        command.append("--read-only-state-cache")
    print("纯技术因子预更新: 全市场代码一次性向量化计算")
    subprocess.run(command, cwd=str(runner_path.parent), check=True)


def _target_factors_require_pure_technical() -> bool:
    if not TARGET_FACTORS:
        return True
    cache_path = Path(FACTOR_LIBRARY_BASE_DIR) / "_meta" / "pure_technical_factor_catalog_cache.json"
    try:
        payload = json.loads(cache_path.read_text(encoding="utf-8"))
        pure_factor_ids = {
            str(factor_id).strip()
            for factor_id in payload.get("factor_ids", [])
            if str(factor_id).strip()
        }
    except (OSError, ValueError, TypeError):
        # 缓存不可用时保持原行为，避免漏跑真正的纯技术因子。
        return True
    requested = {
        str(factor_id).strip()
        for factor_id in TARGET_FACTORS
        if str(factor_id).strip()
    }
    return bool(requested & pure_factor_ids)


# 子集/修复运行由下方原生计划按股票、字段和日期计算，不能先全市场预更新一次。
# 常规全量日更保留分批预更新；其已有水位会让下方计划跳过已完成纯技术字段。
if "pure_technical" in selected_bundle_set and not SCOPED_RUN and _target_factors_require_pure_technical():
    _update_pure_technical_factors(END_DATE)
elif "pure_technical" in selected_bundle_set and SCOPED_RUN:
    print("纯技术子集/修复由主计划按代码、字段及日期执行，跳过全市场预更新。")
elif "pure_technical" in selected_bundle_set and TARGET_FACTORS:
    print("指定因子不属于 pure_technical，本次跳过纯技术因子预更新。")
BATCH_COMPLETE_DATE = _get_batch_complete_date(FACTOR_LIBRARY_BASE_DIR)

_peak_valley_v2_existing_map = _load_factor_last_date_map(
    PEAK_VALLEY_V2_LABEL_OUTPUT_BASE_DIR
)
_peak_valley_v2_existing_dates = [
    _peak_valley_v2_existing_map.get(_sanitize_factor_dir_name(factor_id))
    for factor_id in V2_FACTOR_NAME_MAP.values()
]
_peak_valley_v2_source_dates = pd.DatetimeIndex(
    pd.to_datetime(
        con.execute(f"""
        SELECT DISTINCT CAST(time AS DATE) AS trade_date
        FROM {VIEW_NAME}
        WHERE CAST(time AS DATE) <= DATE '{END_DATE}'
          AND UPPER(TRIM(CAST(htsc_code AS VARCHAR))) NOT LIKE '%.YKRS'
        ORDER BY trade_date
        """).df()["trade_date"],
        errors="coerce",
    )
).dropna()
_peak_valley_v2_refresh_plan = plan_peak_valley_v2_refresh(
    _peak_valley_v2_source_dates,
    existing_last_dates=_peak_valley_v2_existing_dates,
    start_date=START_DATE,
    end_date=END_DATE,
    required_factor_count=len(V2_FACTOR_NAME_MAP),
)
_PEAK_VALLEY_V2_NEEDS_REFRESH = bool(
    _peak_valley_v2_refresh_plan["needs_refresh"]
    # 日期、bundle、字段或股票子集均不能额外刷新独立标签库。
    and not SCOPED_RUN
)
_PEAK_VALLEY_V2_QUERY_START = _peak_valley_v2_refresh_plan["query_start"]
_PEAK_VALLEY_V2_WRITE_START = _peak_valley_v2_refresh_plan["write_start"]
_peak_valley_v2_manual_codes = {
    str(code).strip().upper()
    for code in (TARGET_CODES or [])
    if str(code).strip()
}
if PRODUCTION_SCOPE:
    _peak_valley_v2_manual_codes = set(TARGET_CODES or PRODUCTION_SCOPE["stock_codes"])
_PEAK_VALLEY_V2_TARGET_CODES = sorted(
    (_peak_valley_v2_manual_codes or set(_source_code_set))
    - {code for code in _source_code_set if str(code).strip().upper().endswith(".YKRS")}
)
if _PEAK_VALLEY_V2_NEEDS_REFRESH:
    print(
        "[波峰波谷 V2 label] 需要刷新，"
        f"读取起点={pd.Timestamp(_PEAK_VALLEY_V2_QUERY_START).date()}，"
        f"覆盖起点={pd.Timestamp(_PEAK_VALLEY_V2_WRITE_START).date()}，"
        f"标的数={len(_PEAK_VALLEY_V2_TARGET_CODES)}"
    )
else:
    print("[波峰波谷 V2 label] 子集运行，本次不扩展到独立标签库。"
          if SCOPED_RUN else
          "[波峰波谷 V2 label] 12 个标签已覆盖行情终点，本次跳过。")

CLOSE_ALIGNMENT_START_DATE = pd.Timestamp("2026-11-10")
CLOSE_ALIGNED_FACTOR_KEYS = (set(get_macd_lookback_config()["factor_lookback_days"])
    | set(get_kdj_lookback_config()["factor_lookback_days"])
    | set(get_bottom_fishing_lookback_config()["factor_lookback_days"])
    | set(build_ma_class_zxw_bundle(pd.DataFrame({"_catalog": [1.0]}))["factor_dfs"])
    | set(get_chip_structure_lookback_config()["factor_lookback_days"])) | {
    "ma_class_zxw",
    "hong_historical_bottom", "hong_near_historical_bottom", "hong_major_bottom",
    "hong_small_bottom", "hong_mini_bottom", "hong_ultra_mini_bottom",
    "total_buy_signal", "tdx_five_day_level6_no_concentration", "sell_factor_1_5_120",
}

_total_buy_hold_dependencies = {
    "total_buy_signal_adjusted": {"mac_total", "r_condition", "bottom_fishing_score",
        "concentration_total_score", "chip_peak_score", "single_peak_best"},
    "total_buy_signal_adjusted_no_concentration": {"mac_total", "r_condition",
        "bottom_fishing_score", "single_peak_best"},
}
_total_buy_hold_caches = {}
_total_buy_implementation_signature = factor_implementation_signature(
    Path(__file__).with_name("次买入信号_独立全量.py"),
    {"build_total_buy_signal_bundle", "_extend_binary_signal_hold"})
for _hold_key in _total_buy_hold_dependencies:
    _hold_cache = IndependentFactorState(Path(FACTOR_LIBRARY_BASE_DIR) / "_state", _hold_key,
        _hold_key + ":v6_hold_possible_remaining_v1", implementation_signature=_total_buy_implementation_signature)
    if _hold_cache.rows:
        _hold_asof = max(row["last_dt"] for row in _hold_cache.rows.values())
        _hold_prefix = _hold_cache.provenance.get("input_prefixes")
        if not _hold_prefix:
            raise ValueError(f"独立延续缓存缺少输入来源: {_hold_key}")
        if pd.Timestamp(_hold_asof) < pd.Timestamp(END_DATE):
            assert_factor_prefix_unchanged(FACTOR_LIBRARY_BASE_DIR,
                _total_buy_hold_dependencies[_hold_key], _hold_asof, _hold_prefix)
    _total_buy_hold_caches[_hold_key] = _hold_cache

_tdx_state_dependencies = {key: {"mac_total", "r_condition", "kline_bottom", "ma_class_zxw",
    "concentration_total_score", "chip_peak_score", "tdx_bar_count"} for key in (
        "tdx_bar_count", "tdx_strong_bottom", "tdx_super_strong_bottom",
        "tdx_five_day_level6", "tdx_five_day_level6_no_concentration")}
_tdx_state_caches = {}
_tdx_implementation_signature = factor_implementation_signature(
    Path(__file__).with_name("通达信强底信号.py"), {"build_tdx_bottom_alert_bundle"})
for _tdx_key in _tdx_state_dependencies:
    _tdx_cache = IndependentFactorState(Path(FACTOR_LIBRARY_BASE_DIR) / "_state", _tdx_key,
        _tdx_key + ":v6_real_bar_tail_v1", implementation_signature=_tdx_implementation_signature)
    if _tdx_cache.rows:
        _tdx_asof = max(row["last_dt"] for row in _tdx_cache.rows.values())
        _tdx_prefix = _tdx_cache.provenance.get("input_prefixes")
        if not _tdx_prefix:
            raise ValueError(f"强底独立缓存缺少输入来源: {_tdx_key}")
        if pd.Timestamp(_tdx_asof) < pd.Timestamp(END_DATE):
            assert_factor_prefix_unchanged(FACTOR_LIBRARY_BASE_DIR,
                _tdx_state_dependencies[_tdx_key], _tdx_asof, _tdx_prefix)
    _tdx_state_caches[_tdx_key] = _tdx_cache

# 仅在三日逐字段验收与候选种子发布完成后启用。文件存在本身不改变公式。
_daily_checkpoint_caches={}
_financial_event_caches={}
_daily_checkpoint_registry={
    "rsi":("RSI.py",get_rsi_lookback_config),
    "obv":("OBV因子.py",get_obv_lookback_config),
    "kdj":("KDJ因子.py",get_kdj_lookback_config),
    "dynamic_volatility_channel":("动态波动率通道.py",get_dynamic_volatility_channel_lookback_config),
    "hong_bottom_fishing":("洪抄底.py",get_hong_bottom_fishing_lookback_config),
    "boll_strategy":("布林带策略.py",get_boll_strategy_lookback_config),
    "moving_average":("均线因子.py",get_moving_average_lookback_config),
    "volume_drop":("放量下跌因子.py",get_volume_drop_lookback_config),
    "low_volatility":("低波因子.py",get_low_volatility_lookback_config),
    "momentum_common":("板块动量策略常用因子.py",get_momentum_common_lookback_config),
    "donchian_lower":("唐奇安下通道.py",get_donchian_lower_lookback_config),
    "new_hl_ratio":("新HL占比.py",get_new_hl_ratio_lookback_config),
    "macd":("MACD因子.py",get_macd_lookback_config),
    "bottom_fishing":("抄底因子.py",get_bottom_fishing_lookback_config),
    "macd_sell":("卖出MACD.py",get_macd_sell_lookback_config),
    "liquidity":("流动性因子.py",get_liquidity_lookback_config),
    "total_sell_signal":("总卖出信号.py",get_total_sell_signal_lookback_config),
    "total_sell_pair_test":("总卖出信号测试.py",get_total_sell_pair_test_lookback_config),
    "sell_factor_volume":("卖出因子_量能.py",get_sell_factor_volume_lookback_config),
}
_daily_checkpoint_gate=Path(FACTOR_LIBRARY_BASE_DIR)/"_state"/"daily_incremental_enabled.json"
_daily_checkpoint_source_contract=None
if _daily_checkpoint_gate.is_file():
    import ast as _checkpoint_ast
    import hashlib as _checkpoint_hashlib
    _checkpoint_source_options=dict(market_bases=[BASE_PATH,INDEX_BASE_PATH,ETF_BASE_PATH],
        adjustment_base=os.environ.get("ZXW_ADJ_FACTOR_DAILY_PATH",r"D:\database\stock_adj_daily\adj_factor_daily"),
        segments_path=os.environ.get("ZXW_ADJ_SEGMENTS_PATH",r"D:\database\stock_adj_daily\adj_factor_segments.parquet"),
        turnover_base=r"D:\database\qmt_turnover_data")
    _checkpoint_enabled,_checkpoint_old_source=load_independent_input_contract(
        _daily_checkpoint_gate,**_checkpoint_source_options)
    _checkpoint_read_source=market_input_prefixes(**_checkpoint_source_options,
        through_date=END_DATE,previous=_checkpoint_old_source)
    _daily_checkpoint_source_contract=(_checkpoint_enabled,_checkpoint_read_source,_checkpoint_source_options)
    for _bundle_id in _checkpoint_enabled.get("verified_bundles",[]):
        if _bundle_id not in _daily_checkpoint_registry:
            raise ValueError(f"未知独立续算组: {_bundle_id}")
        _module_file,_loader=_daily_checkpoint_registry[_bundle_id]
        _signature=_checkpoint_hashlib.sha256(_checkpoint_ast.dump(_checkpoint_ast.parse(
            Path(__file__).with_name(_module_file).read_text(encoding="utf-8-sig")),
            include_attributes=False).encode("utf-8")).hexdigest()
        if _bundle_id in {"boll_strategy","moving_average","volume_drop","low_volatility",
                           "momentum_common","donchian_lower","new_hl_ratio","macd","bottom_fishing",
                           "macd_sell","liquidity","total_sell_signal","total_sell_pair_test","sell_factor_volume"}:
            _signature=_checkpoint_hashlib.sha256((_signature+numeric_checkpoint_signature()).encode()).hexdigest()
        if _bundle_id in {"bottom_fishing","macd_sell"}:
            _signature=_checkpoint_hashlib.sha256((_signature+_checkpoint_ast.dump(_checkpoint_ast.parse(
                Path(__file__).with_name("MACD因子.py").read_text(encoding="utf-8-sig")),include_attributes=False)).encode()).hexdigest()
        if _bundle_id=="total_sell_signal":
            for _dependency_module in ["布林带策略.py","新HL占比.py"]:
                _signature=_checkpoint_hashlib.sha256((_signature+_checkpoint_ast.dump(_checkpoint_ast.parse(
                    Path(__file__).with_name(_dependency_module).read_text(encoding="utf-8-sig")),include_attributes=False)).encode()).hexdigest()
        _checkpoint_factor_keys=set(_build_bundle_catalog_with_synthetic_data([_bundle_id])[_bundle_id].values())
        # MA30/60 的显示名称被ZXW均线覆盖，仍是卖出组合的全精度内部依赖。
        # 为其单独保存状态，不用Float32正式值或其他因子的缓存替代。
        if _bundle_id=="moving_average":_checkpoint_factor_keys|={"ma_30","ma_60"}
        if _bundle_id=="momentum_common":_checkpoint_factor_keys-=THS_ONLY_FACTOR_KEYS
        _daily_checkpoint_caches[_bundle_id]={key:IndependentFactorState(
            Path(FACTOR_LIBRARY_BASE_DIR)/"_state",key,"daily-checkpoint-v1",
            implementation_signature=_signature, namespace=_bundle_id) for key in sorted(_checkpoint_factor_keys)}
        if any(cache.previous_asof and cache.previous_asof>_checkpoint_old_source["through_date"]
               for cache in _daily_checkpoint_caches[_bundle_id].values()):
            raise ValueError("技术因子缓存晚于来源证据，不能续算")
    for _financial_bundle in _checkpoint_enabled.get("verified_financial_bundles",[]):
        _financial_modules={"stock_fundamental_raw":"股票基本面原始因子", "stock_growth_raw":"股票成长原始因子"}
        if _financial_bundle not in _financial_modules:
            raise ValueError(f"未知财务增量组: {_financial_bundle}")
        _financial_module=importlib.import_module(_financial_modules[_financial_bundle])
        _financial_keys=set(_financial_module.FACTOR_NAME_MAP.values())
        if _financial_bundle=="stock_fundamental_raw":
            _financial_keys-=set(_financial_module.DAILY_VALUATION_FACTOR_KEYS)
        _financial_signature=_checkpoint_hashlib.sha256(_checkpoint_ast.dump(_checkpoint_ast.parse(
            Path(_financial_module.__file__).read_text(encoding="utf-8-sig")),include_attributes=False).encode()).hexdigest()
        _financial_event_caches[_financial_bundle]={key:IndependentFactorState(
            Path(FACTOR_LIBRARY_BASE_DIR)/"_state",key,"financial-events-v1",
            implementation_signature=_financial_signature,namespace=_financial_bundle) for key in sorted(_financial_keys)}

if not SCOPED_RUN and _daily_checkpoint_source_contract:
    _resume_context = dict(state_dir=str(Path(FACTOR_LIBRARY_BASE_DIR)/"_state"),
        target_date=str(pd.Timestamp(END_DATE).date()),
        production_scope=factor_production_scope_summary(PRODUCTION_SCOPE),
        entry_signature=_checkpoint_hashlib.sha256(Path(__file__).read_bytes()).hexdigest())
    for _stores in [*_daily_checkpoint_caches.values(), *_financial_event_caches.values(),
                    _total_buy_hold_caches, _tdx_state_caches]:
        for _store in _stores.values():
            _store.resume_context = _resume_context

# 价格错误的资格标记不能随行情窗口缩短而消失。这里只聚合代码/最早错误
# 日期，不构造历史OHLC矩阵，也不重新计算任何因子。
_composite_history_close_errors = {}
if any(cache.rows for cache in [*_total_buy_hold_caches.values(), *_tdx_state_caches.values()]):
    with duckdb.connect(config={"threads": 2}) as _history_check_conn:
        _history_bad_rows = _history_check_conn.execute("""
            SELECT htsc_code, MIN(time) FROM read_parquet(?, hive_partitioning=true)
            WHERE time <= ? AND (close IS NULL OR NOT isfinite(close) OR close <= 0)
            GROUP BY htsc_code
        """, [str(Path(BASE_PATH) / "year=*/month=*/merged.parquet"), pd.Timestamp(END_DATE)]).fetchall()
    _composite_history_close_errors = {str(code): pd.Timestamp(day) for code, day in _history_bad_rows}

# 因子分片已写出但整批失败时，独立状态尚未提交；必须从各自种子续算，
# 不能因最大因子日期已到目标日而跳过状态或不完整的证券集合。
def _extend_dependent_cache_recovery_dates(recovery, target_date, tdx_caches, hold_caches, sector_asof):
    """失败续跑须重做未提交状态的无状态派生输出，不能只看输出最大日期。"""
    target = pd.Timestamp(target_date)
    result = dict(recovery)
    families = [
        (tdx_caches, {"tdx_signal_e", "tdx_signal_k", "tdx_signal_i", "tdx_signal_r"}),
        (hold_caches, {"total_buy_signal", "super_strong_bottom"}),
    ]
    for caches, keys in families:
        dates = [pd.Timestamp(cache.previous_asof) for cache in caches.values()
                 if cache.previous_asof and pd.Timestamp(cache.previous_asof) < target]
        if dates:
            for key in keys:
                result[key] = min(result.get(key, target), min(dates))
    if sector_asof is not None and pd.Timestamp(sector_asof) < target:
        for key in SECTOR_AGGREGATE_FACTOR_KEYS:
            result[key] = min(result.get(key, target), pd.Timestamp(sector_asof))
    return result


def _collect_active_cache_recovery_dates(
    *, target_date, daily_caches, financial_caches, tdx_caches, hold_caches,
    source_codes, stock_codes, aligned_keys, alignment_start, factor_last_dates,
    allowed_factor_ids=None, sector_asof=None,
):
    """只由活动生产路由的种子请求恢复；V6已接管的旧技术状态保持闲置。"""
    target = pd.Timestamp(target_date)
    boundary = pd.Timestamp(alignment_start) if alignment_start is not None else None
    stock_only = bool(source_codes) and set(source_codes).issubset(stock_codes)
    recovery, inactive = {}, []

    def add(key, store):
        if store.previous_asof and pd.Timestamp(store.previous_asof) < target:
            recovery[key] = min(recovery.get(key, target), pd.Timestamp(store.previous_asof))

    for bundle, stores in daily_caches.items():
        for key, store in stores.items():
            published = factor_last_dates.get(key)
            internal_dependency = bundle == "moving_average" and key in {"ma_30", "ma_60"}
            # 与 _split_canonical_close_plans 的股票路由一致。已有输出已进入
            # V6时期，未来新增日不再消费这一份普通技术种子。不能据字段同名
            # 丢弃TDX/延续等其它owner，也不能跳过旧历史或混合证券路由。
            if (stock_only and key in aligned_keys and not internal_dependency and boundary is not None
                    and published is not None and pd.notna(published)
                    and pd.Timestamp(published) >= boundary and target >= boundary):
                inactive.append({"bundle": bundle, "factor": key,
                    "cache_asof": store.previous_asof, "active_route": "stock_canonical_close"})
                continue
            add(key, store)
    for stores in [*financial_caches.values(), hold_caches, tdx_caches]:
        for key, store in stores.items():
            add(key, store)
    recovery = _extend_dependent_cache_recovery_dates(
        recovery, target, tdx_caches, hold_caches, sector_asof)
    if allowed_factor_ids is not None:
        recovery = {key: day for key, day in recovery.items() if key in allowed_factor_ids}
    return recovery, inactive


_factor_cache_recovery_dates = {}
_factor_last_dt_map = None
_inactive_recovery_checkpoints = []
if not SCOPED_RUN:
    _factor_last_dt_map = _load_factor_last_date_map(FACTOR_LIBRARY_BASE_DIR)
    _sector_recovery_path = Path(FACTOR_LIBRARY_BASE_DIR)/"_state"/"sector_aggregate_latest_state.parquet"
    _sector_recovery_asof = None
    _sector_recovery_enabled = (not PRODUCTION_SCOPE or bool(
        SECTOR_AGGREGATE_FACTOR_KEYS.intersection(PRODUCTION_SCOPE["factor_ids"])))
    if _sector_recovery_enabled and _sector_recovery_path.is_file():
        _sector_recovery_dates = pd.read_parquet(_sector_recovery_path, columns=["last_dt"])["last_dt"]
        if len(_sector_recovery_dates):
            _sector_recovery_asof = pd.to_datetime(_sector_recovery_dates).max()
    _factor_cache_recovery_dates, _inactive_recovery_checkpoints = _collect_active_cache_recovery_dates(
        target_date=END_DATE, daily_caches=_daily_checkpoint_caches,
        financial_caches=_financial_event_caches, tdx_caches=_tdx_state_caches,
        hold_caches=_total_buy_hold_caches, source_codes=_source_code_set,
        stock_codes=_stock_source_code_set, aligned_keys=CLOSE_ALIGNED_FACTOR_KEYS,
        alignment_start=CLOSE_ALIGNMENT_START_DATE, factor_last_dates=_factor_last_dt_map,
        allowed_factor_ids=PRODUCTION_SCOPE["factor_ids"] if PRODUCTION_SCOPE else None,
        sector_asof=_sector_recovery_asof)
    if _inactive_recovery_checkpoints:
        print(f"[缓存恢复规划] {len(_inactive_recovery_checkpoints)} 份普通技术状态已由V6接管，"
              "闲置旧日期不回拉计算起点；活动状态未提交仍按原断点恢复。")
    _recovery_manifest_path = Path(FACTOR_LIBRARY_BASE_DIR)/"_state"/"factor_cache_manifest.json"
    if _recovery_manifest_path.is_file():
        _recovery_manifest = json.loads(_recovery_manifest_path.read_text(encoding="utf-8"))
        if (_recovery_manifest.get("status") == "incomplete"
                and _recovery_manifest.get("asof_date") == str(pd.Timestamp(END_DATE).date())):
            for _key in _recovery_manifest.get("incomplete_factors", []):
                _prior = pd.Timestamp(END_DATE)-pd.Timedelta(days=1)
                _factor_cache_recovery_dates[_key] = min(_factor_cache_recovery_dates.get(_key, _prior), _prior)

PREQUERY_PLAN_DF = pd.DataFrame()
PREQUERY_TARGET_FACTOR_KEYS: set[str] = set()
PREQUERY_SELECTED_BUNDLES = [str(x).strip().lower() for x in SELECTED_BUNDLES]
PREQUERY_EFFECTIVE_START_DATE = START_DATE
PREQUERY_BUNDLE_FACTOR_CATALOG: dict[str, dict[str, str]] = {}
PREQUERY_TARGET_CODES: list[str] = []
PREQUERY_EXECUTION_PLANS: list[dict[str, object]] = []
_needs_all_codes_for_date_tail = False

if AUTO_PLAN_FROM_FACTOR_LIBRARY:
    PREQUERY_BUNDLE_FACTOR_CATALOG = _build_bundle_catalog_with_synthetic_data(SELECTED_BUNDLES)
    _catalog_name_map: dict[str, str] = {}
    for _bundle_name, _mapping in PREQUERY_BUNDLE_FACTOR_CATALOG.items():
        _catalog_name_map.update(_mapping)
    _catalog_factor_keys = {str(v).strip() for v in _catalog_name_map.values() if str(v).strip()}

    if _catalog_name_map:
        if _factor_last_dt_map is None:
            _factor_last_dt_map = _load_factor_last_date_map(FACTOR_LIBRARY_BASE_DIR)
        PREQUERY_PLAN_DF = build_factor_fill_plan(
            factor_dfs_dict={},
            factor_name_map_dict=_catalog_name_map,
            selected_bundles=SELECTED_BUNDLES,
            start_date=START_DATE,
            end_date=END_DATE,
            base_dir=FACTOR_LIBRARY_BASE_DIR,
            buffer_days=LOOKBACK_BUFFER_DAYS,
            manual_targets=TARGET_FACTORS,
            available_factor_keys=_catalog_factor_keys,
            factor_last_dt_map=_factor_last_dt_map,
            batch_complete_date=BATCH_COMPLETE_DATE,
        )
        if not REPAIR_MODE and not PREQUERY_PLAN_DF.empty:
            _v2_signal_rows = PREQUERY_PLAN_DF[
                PREQUERY_PLAN_DF["factor_en"].astype(str).eq(V2_PEAK_VALLEY_SIGNAL_FACTOR_ID)
            ]
            if not _v2_signal_rows.empty:
                _v2_signal_index = _v2_signal_rows.index[0]
                _v2_signal_refresh = plan_v2_peak_valley_signal_refresh(
                    _peak_valley_v2_source_dates,
                    existing_last_date=_factor_last_dt_map.get(V2_PEAK_VALLEY_SIGNAL_FACTOR_ID),
                    start_date=START_DATE,
                    end_date=END_DATE,
                )
                if _v2_signal_refresh["needs_refresh"]:
                    _v2_signal_write_start = pd.Timestamp(
                        _v2_signal_refresh["write_start"]
                    ).floor("D")
                    PREQUERY_PLAN_DF.loc[_v2_signal_index, "status"] = "stale"
                    PREQUERY_PLAN_DF.loc[_v2_signal_index, "plan_start"] = _v2_signal_write_start
                    PREQUERY_PLAN_DF.loc[_v2_signal_index, "write_start"] = _v2_signal_write_start
                    PREQUERY_PLAN_DF.loc[_v2_signal_index, "plan_end"] = pd.Timestamp(END_DATE).floor("D")
                    PREQUERY_PLAN_DF.loc[_v2_signal_index, "reason"] = (
                        f"未来确认信号尾部覆盖，自 {_v2_signal_write_start.date()} 重算"
                    )
        if REPAIR_MODE and not PREQUERY_PLAN_DF.empty:
            # 历史日期可能缺少大量代码，但因子最大日期仍在修复日之后。
            # 修复模式必须强制重算已选因子，不能只依赖最大日期水位。
            _repair_targets = PREQUERY_PLAN_DF.index
            PREQUERY_PLAN_DF.loc[_repair_targets, "status"] = "stale"
            PREQUERY_PLAN_DF.loc[_repair_targets, "reason"] = (
                f"定向修复 {REPAIR_START_DATE} ~ {REPAIR_END_DATE}"
            )
            PREQUERY_PLAN_DF.loc[_repair_targets, "plan_start"] = pd.Timestamp(REPAIR_START_DATE)
            PREQUERY_PLAN_DF.loc[_repair_targets, "write_start"] = pd.Timestamp(REPAIR_START_DATE)
            PREQUERY_PLAN_DF.loc[_repair_targets, "plan_end"] = pd.Timestamp(REPAIR_END_DATE)
        _need_compute = PREQUERY_PLAN_DF[PREQUERY_PLAN_DF["status"].isin(["missing", "stale"])].copy()

        if not _need_compute.empty:
            PREQUERY_TARGET_FACTOR_KEYS = {str(x).strip() for x in _need_compute["factor_en"].astype(str)}
            PREQUERY_SELECTED_BUNDLES = [
                b for b, mapping in PREQUERY_BUNDLE_FACTOR_CATALOG.items()
                if any(str(eng).strip() in PREQUERY_TARGET_FACTOR_KEYS for eng in mapping.values())
            ]
            _, _factor_lookback_days = _load_lookback_registry(PREQUERY_SELECTED_BUNDLES)
            _manual_code_set = {
                str(code).strip().upper()
                for code in (TARGET_CODES or [])
                if str(code).strip()
            }
            _standard_plan_codes = set(_standard_market_source_code_set)
            _sector_plan_codes = set(_sector_source_code_set)
            _all_plan_codes = set(_source_code_set)
            _stock_plan_codes = set(_stock_source_code_set)
            if _manual_code_set:
                _standard_plan_codes &= _manual_code_set
                _sector_plan_codes &= _manual_code_set
                _all_plan_codes &= _manual_code_set
                _stock_plan_codes &= _manual_code_set

            PREQUERY_EXECUTION_PLANS = _build_factor_scope_execution_plans(
                factor_plan_df=PREQUERY_PLAN_DF,
                bundle_factor_catalog=PREQUERY_BUNDLE_FACTOR_CATALOG,
                selected_bundles=PREQUERY_SELECTED_BUNDLES,
                standard_market_codes=_standard_plan_codes,
                all_market_codes=_all_plan_codes,
                stock_codes=_stock_plan_codes,
                sector_codes=_sector_plan_codes,
                factor_lookback_days=_factor_lookback_days,
                buffer_days=LOOKBACK_BUFFER_DAYS,
            )
            if PREQUERY_EXECUTION_PLANS:
                PREQUERY_EFFECTIVE_START_DATE = min(
                    pd.Timestamp(plan["plan_start"]).floor("D")
                    for plan in PREQUERY_EXECUTION_PLANS
                ).strftime("%Y-%m-%d")
                PREQUERY_TARGET_CODES = sorted({
                    str(code).strip().upper()
                    for plan in PREQUERY_EXECUTION_PLANS
                    for code in plan["codes"]
                    if str(code).strip()
                })
        else:
            PREQUERY_SELECTED_BUNDLES = []

if TARGET_CODES and PREQUERY_EXECUTION_PLANS:
    _target_code_unsafe_bundles = {
        "stock_momentum_style",
        "stock_low_volatility_style_score",
        "stock_liquidity_composite",
        "stock_size_style_pure",
        "stock_value_normalized",
        "stock_value_model",
        "stock_value_model_industry_normalized",
        "stock_value_model_multi_board_normalized",
        "stock_growth_normalized",
        "stock_growth_industry_normalized",
        "stock_growth_multi_board_normalized",
        "stock_dividend_normalized",
    }
    _unsafe_target_code_plans = [
        plan
        for plan in PREQUERY_EXECUTION_PLANS
        if str(plan.get("bundle", "")).strip().lower() in _target_code_unsafe_bundles
        or str(plan.get("scope", "")).strip().lower() == "ths_aggregate"
    ]
    if _unsafe_target_code_plans:
        _unsafe_labels = sorted({
            f"{str(plan.get('bundle', '')).strip()}/{str(plan.get('scope', '')).strip()}"
            for plan in _unsafe_target_code_plans
        })
        raise ValueError(
            "ZXW_TARGET_CODES 不能用于横截面标准化或板块聚合因子，"
            "否则每个代码批次会改变比较总体或只聚合部分成分股。"
            f"请对这些计划使用整市场修复: {_unsafe_labels}"
        )

_fallback_target_codes = _resolve_non_stock_fallback_target_codes(
    auto_plan=AUTO_PLAN_FROM_FACTOR_LIBRARY,
    target_codes=TARGET_CODES,
    prequery_target_codes=PREQUERY_TARGET_CODES,
    selected_bundles=PREQUERY_SELECTED_BUNDLES,
    non_stock_source_codes=_non_stock_source_code_set,
    needs_all_codes_for_date_tail=_needs_all_codes_for_date_tail,
)
if _fallback_target_codes and not PREQUERY_TARGET_CODES:
    PREQUERY_TARGET_CODES = _fallback_target_codes
    print(f"[WARN] 本次自动回补限定为非股票日线标的: {len(PREQUERY_TARGET_CODES)} 只")

_bundles_for_query = [
    bundle
    for bundle in (
        PREQUERY_SELECTED_BUNDLES
        if PREQUERY_SELECTED_BUNDLES
        else [str(x).strip().lower() for x in SELECTED_BUNDLES]
    )
    if bundle not in POST_WRITE_DERIVED_BUNDLES
]
_factors_for_query = sorted(PREQUERY_TARGET_FACTOR_KEYS) if PREQUERY_TARGET_FACTOR_KEYS else TARGET_FACTORS
_effective_start_dt = pd.Timestamp(PREQUERY_EFFECTIVE_START_DATE).floor("D")

REQUIRED_LOOKBACK_DAYS = _compute_required_lookback_days(_bundles_for_query, _factors_for_query)
_real_bar_preload_plans = list(PREQUERY_EXECUTION_PLANS)
if not _real_bar_preload_plans:
    _fallback_query_start = max(
        pd.Timestamp(FULL_HISTORY_START_DATE if REQUIRED_LOOKBACK_DAYS >= 10000 else START_DATE).floor("D"),
        _effective_start_dt - pd.Timedelta(days=REQUIRED_LOOKBACK_DAYS),
    )
    _real_bar_preload_plans = [
        {"bundle": bundle, "scope": "legacy_market", "target_keys": list(_factors_for_query or []),
         "codes": list(PREQUERY_TARGET_CODES or TARGET_CODES or _source_code_set),
         "query_start": _fallback_query_start, "plan_start": _effective_start_dt,
         "plan_end": pd.Timestamp(END_DATE), "requires_full_history": REQUIRED_LOOKBACK_DAYS >= 10000}
        for bundle in _bundles_for_query
    ]
_real_bar_preload_plans = _extend_execution_plans_for_real_bars(
    _real_bar_preload_plans, connection=con, market_view=VIEW_NAME,
    stock_codes=_stock_source_code_set, lookback_loaders=BUNDLE_LOOKBACK_LOADERS,
)
if PREQUERY_EXECUTION_PLANS:
    PREQUERY_EXECUTION_PLANS = _real_bar_preload_plans
if PREQUERY_EXECUTION_PLANS:
    QUERY_START_DATE = min(
        pd.Timestamp(plan["query_start"]).floor("D")
        for plan in PREQUERY_EXECUTION_PLANS
    ).strftime("%Y-%m-%d")
else:
    QUERY_START_DATE = max(
        pd.Timestamp(FULL_HISTORY_START_DATE if REQUIRED_LOOKBACK_DAYS >= 10000 else START_DATE).floor("D"),
        _effective_start_dt - pd.Timedelta(days=REQUIRED_LOOKBACK_DAYS),
    ).strftime("%Y-%m-%d")
if _real_bar_preload_plans:
    QUERY_START_DATE = min(pd.Timestamp(QUERY_START_DATE), *[
        pd.Timestamp(plan["query_start"]) for plan in _real_bar_preload_plans
    ]).strftime("%Y-%m-%d")
if _PEAK_VALLEY_V2_NEEDS_REFRESH and _PEAK_VALLEY_V2_QUERY_START is not None:
    QUERY_START_DATE = min(
        pd.Timestamp(QUERY_START_DATE).floor("D"),
        pd.Timestamp(_PEAK_VALLEY_V2_QUERY_START).floor("D"),
    ).strftime("%Y-%m-%d")

print("视图创建完成：", VIEW_NAME)
print("数据路径：", MARKET_DAILY_SOURCE_PATHS)
print("有效日线数据源：", MARKET_DAILY_SOURCE_GLOBS)
print(f"运行模式: {RUN_MODE}（自动缺失检测补写）")
print(f"目标区间: {START_DATE} ~ {END_DATE}（终点=本轮固定日期）")
print(f"整批完成水位: {BATCH_COMPLETE_DATE.date() if BATCH_COMPLETE_DATE is not None else '未初始化'}")
print(f"预估执行bundle: {_bundles_for_query}")
print(f"查询起点(含回看): {QUERY_START_DATE}")
print(f"回看窗口(天): {REQUIRED_LOOKBACK_DAYS}")        
if not PREQUERY_PLAN_DF.empty:
    print("预加载阶段因子库体检概览:")
    display(PREQUERY_PLAN_DF[["factor_cn", "factor_en", "status", "last_dt", "plan_start", "plan_end"]].head(20))


PREQUERY_PLAN_DF[["factor_cn", "factor_en", "status", "last_dt", "plan_start", "plan_end"]]

# 查看有哪些年月分区（可选）
# df_partitions = con.execute(f"SELECT DISTINCT year, month FROM {VIEW_NAME} ORDER BY year, month").df(); print("\n现有分区："); print(df_partitions)

# %% cell 2
# from cgi import print_arguments


# target_codes = ["000905.SZ"]
# codes_str = ", ".join([f"'{code}'" for code in target_codes])

# # df_multi = con.execute(f"SELECT * FROM {VIEW_NAME} WHERE time >= '2010-01-01 00:00:00' AND time <= '2026-04-14 23:59:59' ORDER BY htsc_code, time").df()
# df_multi = con.execute(f"SELECT * FROM {VIEW_NAME} WHERE htsc_code IN ({codes_str}) AND time >= '2026-04-01 00:00:00' AND time <= '2026-04-16 23:59:59' ORDER BY htsc_code, time").df()
# # df_multi[['time','抄底总分']] #and df_multi['time']>'2026-04-01 16:29:18'

# # 这里需要固定时间格式，方便后续的统一时间轴计算
# df_multi['time'] = pd.to_datetime(df_multi['time']).dt.strftime('%Y-%m-%d')

# df_multi#.head(20)

# %% [markdown] cell 3
# # 取多标的

# %% cell 4
# 统一由主流程控制查询区间（含回看窗口），避免每个因子文件重复扫全历史
# 日频数据单次拉取，减少 Python 端多轮 SQL 往返

_execution_code_windows = _build_execution_code_windows(
    _real_bar_preload_plans
)
if _PEAK_VALLEY_V2_NEEDS_REFRESH and _PEAK_VALLEY_V2_TARGET_CODES:
    _peak_valley_v2_code_windows = pd.DataFrame(
        {
            "htsc_code": _PEAK_VALLEY_V2_TARGET_CODES,
            "query_start": pd.Timestamp(_PEAK_VALLEY_V2_QUERY_START).floor("D"),
        }
    )
    _execution_code_windows = (
        pd.concat(
            [_execution_code_windows, _peak_valley_v2_code_windows],
            ignore_index=True,
        )
        .groupby("htsc_code", as_index=False, sort=True)["query_start"]
        .min()
    )
_execution_code_windows_enabled = not _execution_code_windows.empty
if _execution_code_windows_enabled:
    con.register("_zxw_execution_code_windows", _execution_code_windows)

_aggregate_plan_starts = [
    pd.Timestamp(plan["query_start"]).floor("D")
    for plan in globals().get("PREQUERY_EXECUTION_PLANS", [])
    if str(plan.get("scope", "")).strip().lower() == "ths_aggregate"
    and plan.get("query_start") is not None
]
if _aggregate_plan_starts:
    # 行业聚合窗口按真实股票交易日计数；合并行情视图还包含指数/ETF的异常日期。
    _aggregate_stock_globs = _existing_market_daily_globs([BASE_PATH])
    if not _aggregate_stock_globs:
        raise ValueError("板块聚合缺少真实股票行情，不能推断交易日历")
    _aggregate_dates_df = con.execute(
        f"""
        SELECT DISTINCT CAST(time AS DATE) AS trade_date
        FROM read_parquet(?, union_by_name=true, hive_partitioning=true)
        WHERE CAST(time AS DATE) >= DATE '{min(_aggregate_plan_starts).date()}'
          AND CAST(time AS DATE) <= DATE '{END_DATE}'
        ORDER BY trade_date
        """, [_aggregate_stock_globs]
    ).df()
    EXECUTION_AGGREGATE_DATE_INDEX = pd.DatetimeIndex(
        pd.to_datetime(_aggregate_dates_df["trade_date"], errors="coerce").dropna()
    ).floor("D")
else:
    EXECUTION_AGGREGATE_DATE_INDEX = pd.DatetimeIndex([])


def _sql_escape_htsc(code: str) -> str:
    return str(code).strip().upper().replace("'", "''")


def _in_clause_for_batch(batch: list[str]) -> str:
    inner = ", ".join([f"'{_sql_escape_htsc(c)}'" for c in batch])
    return f"AND UPPER(TRIM(CAST(s.htsc_code AS VARCHAR))) IN ({inner})"


ADJ_MODE = "backward"
ADJ_FACTOR_DAILY_BASE_PATH = os.environ.get(
    "ZXW_ADJ_FACTOR_DAILY_PATH",
    r"D:\database\stock_adj_daily\adj_factor_daily",
)
ZXW_USE_ADJ_FACTOR_DAILY = str(os.environ.get("ZXW_USE_ADJ_FACTOR_DAILY", "1")).strip() != "0"
ZXW_FACTOR_DEBUG_TIMING = str(os.environ.get("ZXW_FACTOR_DEBUG_TIMING", "0")).strip() == "1"
_ADJ_FACTOR_DAILY_APPLIED = False
_LAST_WINDOW_BASE_SQL = ""


def _zxw_debug_timing(label: str, start_sec: float) -> None:
    if ZXW_FACTOR_DEBUG_TIMING:
        print(f"[TIMING] {label}: {time.perf_counter() - start_sec:.3f}s")


def _month_start_range_for_adj(start_text: str, end_text: str) -> list[pd.Timestamp]:
    start_dt = pd.Timestamp(start_text).floor("D")
    end_dt = pd.Timestamp(end_text).floor("D")
    cursor = pd.Timestamp(year=start_dt.year, month=start_dt.month, day=1)
    end_cursor = pd.Timestamp(year=end_dt.year, month=end_dt.month, day=1)
    months: list[pd.Timestamp] = []
    while cursor <= end_cursor:
        months.append(cursor)
        cursor = cursor + pd.offsets.MonthBegin(1)
    return months


def _adj_factor_daily_paths_for_window(start_text: str, end_text: str) -> list[str]:
    base = Path(ADJ_FACTOR_DAILY_BASE_PATH)
    if not base.exists():
        return []
    paths: list[str] = []
    for month_start in _month_start_range_for_adj(start_text, end_text):
        path = base / f"year={month_start.year:04d}" / f"month={month_start.month:02d}" / "merged.parquet"
        if path.is_file():
            paths.append(str(path).replace("\\", "/"))
    return paths


def _sql_string_list(values: list[str]) -> str:
    return "[" + ", ".join("'" + str(value).replace("'", "''") + "'" for value in values) + "]"


def _adj_factor_daily_join_sql(data_sql: str) -> str | None:
    global _ADJ_FACTOR_DAILY_APPLIED
    if not ZXW_USE_ADJ_FACTOR_DAILY or str(ADJ_MODE).strip().lower() != "backward":
        return None
    factor_start = (pd.Timestamp(QUERY_START_DATE).floor("D") - pd.Timedelta(days=62)).strftime("%Y-%m-%d")
    paths = _adj_factor_daily_paths_for_window(factor_start, END_DATE)
    if not paths:
        return None
    path_list = _sql_string_list(paths)
    _ADJ_FACTOR_DAILY_APPLIED = True
    return f"""
WITH d AS (
{data_sql}
),
a AS (
    SELECT
        UPPER(TRIM(CAST(htsc_code AS VARCHAR))) AS htsc_code,
        CAST(time AS DATE) AS time,
        MAX(TRY_CAST(adj_factor AS DOUBLE)) AS adj_factor
    FROM read_parquet({path_list}, union_by_name=true)
    WHERE CAST(time AS DATE) >= DATE '{factor_start}'
      AND CAST(time AS DATE) <= DATE '{END_DATE}'
    GROUP BY 1, 2
)
SELECT d.* REPLACE (
    d.open * COALESCE(a.adj_factor, 1.0) AS open,
    d.high * COALESCE(a.adj_factor, 1.0) AS high,
    d.low * COALESCE(a.adj_factor, 1.0) AS low,
    d.close * COALESCE(a.adj_factor, 1.0) AS close
),
    d.close AS close_unadjusted,
    a.adj_factor AS _zxw_adj_factor
FROM d
ASOF LEFT JOIN a
  ON UPPER(TRIM(CAST(d.htsc_code AS VARCHAR))) = a.htsc_code
 AND CAST(d.time AS DATE) >= a.time
"""


def _validate_and_strip_adj_factor(
    frame: pd.DataFrame,
    stock_codes: set[str],
) -> pd.DataFrame:
    """Require adjustment coverage for stocks; indexes and ETFs stay unadjusted."""
    if "_zxw_adj_factor" not in frame.columns:
        return frame
    if "htsc_code" not in frame.columns:
        raise ValueError("adj_factor_daily 校验缺少 htsc_code 列")

    factors = pd.to_numeric(frame.pop("_zxw_adj_factor"), errors="coerce")
    codes = frame["htsc_code"].astype(str).str.strip().str.upper()
    normalized_stock_codes = {
        str(code).strip().upper()
        for code in stock_codes
        if str(code).strip()
    }
    invalid = factors.isna() | ~np.isfinite(factors.to_numpy(dtype=float)) | factors.le(0)
    missing_stock = invalid & codes.isin(normalized_stock_codes)
    if missing_stock.any():
        samples = sorted(codes.loc[missing_stock].drop_duplicates().head(5).tolist())
        raise ValueError(f"adj_factor_daily 无法覆盖全部个股行，样例={samples}")
    return frame


def _select_window_sql(extra_filter: str) -> str:
    global _LAST_WINDOW_BASE_SQL
    if _execution_code_windows_enabled:
        base_sql = f"""
SELECT s.*
FROM {VIEW_NAME} s
INNER JOIN _zxw_execution_code_windows w
  ON UPPER(TRIM(CAST(s.htsc_code AS VARCHAR))) = w.htsc_code
WHERE CAST(s.time AS DATE) >= CAST(w.query_start AS DATE)
  AND CAST(s.time AS DATE) <= DATE '{END_DATE}'
  {extra_filter}
"""
    else:
        base_sql = f"""
SELECT s.*
FROM {VIEW_NAME} s
WHERE CAST(s.time AS DATE) >= DATE '{QUERY_START_DATE}'
  AND CAST(s.time AS DATE) <= DATE '{END_DATE}'
  {extra_filter}
"""
    _LAST_WINDOW_BASE_SQL = base_sql
    joined_sql = _adj_factor_daily_join_sql(base_sql)
    return joined_sql if joined_sql is not None else base_sql


def _execute_window_sql_with_adj_fallback(sql_text: str) -> pd.DataFrame:
    global _ADJ_FACTOR_DAILY_APPLIED
    try:
        frame = con.execute(sql_text).df()
        if _ADJ_FACTOR_DAILY_APPLIED and "_zxw_adj_factor" in frame.columns:
            frame = _validate_and_strip_adj_factor(frame, _stock_source_code_set)
        return frame
    except Exception as exc:
        if not _ADJ_FACTOR_DAILY_APPLIED:
            raise
        print(f"[WARN] adj_factor_daily 快路径失败，回退 adj_factor_segments 复权: {exc}")
        _ADJ_FACTOR_DAILY_APPLIED = False
        return con.execute(_LAST_WINDOW_BASE_SQL).df()


def _distinct_codes_in_window() -> list[str]:
    sql_codes = f"""
    SELECT DISTINCT htsc_code
    FROM {VIEW_NAME}
    WHERE CAST(time AS DATE) >= DATE '{QUERY_START_DATE}'
      AND CAST(time AS DATE) <= DATE '{END_DATE}'
      AND UPPER(TRIM(CAST(htsc_code AS VARCHAR))) NOT LIKE '%.YKRS'
    ORDER BY htsc_code
    """
    return con.execute(sql_codes).df()["htsc_code"].astype(str).tolist()


# 未指定有效标的时按全市场（排除 .YKRS）；若预检发现仅新增代码缺历史，则自动收缩到缺失代码。
_active_target_codes = list(TARGET_CODES) if TARGET_CODES else list(PREQUERY_TARGET_CODES)
_raw_targets = list(_active_target_codes) if _active_target_codes else []
if _raw_targets:
    _ordered_codes = sorted({str(c).strip().upper() for c in _raw_targets if str(c).strip()})
    if not _ordered_codes:
        _ordered_codes = _distinct_codes_in_window()
else:
    _ordered_codes = _distinct_codes_in_window()

_market_compute_bundles = [
    bundle
    for bundle in globals().get("PREQUERY_SELECTED_BUNDLES", [])
    if bundle not in POST_WRITE_DERIVED_BUNDLES
]
_aggregate_only_plan = bool(PREQUERY_EXECUTION_PLANS) and all(
    str(plan.get("scope", "")).strip().lower() == "ths_aggregate"
    for plan in PREQUERY_EXECUTION_PLANS
)
_skip_market_load = (
    AUTO_PLAN_FROM_FACTOR_LIBRARY
    and len(_market_compute_bundles) == 0
    and not _PEAK_VALLEY_V2_NEEDS_REFRESH
)

if _aggregate_only_plan and not _PEAK_VALLEY_V2_NEEDS_REFRESH:
    # 板块聚合直接查询估值源；不需要加载多年个股 OHLC 宽矩阵。
    df_multi = pd.DataFrame(
        columns=["time", "htsc_code", "open", "high", "low", "close", "volume"]
    )
    print("仅板块聚合计划，跳过个股 OHLC 读取。")
elif _skip_market_load:
    print("预加载计划显示无需补写，跳过市场数据读取。")
    df_multi = _execute_window_sql_with_adj_fallback(_select_window_sql("AND FALSE"))
elif not _ordered_codes:
    df_multi = _execute_window_sql_with_adj_fallback(_select_window_sql("AND FALSE"))
else:
    if _execution_code_windows_enabled:
        # 执行窗口表已经同时限定代码和各自起点，无需重复拼接超长 IN 列表。
        _sql = _select_window_sql("AND UPPER(TRIM(CAST(s.htsc_code AS VARCHAR))) NOT LIKE '%.YKRS'")
    elif _raw_targets:
        # 指定标的：单次查询取齐，不再按 100 只分批。
        _sql = _select_window_sql(_in_clause_for_batch(_ordered_codes))
    else:
        # 全市场：单次查询取齐（排除 .YKRS）。
        _sql = _select_window_sql("AND UPPER(TRIM(CAST(s.htsc_code AS VARCHAR))) NOT LIKE '%.YKRS'")

    _market_load_start = time.perf_counter()
    df_multi = _execute_window_sql_with_adj_fallback(_sql)
    _zxw_debug_timing("market_query_with_adj_factor_daily" if _ADJ_FACTOR_DAILY_APPLIED else "market_query", _market_load_start)
    print(f"单次查询完成，记录数={len(df_multi)}")

df_multi["time"] = pd.to_datetime(df_multi["time"]).dt.floor("D")
if "close_unadjusted" not in df_multi.columns:
    df_multi["close_unadjusted"] = df_multi["close"]



if _raw_targets and _ordered_codes:
    print(f"查询标的数: {len(_ordered_codes)}（单次查询）")
else:
    print(f"查询标的: 全市场（已排除 .YKRS），共 {len(_ordered_codes)} 只（单次查询）")
print(f"加载记录数: {len(df_multi)}")

# 这里查看占用内存的
# _df_mem_bytes = int(df_multi.memory_usage(deep=True).sum())
# _df_mem_mb = _df_mem_bytes / (1024 ** 2)
# print(f"DataFrame内存占用: {_df_mem_mb:.2f} MB")

df_multi

# print(f"总记录数: {len(df_multi)}")
# print("\n各股票记录数：")
# print(df_multi.groupby('htsc_code').size())
# print("\n数据预览：")
# print(df_multi.head(10))

# %% cell 5
import gc
from pathlib import Path

import numpy as np
import pandas as pd

ADJ_SEGMENTS_PATH = os.environ.get(
    "ZXW_ADJ_SEGMENTS_PATH",
    r"D:\database\stock_adj_daily\adj_factor_segments.parquet",
)
ADJ_RAW_BASE_PATH = r"D:\database\stock_adj_daily_raw"
_ZXW_RAW_ADJ_VIEW = "_zxw_stock_adj_raw_events"
_OHLC = ("open", "high", "low", "close")
_RAW_EVENT_COLUMNS = (
    "htsc_code",
    "event_date",
    "interest",
    "stockBonus",
    "stockGift",
    "allotNum",
    "allotPrice",
)


def _zxw_ohlc_cols(df: pd.DataFrame) -> list[str]:
    lower = {c.lower(): c for c in df.columns}
    return [lower[k] for k in _OHLC if k in lower]


def _zxw_build_segment_factor_series(segments: pd.DataFrame) -> dict[str, pd.Series]:
    required = {"htsc_code", "begin_date", "xdy"}
    missing = sorted(required.difference(segments.columns))
    if missing:
        raise ValueError(f"adj_factor_segments 缺少字段: {missing}")

    frame = segments.copy()
    frame["htsc_code"] = frame["htsc_code"].astype(str).str.strip().str.upper()
    frame["begin_date"] = pd.to_datetime(frame["begin_date"], errors="coerce").dt.normalize()
    frame["xdy"] = pd.to_numeric(frame["xdy"], errors="coerce")
    invalid = (
        frame["htsc_code"].eq("")
        | frame["begin_date"].isna()
        | frame["xdy"].isna()
        | ~np.isfinite(frame["xdy"].to_numpy(dtype=np.float64))
        | frame["xdy"].le(0)
    )
    if invalid.any():
        samples = frame.loc[invalid, ["htsc_code", "begin_date", "xdy"]].head(5).to_dict("records")
        raise ValueError(f"adj_factor_segments 存在无效分段，样例={samples}")

    frame = frame.sort_values(["htsc_code", "begin_date"], kind="stable")
    duplicated = frame.duplicated(["htsc_code", "begin_date"], keep=False)
    if duplicated.any():
        samples = frame.loc[duplicated, ["htsc_code", "begin_date", "xdy"]].head(5).to_dict("records")
        raise ValueError(f"adj_factor_segments 存在重复起始日，样例={samples}")

    result: dict[str, pd.Series] = {}
    for code, group in frame.groupby("htsc_code", sort=False):
        raw = group["xdy"].to_numpy(dtype=np.float64)
        with np.errstate(over="ignore", invalid="ignore"):
            cumulative = np.cumprod(raw)
        if not np.isfinite(cumulative).all() or (cumulative <= 0).any():
            raise FloatingPointError(f"adj_factor_segments 累乘结果无效: {code}")
        result[str(code)] = pd.Series(
            cumulative,
            index=pd.DatetimeIndex(group["begin_date"]),
            dtype=np.float64,
        )
    return result


def _zxw_load_segment_factor_series(codes: np.ndarray) -> dict[str, pd.Series]:
    path = Path(ADJ_SEGMENTS_PATH)
    if not path.is_file():
        raise FileNotFoundError(f"adj_factor_segments 不存在: {path}")
    target_codes = {str(code).strip().upper() for code in codes if str(code).strip()}
    frame = pd.read_parquet(path, columns=["htsc_code", "begin_date", "xdy"])
    frame["htsc_code"] = frame["htsc_code"].astype(str).str.strip().str.upper()
    if target_codes:
        frame = frame[frame["htsc_code"].isin(target_codes)]
    return _zxw_build_segment_factor_series(frame)


def _zxw_apply_ratio_adjustment(df: pd.DataFrame, mode: str) -> pd.DataFrame:
    cols = _zxw_ohlc_cols(df)
    if not cols:
        raise KeyError("??? open/high/low/close ??????")
    factor_by_code = _zxw_load_segment_factor_series(df["htsc_code"].unique())
    if not factor_by_code:
        print("adj_factor_segments 未命中目标代码，行情保持原始价格")
        return df

    out = df.copy()
    out["htsc_code"] = out["htsc_code"].astype(str).str.strip().str.upper()
    out["time"] = pd.to_datetime(out["time"], errors="coerce").dt.normalize()
    adjusted_rows = 0
    all_values = out[cols].to_numpy(dtype=np.float64, copy=True)
    all_days = out["time"].to_numpy(dtype="datetime64[ns]")
    for code, idx in out.groupby("htsc_code", sort=False).groups.items():
        backward_series = factor_by_code.get(code)
        if backward_series is None or backward_series.empty:
            continue
        row_pos = out.index.get_indexer(idx)
        days = all_days[row_pos]
        locations = backward_series.index.searchsorted(pd.DatetimeIndex(days), side="right") - 1
        covered = locations >= 0
        factors = np.ones(len(days), dtype=np.float64)
        factors[covered] = backward_series.to_numpy(dtype=np.float64)[locations[covered]]
        last_factor = float(backward_series.iloc[-1])
        if mode == "forward":
            factors = factors / (last_factor if last_factor != 0.0 else 1.0)
        values = all_values[row_pos]
        with np.errstate(over="ignore", invalid="ignore"):
            adjusted_values = values * factors[:, None]
        newly_nonfinite = np.isfinite(values) & ~np.isfinite(adjusted_values)
        if newly_nonfinite.any():
            raise FloatingPointError(f"分段复权后价格溢出: {code}")
        all_values[row_pos] = adjusted_values
        adjusted_rows += int(len(row_pos))
    out[cols] = all_values
    print(
        f"adj_factor_segments {ADJ_MODE} 复权: "
        f"分段代码 {len(factor_by_code)} | 已复权 {adjusted_rows} / {len(out)}"
    )
    return out.reset_index(drop=True)


def _zxw_load_raw_adj_events(codes: np.ndarray) -> pd.DataFrame:
    raw_base = Path(ADJ_RAW_BASE_PATH)
    raw_glob = str(raw_base / "year=*" / "month=*" / "merged.parquet").replace("\\", "/")
    if not raw_base.exists() or not list(raw_base.glob("year=*/month=*/merged.parquet")):
        return pd.DataFrame(columns=list(_RAW_EVENT_COLUMNS))
    con.execute(
        f"""
CREATE OR REPLACE VIEW {_ZXW_RAW_ADJ_VIEW} AS
SELECT * FROM read_parquet('{raw_glob}', hive_partitioning=1, union_by_name=True)
"""
    )
    code_extra = _in_clause_for_batch(codes) if _raw_targets else ""
    raw_sql = f"""
SELECT
  UPPER(TRIM(CAST(htsc_code AS VARCHAR))) AS htsc_code,
  CAST(event_date AS DATE) AS event_date,
  TRY_CAST(interest AS DOUBLE) AS interest,
  TRY_CAST(stockBonus AS DOUBLE) AS stockBonus,
  TRY_CAST(stockGift AS DOUBLE) AS stockGift,
  TRY_CAST(allotNum AS DOUBLE) AS allotNum,
  TRY_CAST(allotPrice AS DOUBLE) AS allotPrice
FROM {_ZXW_RAW_ADJ_VIEW}
WHERE htsc_code IS NOT NULL
  AND event_date IS NOT NULL
  AND CAST(event_date AS DATE) <= DATE '{END_DATE}'
  AND UPPER(TRIM(CAST(htsc_code AS VARCHAR))) NOT LIKE '%.YKRS'
  {code_extra}
"""
    events = con.execute(raw_sql).df()
    if events.empty:
        return pd.DataFrame(columns=list(_RAW_EVENT_COLUMNS))
    events["htsc_code"] = events["htsc_code"].astype(str).str.strip().str.upper()
    events["event_date"] = pd.to_datetime(events["event_date"], errors="coerce").dt.normalize()
    for col in ("interest", "stockBonus", "stockGift", "allotNum", "allotPrice"):
        events[col] = pd.to_numeric(events[col], errors="coerce").fillna(0.0).astype(np.float64)
    return (
        events.dropna(subset=["htsc_code", "event_date"])
        .drop_duplicates(subset=["htsc_code", "event_date"], keep="last")
        .sort_values(["htsc_code", "event_date"])
        .reset_index(drop=True)
    )


def _zxw_apply_ordinary_adjustment(df: pd.DataFrame, events: pd.DataFrame, mode: str) -> pd.DataFrame:
    cols = _zxw_ohlc_cols(df)
    if not cols:
        raise KeyError("??? open/high/low/close ??????")
    if events.empty:
        print("??? raw event ?????OHLC ????")
        return df

    out = df.copy()
    out["htsc_code"] = out["htsc_code"].astype(str).str.strip().str.upper()
    out["time"] = pd.to_datetime(out["time"], errors="coerce").dt.normalize()
    event_map = {
        code: g.sort_values("event_date").reset_index(drop=True)
        for code, g in events.groupby("htsc_code", sort=False)
    }

    adjusted_rows = 0
    for code, idx in out.groupby("htsc_code", sort=False).groups.items():
        ev = event_map.get(code)
        if ev is None or ev.empty:
            continue
        row_pos = out.index.get_indexer(idx)
        days = out.iloc[row_pos]["time"].to_numpy(dtype="datetime64[ns]")
        values = out.iloc[row_pos][cols].to_numpy(dtype=np.float64, copy=True)
        event_iter = ev.iloc[::-1].itertuples(index=False) if mode == "backward" else ev.itertuples(index=False)
        for event in event_iter:
            event_day = np.datetime64(pd.Timestamp(event.event_date).normalize())
            ratio = 1.0 + float(event.stockBonus) + float(event.stockGift) + float(event.allotNum)
            if ratio <= 0.0:
                ratio = 1.0
            cash = float(event.interest) + float(event.allotNum) * float(event.allotPrice)
            if mode == "backward":
                mask = days >= event_day
                values[mask, :] = values[mask, :] * ratio + cash
            else:
                mask = days < event_day
                values[mask, :] = (values[mask, :] - cash) / ratio
        out.iloc[row_pos, out.columns.get_indexer(cols)] = values
        adjusted_rows += int(len(row_pos))
    print(f"raw event {ADJ_MODE} ????: ?? {len(event_map)} ? | ? {adjusted_rows} / {len(out)}")
    return out.reset_index(drop=True)


_mode = str(ADJ_MODE).strip().lower()
if _mode not in ("none", "forward", "backward"):
    raise ValueError("ADJ_MODE ??? none / forward / backward")

if _ADJ_FACTOR_DAILY_APPLIED:
    print("ADJ_MODE:", ADJ_MODE, "| 已使用 adj_factor_daily 快路径完成比例后复权")
elif _mode == "none" or _skip_market_load or len(df_multi) == 0:
    if _mode != "none" and len(df_multi) == 0:
        print("df_multi ???????")
else:
    df_multi["htsc_code"] = df_multi["htsc_code"].astype(str).str.strip().str.upper()
    df_multi["time"] = pd.to_datetime(df_multi["time"], errors="coerce").dt.normalize()
    # The fast path already applied adj_factor_daily; otherwise use one multiplier per segment.
    df_multi = _zxw_apply_ratio_adjustment(df_multi, _mode)
    gc.collect()
    df_multi["time"] = pd.to_datetime(df_multi["time"]).dt.floor("D")

print("ADJ_MODE:", ADJ_MODE, "| df_multi ??:", len(df_multi))

# %% cell 6
# df_multi[df_multi['htsc_code']=='600089.SH'].tail(50)

# %% [markdown] cell 7
# # 这里看重复的行数

# %% cell 8
# 查看是否有重复（htsc_code + time）
dup_mask = df_multi.duplicated(subset=['htsc_code', 'time'], keep=False)
n_dup = int(dup_mask.sum())
print(f"重复行数: {n_dup}")

if n_dup > 0:
    print("重复样本（去重前）:")
    print(df_multi[dup_mask].sort_values(['htsc_code', 'time']).head(10))

    before = len(df_multi)
    df_multi = df_multi.drop_duplicates(subset=['htsc_code', 'time'], keep='last').reset_index(drop=True)
    print(f"已去重: {before} -> {len(df_multi)} 行（保留每组最后一条）")
else:
    print("无重复，无需去重")

# %% cell 9
df_multi[df_multi['htsc_code']=='600089.SH'].tail(30)

# %% cell 10
# df_multi = df_multi

# %% [markdown] cell 11
#

# %% [markdown] cell 12
# # 这里得到 不同的属性的表格

# %% cell 13
# dup = df_multi.duplicated(['time', 'htsc_code'], keep=False)
# df_multi[dup].sort_values(['htsc_code', 'time']).tail(20)

# %% cell 14
# 长表只标准化并建立一次索引；每个批次按代码和日期索引切片，不再重复扫描全表。
EXECUTION_MARKET_LONG = _prepare_execution_market_long(df_multi)
del df_multi
gc.collect()

from 筹码结构因子 import load_turnover_wide

TURNOVER_BASE_PATH = r"D:\database\qmt_turnover_data"

# %% [markdown] cell 15
# # 时间测试模块

# %% cell 16
from MACD因子 import build_d_class_factor_bundle
from KDJ因子 import build_kdj_factor_bundle
from 抄底因子 import build_bottom_fishing_factor_bundle
from 洪抄底 import build_bottom_fishing_factor_bundle as build_hong_bottom_fishing_factor_bundle
from RSI import build_rsi_factor_bundle
from OBV因子 import build_obv_factor_bundle
from 唐奇安下通道 import build_donchian_lower_channel_factor_bundle
from 动态波动率通道 import build_dynamic_volatility_channel_factor_bundle
from V2信号波峰波谷 import build_v2_peak_valley_signal_bundle
from 筹码结构因子 import build_chip_structure_factor_bundle, clear_chip_structure_bundle_cache
from 新HL占比 import build_new_hl_ratio_factor_bundle
from 布林带策略 import build_boll_strategy_factor_bundle
from 次买入信号_独立全量 import build_total_buy_signal_bundle
from 总卖出信号 import build_total_sell_signal_bundle
from 卖出MACD import build_macd_sell_factor_bundle
from 总卖出信号测试 import build_total_sell_pair_test_bundle
from 卖出因子_量能 import build_sell_factor_volume_bundle
from 均线因子 import build_moving_average_factor_bundle
from 放量下跌因子 import build_volume_drop_factor_bundle
from 通达信强底信号 import build_tdx_bottom_alert_bundle
from 股票市场数据因子 import build_stock_market_data_factor_bundle
from 股票基本面原始因子 import build_stock_fundamental_raw_factor_bundle
from 股票成长原始因子 import build_stock_growth_raw_factor_bundle
from 股票红利原始因子 import build_stock_dividend_raw_factor_bundle
from valid_bar_utils import compute_bundles_with_valid_bar
from time import perf_counter


def _mask_technical_input_errors(factor_key, frame, *, C, H, L, V, valid_bar, owners, O=None):
    """有真实行情却缺必要输入时保留未知；未核验的递推恢复不自动有效。"""
    # 行业估值/财务聚合自行核验其输入，不依赖本批个股 OHLC 占位矩阵。
    if factor_key in {
        "industry_pb_percentile_3y_mcap", "industry_pb_percentile_3y_median",
        "industry_pb_percentile_mcap", "industry_pb_percentile_median",
        "industry_profit_yoy_mcap", "industry_profit_yoy_median",
    }:
        return frame
    price_bundles = {"macd", "macd_sell", "kdj", "bottom_fishing", "hong_bottom_fishing",
        "rsi", "obv", "donchian_lower", "dynamic_volatility_channel", "new_hl_ratio",
        "boll_strategy", "moving_average", "momentum_common", "low_volatility",
        "pure_technical", "total_buy_signal", "tdx_bottom_alert", "total_sell_signal",
        "total_sell_pair_test", "sell_factor_volume", "v2_peak_valley_signal"}
    owners = set(owners)
    volume_only = factor_key == "volume_ratio_20" or factor_key.startswith("volume_surge_")
    need_price = bool(owners & price_bundles or "volume_drop" in owners) and not volume_only
    need_price |= factor_key == "amihud_20d"
    need_volume = bool(owners & {"obv", "volume_drop", "sell_factor_volume"}) or factor_key.startswith("MFI_")
    if not (need_price or need_volume) or frame.empty:
        return frame
    # 独立聚合可输出本批行情以外的代码；不得用不存在的输入清空其结果。
    input_columns = frame.columns.intersection(C.columns)
    if input_columns.empty:
        return frame
    observed = valid_bar.reindex(index=C.index, columns=input_columns).fillna(False).astype(bool)
    bad = pd.DataFrame(False, index=C.index, columns=input_columns)
    if need_price:
        close = C.reindex(columns=input_columns)
        bad |= observed & (~np.isfinite(close) | close.le(0))
        if O is not None and owners & {"macd", "macd_sell", "bottom_fishing"}:
            opening = O.reindex(columns=input_columns)
            bad |= observed & (~np.isfinite(opening) | opening.le(0))
        if owners & {"macd", "macd_sell", "kdj", "bottom_fishing", "hong_bottom_fishing",
                     "donchian_lower", "dynamic_volatility_channel", "pure_technical", "low_volatility"}:
            high, low = H.reindex(columns=input_columns), L.reindex(columns=input_columns)
            bad |= observed & (~np.isfinite(high) | ~np.isfinite(low) | high.le(0) | low.le(0) | high.lt(low))
    if need_volume:
        volume = V.reindex(columns=input_columns)
        bad |= observed & (~np.isfinite(volume) | volume.lt(0))
    if owners & {"total_buy_signal", "tdx_bottom_alert"}:
        for code, since in globals().get("_composite_history_close_errors", {}).items():
            if code in input_columns:
                bad.loc[C.index >= pd.Timestamp(since), code] = True
    for owner in owners:
        cache=globals().get("_daily_checkpoint_caches",{}).get(owner,{}).get(factor_key)
        if cache is not None:
            for code in input_columns:
                row=cache.pending.get(code,cache.rows.get(code))
                payload=row["payload"] if row else {}
                if "bad_price_date" in payload or "bad_volume_date" in payload:
                    candidates=([payload.get("bad_price_date")] if need_price else [])+([payload.get("bad_volume_date")] if need_volume else [])
                    since=min((value for value in candidates if value),default=None)
                else:
                    since=payload.get("bad_input_date")
                if since:
                    bad.loc[C.index>=pd.Timestamp(since),code]=True
    # 不宣称缺失输入后的有状态/累计指标已自动恢复；有效的重放输入修复
    # 才能移除该标记。当前冻结行情的11股异常均在其历史末尾。
    eligible = observed & ~bad.cummax()
    result = frame.copy()
    result.loc[:, input_columns] = frame.loc[:, input_columns].where(
        eligible.reindex(index=frame.index, columns=input_columns).fillna(False))
    return result


def _merge_bundle_output(output, factor_dfs, factor_name_map):
    factor_dfs.update(output.get("factor_dfs", {}))
    factor_name_map.update(output.get("factor_name_map", {}))


def _merge_incremental_factor_frame(existing, incoming):
    """数值因子仅对新增的小片区补未知，保持已有非空值优先。"""
    if (not existing.index.is_unique or not incoming.index.is_unique
            or not existing.columns.is_unique or not incoming.columns.is_unique
            or not all(pd.api.types.is_float_dtype(dtype) for dtype in existing.dtypes)
            or not all(pd.api.types.is_float_dtype(dtype) for dtype in incoming.dtypes)):
        return existing.combine_first(incoming)
    index = existing.index.join(incoming.index, how="outer")
    columns = existing.columns.join(incoming.columns, how="outer")
    result = existing.reindex(index=index, columns=columns)
    current = result.loc[incoming.index, incoming.columns]
    result.loc[incoming.index, incoming.columns] = current.where(current.notna(), incoming)
    return result


def _execution_needs_observed_bars(bundles, scope, observed, write_start, write_end):
    if scope == "ths_aggregate" or any(
            b.startswith(("stock_fundamental", "stock_growth", "stock_dividend", "stock_value"))
            for b in bundles):
        return True
    return bool(observed.loc[write_start:write_end].to_numpy().any())


# 新版未来日更收盘对齐起点；更早历史由独立原始输入回放重建。
# 该日期不是旧快照已逐项验证新公式的声明；每日仍需通过版本及快照闸门。



def _load_aligned_close_bundle(day):
    day_text = str(pd.Timestamp(day).date())
    cache = globals().setdefault("_aligned_close_bundles", {})
    if day_text not in cache:
        # 盘中与盘后独立运行；盘后只计算并做落盘完整性验收，不与盘中快照逐项对照。
        module_name = "_zxw_after_close_realtime_core"
        module = sys.modules.get(module_name)
        if module is None:
            path = Path(__file__).resolve().parents[1] / "实盘环境/实时因子/realtime_factor_core.py"
            spec = importlib.util.spec_from_file_location(module_name, path)
            module = importlib.util.module_from_spec(spec)
            sys.modules[module_name] = module
            spec.loader.exec_module(module)
        chip_kwargs = {}
        if not globals().get("SCOPED_RUN", True) and globals().get("_daily_checkpoint_source_contract"):
            chip_kwargs = dict(
                chip_state_path=Path(FACTOR_LIBRARY_BASE_DIR)/"_state"/"chip_structure_latest_state.parquet",
                chip_pending_receipt=globals().get("_pending_canonical_chip_state"),
                allowed_codes=(globals().get("PRODUCTION_SCOPE") or {}).get("stock_codes"),
                resume_context=globals().get("_resume_context"))
        cache[day_text] = module.load_close_factor_bundle(
            day_text, verify_saved_snapshot=False, **chip_kwargs)
        if chip_kwargs:
            globals()["_pending_canonical_chip_state"] = cache[day_text]["pending_chip_state"]
        print(f"[收盘对齐] {cache[day_text]['provenance']}", flush=True)
    return cache[day_text]


def _canonical_target_frames(target_keys, dates, codes):
    """只提取目标日期；沿用盘后来源/版本保护，不对照盘中快照。"""
    parts = {}
    for day in pd.DatetimeIndex(dates):
        canonical = _load_aligned_close_bundle(day)["factor_dfs"]
        for key in sorted(target_keys):
            if key not in canonical:
                raise ValueError(f"V6收盘输出缺少受管因子: {key}/{day}")
            parts.setdefault(key, []).append(canonical[key].reindex(index=[day], columns=codes))
    return {key: pd.concat(frames) for key, frames in parts.items()}


def _align_stock_close_factor(factor_key, frame):
    """写入前按同一盘前种子和本地收盘行情重新计算，绝不复制盘中信号。"""
    if factor_key not in CLOSE_ALIGNED_FACTOR_KEYS or frame.empty:
        return frame
    stock_codes = set(globals().get("_stock_source_code_set", set()))
    if not stock_codes.intersection(frame.columns):
        return frame
    out = frame.astype(float, copy=True)
    for day in pd.DatetimeIndex(out.index):
        if day < CLOSE_ALIGNMENT_START_DATE:
            continue
        canonical = _load_aligned_close_bundle(day)["factor_dfs"][factor_key]
        codes = [code for code in out.columns if code in stock_codes and code in canonical.columns]
        missing = [code for code in out.columns if code in stock_codes and code not in canonical.columns]
        out.loc[day, missing] = np.nan
        out.loc[day, codes] = canonical.loc[day, codes].to_numpy(dtype=float)
    return out


def _align_close_dependencies(factors, *, bundles, real_dates, target_factor_keys=None):
    """先对齐依赖，再构建组合；延续信号的历史输入读取新版已落盘真值。"""
    dependencies = {"total_buy_signal", "tdx_bottom_alert", "total_sell_pair_test", "sell_factor_volume"}
    if not set(bundles).intersection(dependencies) or not real_dates:
        return
    dates = [pd.Timestamp(d) for values in real_dates.values() for d in values[-1:]]
    if not dates or max(dates) < CLOSE_ALIGNMENT_START_DATE:
        return
    planned = globals().get("PLANNED_FACTOR_TIME_RANGES",{})
    # V2事后标签等其他任务的回写起点不能扩大当前组合信号的收盘范围。
    target_keys = {str(key) for key in target_factor_keys} if target_factor_keys is not None else None
    starts = [pd.Timestamp(value[0]) for key, value in planned.items()
              if target_keys is None or key in target_keys]
    write_start = max(CLOSE_ALIGNMENT_START_DATE, min(starts) if starts else max(dates))
    required = {"mac_total","r_condition","bottom_fishing_score","kline_bottom","top_escape_score",
                "j_overbought_factor","ma_class_zxw","concentration_total_score","chip_peak_score","single_peak_best"}
    need_history = bool(set(bundles).intersection({"total_buy_signal","tdx_bottom_alert"}))
    stock_codes = set(globals().get("_stock_source_code_set",set()))
    source_cache = globals().setdefault("_canonical_dependency_history",{})
    for key in required.intersection(factors):
        frame = factors[key].astype(float,copy=True)
        nonstocks=[code for code in frame.columns if code not in stock_codes]
        if (nonstocks and globals().get("_daily_checkpoint_caches")
                and isinstance(frame.index,pd.DatetimeIndex)):
            frame.loc[:,nonstocks]=_read_current_factor_dependencies([key],frame.index,nonstocks)[key]
        # 指数/ETF/板块独立批次没有股票收盘依赖，不应读取股票历史或盘前状态。
        if not stock_codes.intersection(frame.columns):
            factors[key]=frame
            continue
        frame_needs_history = need_history and any(
            len(real_dates.get(code, [])) and pd.Timestamp(real_dates[code][0]) < write_start
            for code in frame.columns if code in stock_codes
        )
        history_key = (key,str(write_start.date()))
        if frame_needs_history and history_key not in source_cache:
            paths = sorted((Path(FACTOR_LIBRARY_BASE_DIR)/f"factor={key}").glob("year=*/month=*/merged.parquet"))
            if not paths:
                raise RuntimeError(f"新版组合依赖缺少已重建历史: {key}")
            with duckdb.connect(config={"threads":2}) as read_conn:
                history = read_conn.execute("SELECT time,htsc_code,value FROM read_parquet(?) WHERE time < ?",
                    [[str(path) for path in paths], write_start]).df()
            if history.duplicated(["time","htsc_code"]).any():
                raise ValueError(f"组合依赖历史主键重复: {key}")
            source_cache[history_key] = history.pivot(index="time",columns="htsc_code",values="value")
        if isinstance(frame.index, pd.DatetimeIndex):
            # preserve_dates 路径中的证券共享实际日期轴；按日批量赋值，
            # 避免每个单元格反复构造整个全市场收盘 Series。
            columns = [code for code in frame.columns if code in stock_codes and code in real_dates]
            old_dates = frame.index[frame.index < write_start]
            if frame_needs_history and len(old_dates):
                frame.loc[old_dates, columns] = source_cache[history_key].reindex(
                    index=old_dates, columns=columns).to_numpy(dtype=float)
            for day in frame.index[frame.index >= write_start]:
                canonical = _load_aligned_close_bundle(day)["factor_dfs"][key]
                frame.loc[day, columns] = canonical.reindex(columns=columns).iloc[0].to_numpy(dtype=float)
            factors[key] = frame
            continue
        for code in frame.columns:
            if code not in stock_codes or code not in real_dates:
                continue
            mapped = pd.DatetimeIndex(real_dates[code])
            if isinstance(frame.index,pd.DatetimeIndex):
                mapped = pd.DatetimeIndex(frame.index)
            count = min(len(mapped),len(frame))
            if frame_needs_history:
                prior = source_cache[history_key]
                old_rows = np.flatnonzero(mapped[:count] < write_start)
                if len(old_rows):
                    values = (prior[code].reindex(mapped[old_rows]).to_numpy(dtype=float)
                              if code in prior else np.full(len(old_rows),np.nan))
                    frame.iloc[old_rows,frame.columns.get_loc(code)] = values
            for row in np.flatnonzero(mapped[:count] >= write_start):
                canonical = _load_aligned_close_bundle(mapped[row])["factor_dfs"][key]
                frame.iloc[row,frame.columns.get_loc(code)] = (canonical.iloc[0][code] if code in canonical else np.nan)
        factors[key] = frame


def _read_current_factor_dependencies(keys,dates,codes):
    """读取本轮基础因子的精度保留结果；已完成依赖按显式日期读取。"""
    result={};live=globals().get("_current_dependency_frames",{})
    dates=pd.DatetimeIndex(dates);codes=pd.Index(codes)
    for key in keys:
        frame=pd.DataFrame(np.nan,index=dates,columns=codes)
        paths=[]
        for month in pd.period_range(dates.min(),dates.max(),freq="M"):
            path=Path(FACTOR_LIBRARY_BASE_DIR)/f"factor={key}"/f"year={month.year}"/f"month={month.month:02d}"/"merged.parquet"
            if path.is_file():paths.append(str(path))
        if paths:
            with duckdb.connect(config={"threads":2}) as reader:
                rows=reader.execute("SELECT time,htsc_code,value FROM read_parquet(?) WHERE time BETWEEN ? AND ? AND htsc_code IN (SELECT unnest(?))",
                    [paths,dates.min(),dates.max(),list(codes)]).df()
            if rows.duplicated(["time","htsc_code"]).any():raise ValueError(f"组合依赖主键重复: {key}")
            if len(rows):frame=rows.pivot(index="time",columns="htsc_code",values="value").reindex(index=dates,columns=codes)
        for stores in globals().get("_daily_checkpoint_caches",{}).values():
            store=stores.get(key)
            if store is None:continue
            for code in codes:
                row=store.pending.get(code,store.rows.get(code))
                if not row:continue
                payload=row["payload"]
                for day,value in payload.get("output_tail",{}).get(key,{}).items():
                    if pd.Timestamp(day) not in frame.index:continue
                    bad=payload.get("bad_price_date")
                    if bad and bad<=day:value=None
                    frame.at[pd.Timestamp(day),code]=np.nan if value is None else value
        if key in live:
            observed=live[key];ix=dates.intersection(observed.index);cols=codes.intersection(observed.columns)
            frame.loc[ix,cols]=observed.loc[ix,cols]
        result[key]=frame
    return result


def _compute_daily_checkpoint_bundle(bundle, *, O,H,L,C,V,target_factor_keys=None):
    registered = globals()["_daily_checkpoint_caches"][bundle]
    wanted = set(target_factor_keys) if target_factor_keys is not None else set(registered)
    if bundle == "moving_average": wanted |= {"ma_30", "ma_60"}
    stores = {key: store for key, store in registered.items() if key in wanted}
    dependencies = None
    if bundle in {"total_sell_pair_test", "sell_factor_volume"}:
        keys = (["total_sell_signal", "top_escape_score", "j_overbought_factor", "rsi_6_cross_down_rsi_12",
                 "rsi_6_overbought", "ma_30", "ma_60"] if bundle == "total_sell_pair_test"
                else ["mac_total", "top_escape_score", "j_overbought_factor"])
        dependencies = _read_current_factor_dependencies(keys, C.index, C.columns)
    # liquidity还读换手率；使用已验证的按证券消费前缀内容，排除月文件stamp。
    external = None
    contract = globals().get("_daily_checkpoint_source_contract")
    if bundle == "liquidity" and contract:
        external = {path: {code: item.get("code_hashes", {}).get(code) for code in C.columns}
                    for path, item in contract[1].get("entries", {}).items()}
    return run_resumable_factor_batch(stores, "daily_"+bundle, list(C.columns),
        dict(O=O,H=H,L=L,C=C,V=V,dependencies=dependencies,external=external),
        lambda: _compute_daily_checkpoint_bundle_uncached(bundle, O=O,H=H,L=L,C=C,V=V,
            target_factor_keys=target_factor_keys, checkpoint_dependencies=dependencies))


def _compute_daily_checkpoint_bundle_uncached(bundle, *, O,H,L,C,V,target_factor_keys=None,
                                             checkpoint_dependencies=None):
    registered=globals()["_daily_checkpoint_caches"][bundle]
    if bundle=="moving_average" and target_factor_keys is not None:
        target_factor_keys=set(target_factor_keys)|{"ma_30","ma_60"}
    stores={key:store for key,store in registered.items()
            if target_factor_keys is None or key in target_factor_keys}
    if not stores:
        raise ValueError(f"独立续算缺少目标因子缓存定义: {bundle}")
    initial={}
    for code in C.columns:
        rows=[store.rows.get(code) for store in stores.values()]
        row=rows[0] if all(rows) else None
        if row and any(item!=row for item in rows[1:]):
            raise ValueError(f"独立续算目标因子状态不一致: {bundle}/{code}")
        if not row or not len(C) or pd.Timestamp(row["last_dt"])>C.index[-1]:
            continue
        seed=row["payload"]
        if "read_start" in seed:
            ready=pd.Timestamp(seed["read_start"])==C.index[0]
        else:
            ready=pd.Timestamp(row["last_dt"])<C.index[0]
        if ready:initial[code]=seed
    final={}
    if bundle=="rsi":
        output=build_rsi_factor_bundle(C,initial_states=initial,final_states=final)
    elif bundle=="obv":
        output=build_obv_factor_bundle(C,V,initial_obv=({code:s["initial_obv"] for code,s in initial.items()}
            if initial else None),state_final=final)
    elif bundle=="kdj":
        output=build_kdj_factor_bundle(O,H,L,C,initial_states=initial,final_states=final)
    elif bundle=="dynamic_volatility_channel":
        output=build_dynamic_volatility_channel_factor_bundle(H,L,C,initial_states=initial,final_states=final)
    elif bundle=="hong_bottom_fishing":
        output=build_hong_bottom_fishing_factor_bundle(O,H,L,C,initial_states=initial,final_states=final)
    elif bundle in {"macd","bottom_fishing","macd_sell"}:
        from MACD因子 import operator_checkpoint_scope
        builder={"macd":build_d_class_factor_bundle,"bottom_fishing":build_bottom_fishing_factor_bundle,
                 "macd_sell":build_macd_sell_factor_bundle}[bundle]
        output,final=compute_numerical_checkpoint(builder,dict(O=O,H=H,L=L,C=C),initial_states=initial,
            owner=bundle,window=32,context_bars=32,operator_scope=operator_checkpoint_scope)
    elif bundle=="liquidity":
        output=build_liquidity_factor_bundle(C,stock_codes=list(C.columns),
            initial_states=initial,final_states=final,valid_bar=pd.DataFrame(True,index=C.index,columns=C.columns))
    elif bundle in {"total_sell_pair_test","sell_factor_volume"}:
        keys=(["total_sell_signal","top_escape_score","j_overbought_factor","rsi_6_cross_down_rsi_12",
               "rsi_6_overbought","ma_30","ma_60"] if bundle=="total_sell_pair_test"
              else ["mac_total","top_escape_score","j_overbought_factor"])
        dependencies=(checkpoint_dependencies if checkpoint_dependencies is not None
                      else _read_current_factor_dependencies(keys,C.index,C.columns))
        inputs=dict(O=O,H=H,L=L,C=C,V=V,**{"dep__"+key:frame for key,frame in dependencies.items()})
        def builder(**frames):
            pre={key[5:]:value for key,value in frames.items() if key.startswith("dep__")}
            raw={key:value for key,value in frames.items() if not key.startswith("dep__")}
            function=build_total_sell_pair_test_bundle if bundle=="total_sell_pair_test" else build_sell_factor_volume_bundle
            return function(**raw,precomputed_factors=pre)
        output,final=compute_numerical_checkpoint(builder,inputs,initial_states=initial,owner=bundle,
            window=160 if bundle=="sell_factor_volume" else 2,context_bars=1)
    elif bundle in {"boll_strategy","moving_average","volume_drop","low_volatility",
                    "momentum_common","donchian_lower","new_hl_ratio","total_sell_signal"}:
        builders={
            "boll_strategy":(build_boll_strategy_factor_bundle,dict(C=C)),
            "moving_average":(build_moving_average_factor_bundle,dict(C=C)),
            "volume_drop":(build_volume_drop_factor_bundle,dict(C=C,V=V)),
            "low_volatility":(build_low_volatility_factor_bundle,dict(C=C,H=H,L=L)),
            "momentum_common":(build_momentum_factor_bundle,dict(C=C)),
            "donchian_lower":(build_donchian_lower_channel_factor_bundle,dict(C=C)),
            "new_hl_ratio":(build_new_hl_ratio_factor_bundle,dict(C=C)),
            "total_sell_signal":(build_total_sell_signal_bundle,dict(C=C)),
        }
        builder,inputs=builders[bundle]
        output,final=compute_numerical_checkpoint(builder,inputs,initial_states=initial,owner=bundle)
    else:
        raise ValueError(f"无独立续算实现: {bundle}")
    for code,payload in final.items():
        payload["last_date"]=str(pd.Timestamp(C.index[-1]).date())
        price_bad=~np.isfinite(C[code])|C[code].le(0)
        if bundle in {"kdj","dynamic_volatility_channel","hong_bottom_fishing","low_volatility","donchian_lower",
                       "macd","macd_sell","bottom_fishing"}:
            price_bad|=~np.isfinite(H[code])|~np.isfinite(L[code])|H[code].le(0)|L[code].le(0)|H[code].lt(L[code])
        if bundle in {"macd","macd_sell","bottom_fishing"}:
            price_bad|=~np.isfinite(O[code])|O[code].le(0)
        volume_bad=~np.isfinite(V[code])|V[code].lt(0)
        for key,mask in [("bad_price_date",price_bad),("bad_volume_date",volume_bad)]:
            prior=(initial.get(code,{}).get(key)
                   or initial.get(code,{}).get("bad_input_date"))
            candidates=([pd.Timestamp(prior)] if prior else [])+list(C.index[mask.to_numpy()])
            payload[key]=str(min(candidates).date()) if candidates else None
        payload=freeze_factor_payload(payload)
        for key,store in stores.items():
            if key not in output["factor_dfs"] or code not in output["factor_dfs"][key].columns:
                continue
            old=store.rows.get(code)
            if not old or old["last_dt"]<=payload["last_date"]:
                store.stage(code,payload["last_date"],payload)
    return output


def _compute_composite_checkpoint(bundle, *, O,H,L,C,V,valid_bar,dependencies):
    stores = globals().get("_total_buy_hold_caches" if bundle == "total_buy_signal" else "_tdx_state_caches", {})
    def calculate():
        initial, final = {}, {}
        if isinstance(C.index, pd.DatetimeIndex) and len(C):
            for key, store in stores.items():
                initial[key] = {code: (row["payload"]["possible_remaining"]
                    if bundle == "total_buy_signal" else row["payload"]) for code in C.columns
                    if (row := store.before(code, C.index.min())) is not None}
        if bundle == "total_buy_signal":
            kwargs = dict(hold_initial_states=initial, hold_final_states=final) if stores else {}
            output = build_total_buy_signal_bundle(O=O,H=H,L=L,C=C,V=V,
                precomputed_factors=dependencies, **kwargs)
        else:
            kwargs = dict(state_initial=initial, state_final=final) if stores else {}
            output = build_tdx_bottom_alert_bundle(O=O,H=H,L=L,C=C,V=V,
                valid_bar=valid_bar if valid_bar is not None else C.notna(),
                precomputed_factors=dependencies, **kwargs)
        if isinstance(C.index, pd.DatetimeIndex) and len(C):
            for key, states in final.items():
                for code, payload in states.items():
                    old = stores[key].rows.get(code)
                    if not old or pd.Timestamp(old["last_dt"]) <= C.index[-1]:
                        stores[key].stage(code, C.index[-1],
                            {"possible_remaining": payload} if bundle == "total_buy_signal" else payload)
        return output
    return run_resumable_factor_batch(stores, "composite_"+bundle, list(C.columns),
        dict(O=O,H=H,L=L,C=C,V=V,valid_bar=valid_bar,dependencies=dependencies), calculate)


def _compute_selected_bundles_raw(
    O,
    H,
    L,
    C,
    V,
    selected_bundles,
    T=None,
    enable_bottom_cache=True,
    valid_bar=None,
    target_factor_keys=None,
    alignment_dates=None,
):
    selected_bundle_set = {str(x).strip().lower() for x in selected_bundles}
    bundle_outputs = []
    shared_factor_dfs = {}
    shared_factor_name_map = {}
    bundle_cache = globals().setdefault("_bundle_cache", {})

    def _add(bundle_key, output):
        bundle_outputs.append(output)
        _merge_bundle_output(output, shared_factor_dfs, shared_factor_name_map)

    def _need(*bundle_keys):
        return any(key in selected_bundle_set for key in bundle_keys)

    if (len(selected_bundle_set)==1 and isinstance(C.index,pd.DatetimeIndex)
            and next(iter(selected_bundle_set)) in globals().get("_daily_checkpoint_caches",{})):
        key=next(iter(selected_bundle_set))
        _add(key,_compute_daily_checkpoint_bundle(key,O=O,H=H,L=L,C=C,V=V,
            target_factor_keys=target_factor_keys))
        return selected_bundle_set,bundle_outputs

    # 这些组合的股票依赖会被 _align_close_dependencies 全部替换为已发布
    # 历史及当天同版收盘值，不能先把同一段 MAC/KDJ/筹码再算一遍。
    # 混合证券、独立基础因子、旧版日期仍走原路径。
    reusable_composites = {"total_buy_signal", "tdx_bottom_alert"}
    stock_columns = set(globals().get("_stock_source_code_set", set()))
    real_last_dates = [pd.Timestamp(values[-1]) for values in (alignment_dates or {}).values() if len(values)]
    if (selected_bundle_set and selected_bundle_set <= reusable_composites
            and len(C.columns) and (set(C.columns) <= stock_columns or bool(globals().get("_daily_checkpoint_caches")))
            and set(C.columns) <= set(alignment_dates or {})
            and real_last_dates and max(real_last_dates) >= CLOSE_ALIGNMENT_START_DATE):
        dependency_keys = {"mac_total", "r_condition", "concentration_total_score", "chip_peak_score"}
        if "total_buy_signal" in selected_bundle_set:
            dependency_keys.update({"bottom_fishing_score", "single_peak_best"})
        if "tdx_bottom_alert" in selected_bundle_set:
            dependency_keys.update({"kline_bottom", "ma_class_zxw"})
        shared_factor_dfs = {
            key: pd.DataFrame(np.nan, index=C.index, columns=C.columns)
            for key in dependency_keys
        }
        _align_close_dependencies(shared_factor_dfs, bundles=selected_bundle_set,
                                  real_dates=alignment_dates, target_factor_keys=target_factor_keys)
        if "total_buy_signal" in selected_bundle_set:
            _add("total_buy_signal", _compute_composite_checkpoint("total_buy_signal",
                O=O,H=H,L=L,C=C,V=V,valid_bar=valid_bar,dependencies=shared_factor_dfs))
        if "tdx_bottom_alert" in selected_bundle_set:
            _add("tdx_bottom_alert", _compute_composite_checkpoint("tdx_bottom_alert",
                O=O,H=H,L=L,C=C,V=V,valid_bar=valid_bar,dependencies=shared_factor_dfs))
        return selected_bundle_set, bundle_outputs

    if _need("macd", "total_buy_signal", "tdx_bottom_alert", "sell_factor_volume"):
        output = build_d_class_factor_bundle(O=O, H=H, L=L, C=C)
        if "macd" in selected_bundle_set:
            _add("macd", output)
        else:
            _merge_bundle_output(output, shared_factor_dfs, shared_factor_name_map)

    if _need("kdj", "total_buy_signal", "tdx_bottom_alert", "total_sell_pair_test", "sell_factor_volume"):
        output = build_kdj_factor_bundle(O=O, H=H, L=L, C=C)
        if "kdj" in selected_bundle_set:
            _add("kdj", output)
        else:
            _merge_bundle_output(output, shared_factor_dfs, shared_factor_name_map)

    if _need("bottom_fishing", "total_buy_signal", "tdx_bottom_alert", "total_sell_pair_test", "sell_factor_volume"):
        cache_key = ("bottom_fishing", id(O), id(H), id(L), id(C), len(O.index), len(O.columns))
        if enable_bottom_cache and cache_key in bundle_cache:
            output = bundle_cache[cache_key]
        else:
            output = build_bottom_fishing_factor_bundle(O=O, H=H, L=L, C=C)
            if enable_bottom_cache:
                bundle_cache[cache_key] = output
        if "bottom_fishing" in selected_bundle_set:
            _add("bottom_fishing", output)
        else:
            _merge_bundle_output(output, shared_factor_dfs, shared_factor_name_map)

    if _need("rsi", "total_sell_pair_test"):
        output = build_rsi_factor_bundle(C=C)
        if "rsi" in selected_bundle_set:
            _add("rsi", output)
        else:
            _merge_bundle_output(output, shared_factor_dfs, shared_factor_name_map)

    if _need("total_sell_signal", "total_sell_pair_test"):
        output = build_total_sell_signal_bundle(C=C)
        if "total_sell_signal" in selected_bundle_set:
            _add("total_sell_signal", output)
        else:
            _merge_bundle_output(output, shared_factor_dfs, shared_factor_name_map)

    if _need("moving_average", "tdx_bottom_alert", "total_sell_pair_test"):
        output = build_moving_average_factor_bundle(
            C=C,
            windows=(5, 10, 15, 20, 30, 40, 50, 60, 70, 120),
            selected_factors=(
                target_factor_keys
                if "moving_average" in selected_bundle_set
                and not _need("tdx_bottom_alert", "total_sell_pair_test")
                else None
            ),
        )
        if "moving_average" in selected_bundle_set:
            _add("moving_average", output)
        else:
            _merge_bundle_output(output, shared_factor_dfs, shared_factor_name_map)

    if _need("chip_structure", "total_buy_signal", "tdx_bottom_alert"):
        _chip_stock_codes = {
            str(code).strip().upper()
            for code in globals().get("_stock_source_code_set", set())
            if str(code).strip()
        }
        _chip_columns = [
            code for code in C.columns
            if str(code).strip().upper() in _chip_stock_codes
        ]
        output = build_chip_structure_factor_bundle(
            H=H.loc[:, _chip_columns],
            L=L.loc[:, _chip_columns],
            C=C.loc[:, _chip_columns],
            V=V.loc[:, _chip_columns],
            T=T.loc[:, _chip_columns] if T is not None else None,
        )
        if "chip_structure" in selected_bundle_set:
            # 筹码仅有真实个股列；valid-bar 合并不能将指数/ETF/板块补回结果。
            output["factor_merge_policies"] = {
                key: {"preserve_columns": True} for key in output.get("factor_dfs", {})
            }
            _add("chip_structure", output)
        else:
            _merge_bundle_output(output, shared_factor_dfs, shared_factor_name_map)

    if "hong_bottom_fishing" in selected_bundle_set:
        _add("hong_bottom_fishing", build_hong_bottom_fishing_factor_bundle(O=O, H=H, L=L, C=C))
    if "obv" in selected_bundle_set:
        _add("obv", build_obv_factor_bundle(C=C, V=V))
    if "donchian_lower" in selected_bundle_set:
        _add("donchian_lower", build_donchian_lower_channel_factor_bundle(C=C, n=10))
    if "dynamic_volatility_channel" in selected_bundle_set:
        _add("dynamic_volatility_channel", build_dynamic_volatility_channel_factor_bundle(H=H, L=L, C=C, high_window=20, atr_window=14, atr_multiplier=1.5))
    if "v2_peak_valley_signal" in selected_bundle_set:
        _add("v2_peak_valley_signal", build_v2_peak_valley_signal_bundle(C=C))
    if "new_hl_ratio" in selected_bundle_set:
        _add("new_hl_ratio", build_new_hl_ratio_factor_bundle(C=C, window=20))
    if "boll_strategy" in selected_bundle_set:
        _add("boll_strategy", build_boll_strategy_factor_bundle(C=C, window=20, k=2.0))
    if "macd_sell" in selected_bundle_set:
        _add("macd_sell", build_macd_sell_factor_bundle(O=O, H=H, L=L, C=C))
    if "volume_drop" in selected_bundle_set:
        _add("volume_drop", build_volume_drop_factor_bundle(C=C, V=V, volume_window=20))
    if "momentum_common" in selected_bundle_set:
        _add("momentum_common", build_momentum_factor_bundle(C=C))
    if "low_volatility" in selected_bundle_set:
        _add("low_volatility", build_low_volatility_factor_bundle(C=C, H=H, L=L))

    _align_close_dependencies(shared_factor_dfs,bundles=selected_bundle_set,
                              real_dates=alignment_dates,target_factor_keys=target_factor_keys)
    if "total_buy_signal" in selected_bundle_set:
        _add("total_buy_signal", build_total_buy_signal_bundle(O=O, H=H, L=L, C=C, V=V, precomputed_factors=shared_factor_dfs))
    if "total_sell_pair_test" in selected_bundle_set:
        _add("total_sell_pair_test", build_total_sell_pair_test_bundle(O=O, H=H, L=L, C=C, V=V, precomputed_factors=shared_factor_dfs))
    if "sell_factor_volume" in selected_bundle_set:
        _add("sell_factor_volume", build_sell_factor_volume_bundle(O=O, H=H, L=L, C=C, V=V, precomputed_factors=shared_factor_dfs))
    if "tdx_bottom_alert" in selected_bundle_set:
        _add("tdx_bottom_alert", build_tdx_bottom_alert_bundle(O=O, H=H, L=L, C=C, V=V, valid_bar=valid_bar if valid_bar is not None else C.notna(), precomputed_factors=shared_factor_dfs))

    return selected_bundle_set, bundle_outputs


def _momentum_compute_paths(requested_factor_keys: set[str]) -> tuple[bool, bool]:
    known_market_keys = SECTOR_MARKET_FACTOR_KEYS | SECTOR_ONLY_MARKET_FACTOR_KEYS
    known_factor_keys = known_market_keys | THS_ONLY_FACTOR_KEYS
    unknown_targets = requested_factor_keys - known_factor_keys
    compute_market_path = (
        not requested_factor_keys
        or bool(requested_factor_keys & known_market_keys)
        or bool(unknown_targets)
    )
    compute_aggregate_path = (
        not requested_factor_keys
        or bool(requested_factor_keys & THS_ONLY_FACTOR_KEYS)
        or bool(unknown_targets)
    )
    return compute_market_path, compute_aggregate_path


def compute_selected_bundles(
    O,
    H,
    L,
    C,
    V,
    selected_bundles,
    T=None,
    enable_bottom_cache=True,
    valid_bar=None,
    target_factor_keys=None,
    unadjusted_close=None,
):
    if valid_bar is None:
        valid_bar = globals().get("VALID_BAR", C.notna())
    requested_bundles = [str(item).strip().lower() for item in selected_bundles]
    direct_bundles = {
        "momentum_common",
        "low_volatility",
        "liquidity",
        "stock_market_data",
        "stock_fundamental_raw",
        "stock_growth_raw",
        "stock_dividend_raw",
        "pure_technical",
    }
    shared_bundles = [item for item in requested_bundles if item not in direct_bundles]
    if shared_bundles:
        raw_compute = _compute_selected_bundles_raw
        alignment_dates = None
        if (set(shared_bundles).intersection({"total_buy_signal","tdx_bottom_alert","total_sell_pair_test","sell_factor_volume"})
                and isinstance(C.index,pd.DatetimeIndex) and len(C.index) and C.index.max() >= CLOSE_ALIGNMENT_START_DATE):
            alignment_dates = {code:C.index[valid_bar[code].to_numpy(dtype=bool)] for code in C.columns}
        if target_factor_keys is not None or alignment_dates is not None:
            raw_compute = lambda **kwargs: _compute_selected_bundles_raw(
                **kwargs,
                target_factor_keys=target_factor_keys,
                alignment_dates=alignment_dates,
            )
        selected_bundle_set, bundle_outputs = compute_bundles_with_valid_bar(
            raw_compute,
            O=O,
            H=H,
            L=L,
            C=C,
            V=V,
            selected_bundles=shared_bundles,
            T=T,
            valid_bar=valid_bar,
            enable_bottom_cache=enable_bottom_cache,
            compact_leading=True,
            preserve_dates=bool(set(shared_bundles) & ({"chip_structure", "total_buy_signal", "tdx_bottom_alert", "v2_peak_valley_signal"}
                | set(globals().get("_daily_checkpoint_caches",{})))),
        )
    else:
        selected_bundle_set, bundle_outputs = set(), []

    if "pure_technical" in requested_bundles:
        selected_bundle_set.add("pure_technical")
        requested_factor_keys = {
            str(item).strip()
            for item in (target_factor_keys or [])
            if str(item).strip()
        }
        for output in iter_pure_technical_factor_bundles(
                O=O,
                H=H,
                L=L,
                C=C,
                V=V,
                valid_bar=valid_bar,
                selected_factors=requested_factor_keys or None,
            ):
            bundle_outputs.append(
                {
                    **output,
                    "factor_name_map": _factor_storage_name_map(
                        "pure_technical",
                        dict(output.get("factor_name_map", {})),
                    ),
                }
            )

    if "stock_market_data" in requested_bundles:
        selected_bundle_set.add("stock_market_data")
        known_stock_codes = {
            str(code).strip().upper()
            for code in globals().get("_stock_source_code_set", set())
            if str(code).strip()
        }
        batch_stock_codes = {
            str(code).strip().upper()
            for code in C.columns
            if str(code).strip().upper() in known_stock_codes
        }
        bundle_outputs.append(
            build_stock_market_data_factor_bundle(
                C=C,
                stock_codes=batch_stock_codes,
            )
        )

    if "liquidity" in requested_bundles:
        selected_bundle_set.add("liquidity")
        known_stock_codes = {
            str(code).strip().upper()
            for code in globals().get("_stock_source_code_set", set())
            if str(code).strip()
        }
        batch_stock_codes = {
            str(code).strip().upper()
            for code in C.columns
            if str(code).strip().upper() in known_stock_codes
        }
        if "liquidity" in globals().get("_daily_checkpoint_caches",{}):
            cols=[c for c in C.columns if c in batch_stock_codes]
            _,liquidity_outputs=compute_bundles_with_valid_bar(
                lambda **kwargs: _compute_selected_bundles_raw(
                    **kwargs, target_factor_keys=target_factor_keys),
                O=O[cols],H=H[cols],L=L[cols],C=C[cols],V=V[cols],selected_bundles=["liquidity"],
                valid_bar=valid_bar[cols],enable_bottom_cache=False,preserve_dates=True)
            bundle_outputs.extend(liquidity_outputs)
        else:
            bundle_outputs.append(build_liquidity_factor_bundle(C=C,stock_codes=batch_stock_codes,valid_bar=valid_bar))

    if "low_volatility" in requested_bundles:
        known_stock_codes = {
            str(code).strip().upper()
            for code in globals().get("_stock_source_code_set", set())
            if str(code).strip()
        }
        batch_stock_codes = {
            str(code).strip().upper()
            for code in C.columns
            if str(code).strip().upper() in known_stock_codes
        }
        stock_columns = [code for code in C.columns if str(code).strip().upper() in batch_stock_codes]
        stock_valid_bar = (
            valid_bar.loc[:, stock_columns].astype(bool)
        )
        low_vol_selected, low_vol_outputs = compute_bundles_with_valid_bar(
            lambda **kwargs: _compute_selected_bundles_raw(
                **kwargs, target_factor_keys=target_factor_keys),
            O=O.loc[:, stock_columns],
            H=H.loc[:, stock_columns],
            L=L.loc[:, stock_columns],
            C=C.loc[:, stock_columns],
            V=V.loc[:, stock_columns],
            selected_bundles=["low_volatility"],
            T=None,
            valid_bar=stock_valid_bar,
            enable_bottom_cache=False,
            preserve_dates="low_volatility" in globals().get("_daily_checkpoint_caches",{}),
        )
        selected_bundle_set.update(low_vol_selected)
        bundle_outputs.extend(low_vol_outputs)

    if "stock_fundamental_raw" in requested_bundles:
        selected_bundle_set.add("stock_fundamental_raw")
        known_stock_codes = {
            str(code).strip().upper()
            for code in globals().get("_stock_source_code_set", set())
            if str(code).strip()
        }
        batch_stock_codes = {
            str(code).strip().upper()
            for code in globals().get("_execution_plan", {}).get("codes", C.columns)
            if str(code).strip().upper() in known_stock_codes
        }
        # 财务按观察日计算；没有近期K线不应从已规划财务证券集合消失。
        # 仅增加未知的矩阵坐标，不填价格、不改变技术因子的真实观测掩码。
        financial_close = C.reindex(columns=sorted(batch_stock_codes))
        bundle_outputs.append(
            build_stock_fundamental_raw_factor_bundle(
                C=financial_close,
                stock_codes=batch_stock_codes,
                target_factor_keys=target_factor_keys,
                factor_state_stores=globals().get("_financial_event_caches",{}).get("stock_fundamental_raw"),
            )
        )

    if "stock_growth_raw" in requested_bundles:
        selected_bundle_set.add("stock_growth_raw")
        known_stock_codes = {
            str(code).strip().upper()
            for code in globals().get("_stock_source_code_set", set())
            if str(code).strip()
        }
        batch_stock_codes = {
            str(code).strip().upper()
            for code in globals().get("_execution_plan", {}).get("codes", C.columns)
            if str(code).strip().upper() in known_stock_codes
        }
        financial_close = C.reindex(columns=sorted(batch_stock_codes))
        bundle_outputs.append(
            build_stock_growth_raw_factor_bundle(
                C=financial_close,
                stock_codes=batch_stock_codes,
                target_factor_keys=target_factor_keys,
                factor_state_stores=globals().get("_financial_event_caches",{}).get("stock_growth_raw"),
            )
        )

    if "stock_dividend_raw" in requested_bundles:
        selected_bundle_set.add("stock_dividend_raw")
        known_stock_codes = {
            str(code).strip().upper()
            for code in globals().get("_stock_source_code_set", set())
            if str(code).strip()
        }
        batch_stock_codes = {
            str(code).strip().upper()
            for code in globals().get("_execution_plan", {}).get("codes", C.columns)
            if str(code).strip().upper() in known_stock_codes
        }
        financial_close = C.reindex(columns=sorted(batch_stock_codes))
        bundle_outputs.append(
            build_stock_dividend_raw_factor_bundle(
                C=financial_close,
                stock_codes=batch_stock_codes,
                unadjusted_close=unadjusted_close,
            )
        )

    if "momentum_common" in requested_bundles:
        selected_bundle_set.add("momentum_common")
        requested_factor_keys = {
            str(item).strip()
            for item in (target_factor_keys or [])
            if str(item).strip()
        }
        compute_market_path, compute_aggregate_path = _momentum_compute_paths(
            requested_factor_keys
        )
        momentum_output = {
            "bundle_id": "momentum_common",
            "factor_dfs": {},
            "factor_name_map": {},
        }

        if compute_market_path:
            market_columns = C.columns
            if len(market_columns) > 0:
                market_valid_bar = valid_bar.reindex(index=C.index, columns=market_columns).fillna(False)
                _, market_outputs = compute_bundles_with_valid_bar(
                    lambda **kwargs: _compute_selected_bundles_raw(
                        **kwargs, target_factor_keys=target_factor_keys),
                    O=O.loc[:, market_columns],
                    H=H.loc[:, market_columns],
                    L=L.loc[:, market_columns],
                    C=C.loc[:, market_columns],
                    V=V.loc[:, market_columns],
                    selected_bundles=["momentum_common"],
                    T=None,
                    valid_bar=market_valid_bar,
                    enable_bottom_cache=False,
                    preserve_dates="momentum_common" in globals().get("_daily_checkpoint_caches",{}),
                )
                market_output = next(
                    (output for output in market_outputs if output.get("bundle_id") == "momentum_common"),
                    None,
                )
                if market_output is not None:
                    _merge_bundle_output(
                        market_output,
                        momentum_output["factor_dfs"],
                        momentum_output["factor_name_map"],
                    )

        if compute_aggregate_path:
            known_stock_codes = set(globals().get("_stock_source_code_set", set()))
            if not known_stock_codes:
                raise ValueError("板块聚合缺少真实股票代码集合，不能使用混合市场日期轴")
            aggregate_columns = C.columns[C.columns.isin(known_stock_codes)]
            stock_valid = valid_bar.reindex(index=C.index, columns=aggregate_columns).fillna(False)
            aggregate_dates = C.index[stock_valid.any(axis=1).to_numpy(dtype=bool)]
            if len(aggregate_dates) and len(aggregate_columns):
                aggregate_output = build_industry_factor_bundle(
                    dates=aggregate_dates,
                    stock_codes=aggregate_columns,
                    valid_bar=stock_valid.loc[aggregate_dates],
                    target_factor_keys=requested_factor_keys,
                )
                # 保留调用方日期结构，非股票交易日留缺失，不进入滚动窗口。
                aggregate_output["factor_dfs"] = {
                    key: frame.reindex(C.index)
                    for key, frame in aggregate_output.get("factor_dfs", {}).items()
                }
                _merge_bundle_output(
                    aggregate_output,
                    momentum_output["factor_dfs"],
                    momentum_output["factor_name_map"],
                )
        bundle_outputs.append(momentum_output)

    return selected_bundle_set, bundle_outputs

# %% cell 17
# bundle_outputs

# %% [markdown] cell 18
# # 得到因子

# %% cell 19
from factor_debug_log import factor_log
from time import perf_counter

bundle_factor_catalog = dict(globals().get("PREQUERY_BUNDLE_FACTOR_CATALOG", {}))
factor_plan_df = globals().get("PREQUERY_PLAN_DF", pd.DataFrame())
factor_plan_df = factor_plan_df.copy() if isinstance(factor_plan_df, pd.DataFrame) else pd.DataFrame()
auto_target_keys = {str(x).strip() for x in globals().get("PREQUERY_TARGET_FACTOR_KEYS", set()) if str(x).strip()}
selected_bundles_for_compute = [str(x).strip().lower() for x in globals().get("PREQUERY_SELECTED_BUNDLES", SELECTED_BUNDLES)]

PLANNED_FACTOR_TIME_RANGES: dict[str, tuple[pd.Timestamp, pd.Timestamp]] = {}
if not factor_plan_df.empty:
    need_compute_df = factor_plan_df[factor_plan_df["status"].isin(["missing", "stale"])].copy()
    if not need_compute_df.empty:
        PLANNED_FACTOR_TIME_RANGES = {
            str(row["factor_en"]): (
                pd.Timestamp(row.get("write_start", row["plan_start"])).floor("D"),
                pd.Timestamp(row["plan_end"]).floor("D"),
            )
            for _, row in need_compute_df.iterrows()
        }

_STREAMED_BUNDLE_KEYS = {
    "macd", "kdj", "bottom_fishing", "hong_bottom_fishing", "rsi", "obv",
    "donchian_lower", "dynamic_volatility_channel", "chip_structure",
    "new_hl_ratio", "boll_strategy", "total_buy_signal", "total_sell_signal",
    "macd_sell", "total_sell_pair_test", "sell_factor_volume", "moving_average",
    "volume_drop", "tdx_bottom_alert",
    "pure_technical",
}
_STREAMED_FACTOR_KEYS: set[str] = set()
_STREAM_OUTPUT_BASE_DIR = r"D:\database\signal_daily"


def _stream_write_factor_frame_parts(
    *,
    factor_key: str,
    factor_frame: pd.DataFrame,
    base_dir: str,
    start_dt: pd.Timestamp,
    end_dt: pd.Timestamp,
    observed_bar: pd.DataFrame | None = None,
) -> int:
    """将已裁剪的技术因子结果直接追加为正式 part 文件，避免进入全局 factor_dfs。"""
    if not isinstance(factor_frame, pd.DataFrame) or factor_frame.empty:
        return 0
    idx = pd.to_datetime(factor_frame.index, errors="coerce").floor("D")
    keep = idx.notna() & (idx >= pd.Timestamp(start_dt).floor("D")) & (idx <= pd.Timestamp(end_dt).floor("D"))
    if not bool(keep.any()):
        return 0
    sliced = factor_frame.loc[keep].copy()
    sliced.index = idx[keep]
    sliced.index.name = "time"
    long_df = (
        sliced.reset_index()
        .melt(id_vars="time", var_name="htsc_code", value_name="value")
        .drop_duplicates(subset=["time", "htsc_code"], keep="last")
    )
    if observed_bar is not None:
        # A missing market slot is not an observation; a real bar with a NULL
        # result remains a record so input/warmup problems can be located.
        observed = observed_bar.reindex(index=sliced.index, columns=sliced.columns).fillna(False).astype(bool)
        long_df = long_df.loc[observed.to_numpy().T.reshape(-1)].copy()
    if long_df.empty:
        return 0
    long_df["time"] = pd.to_datetime(long_df["time"], errors="coerce").dt.floor("D")
    long_df["htsc_code"] = long_df["htsc_code"].astype(str).str.strip()
    numeric_values = pd.to_numeric(long_df["value"], errors="coerce")
    infinite = np.isinf(numeric_values.to_numpy(dtype=np.float64))
    if infinite.any():
        samples = long_df.loc[infinite, ["time", "htsc_code", "value"]].head(5).to_dict("records")
        raise FloatingPointError(f"因子 {factor_key} 存在 inf，拒绝落盘，样例={samples}")
    with np.errstate(over="ignore", invalid="ignore"):
        float32_values = numeric_values.astype("float32")
    overflow = numeric_values.notna() & ~np.isfinite(float32_values.to_numpy(dtype=np.float32))
    if overflow.any():
        samples = long_df.loc[overflow, ["time", "htsc_code", "value"]].head(5).to_dict("records")
        raise FloatingPointError(f"因子 {factor_key} 转 float32 溢出，拒绝落盘，样例={samples}")
    long_df["value"] = float32_values
    long_df = long_df.dropna(subset=["time", "htsc_code"])
    if long_df.empty:
        return 0

    factor_dir = os.path.join(base_dir, f"factor={_sanitize_factor_dir_name(factor_key)}")
    written = 0
    for (year, month), month_df in long_df.groupby(
        [long_df["time"].dt.year, long_df["time"].dt.month], sort=True
    ):
        month_dir = os.path.join(factor_dir, f"year={int(year)}", f"month={int(month):02d}")
        os.makedirs(month_dir, exist_ok=True)
        part_path = os.path.join(
            month_dir,
            f"part_{int(time.time() * 1000)}_{os.getpid()}_{uuid.uuid4().hex}.parquet",
        )
        tmp_path = f"{part_path}.tmp"
        write_error: OSError | None = None
        for attempt in range(1, 61):
            try:
                pl.from_pandas(
                    month_df[["time", "htsc_code", "value"]], include_index=False
                ).write_parquet(tmp_path, compression="snappy")
                write_error = None
                break
            except OSError as exc:
                write_error = exc
                try:
                    if os.path.exists(tmp_path):
                        os.remove(tmp_path)
                except OSError:
                    pass
                if attempt == 1 or attempt % 5 == 0:
                    print(
                        f"流式因子临时 parquet 写入被占用，等待后重试: "
                        f"{tmp_path} ({attempt}/60)"
                    )
                time.sleep(1.0)
        if write_error is not None:
            raise OSError(f"流式因子临时 parquet 写入失败: {tmp_path}") from write_error
        # Windows 上杀毒软件、DuckDB 或索引器可能短暂持有新文件句柄；
        # 原子替换需要重试，否则单个批次会因 WinError 32 中断整个增量运行。
        replace_error: OSError | None = None
        for attempt in range(1, 61):
            try:
                os.replace(tmp_path, part_path)
                replace_error = None
                break
            except OSError as exc:
                replace_error = exc
                if attempt == 1 or attempt % 5 == 0:
                    print(
                        f"流式因子 part 替换被占用，等待后重试: "
                        f"{part_path} ({attempt}/60)"
                    )
                time.sleep(1.0)
        if replace_error is not None:
            try:
                if os.path.exists(tmp_path):
                    os.remove(tmp_path)
            except OSError:
                pass
            raise OSError(f"流式因子 part 写入失败，文件可能持续被占用: {part_path}") from replace_error
        written += len(month_df)
    return written

active_target_keys = set(auto_target_keys)
if not active_target_keys:
    manual_target_set = {str(x).strip() for x in (TARGET_FACTORS or []) if str(x).strip()}
    if manual_target_set:
        active_target_keys.update(manual_target_set)

selected_bundle_set = set(selected_bundles_for_compute)
factor_dfs = {}
factor_name_map = {}
_source_rows = int(len(EXECUTION_MARKET_LONG))
_source_code_level = EXECUTION_MARKET_LONG.index.levels[
    EXECUTION_MARKET_LONG.index.names.index("htsc_code")
]
_source_time_level = EXECUTION_MARKET_LONG.index.levels[
    EXECUTION_MARKET_LONG.index.names.index("time")
]
_source_cols = int(len(_source_code_level))

factor_log(
    "factor_cell.start",
    selected_bundles=selected_bundles_for_compute,
    active_targets=sorted(active_target_keys),
    planned_ranges=len(PLANNED_FACTOR_TIME_RANGES),
    rows=_source_rows,
    cols=_source_cols,
    start=str(pd.Timestamp(_source_time_level.min()).date()) if len(_source_time_level) else None,
    end=str(pd.Timestamp(_source_time_level.max()).date()) if len(_source_time_level) else None,
)


def _bundle_targets(bundle_key: str) -> set[str]:
    bundle_factor_map = bundle_factor_catalog.get(bundle_key, {})
    return {
        str(eng).strip()
        for _, eng in bundle_factor_map.items()
        if (not active_target_keys) or (str(eng).strip() in active_target_keys)
    }


compute_bundles = []
for _bundle in selected_bundles_for_compute:
    _bundle = str(_bundle).strip().lower()
    if _bundle in POST_WRITE_DERIVED_BUNDLES:
        factor_log("bundle.defer", bundle=_bundle, reason="post_write_derived", sec=0.0)
        continue
    _mapping = bundle_factor_catalog.get(_bundle, {})
    if active_target_keys and _mapping and not _bundle_targets(_bundle):
        factor_log("bundle.skip", bundle=_bundle, reason="no_target_intersection", sec=0.0)
        continue
    compute_bundles.append(_bundle)

if compute_bundles:
    execution_plans = [
        plan
        for plan in globals().get("PREQUERY_EXECUTION_PLANS", [])
        if str(plan.get("bundle", "")).strip().lower() in compute_bundles
    ]
    if not execution_plans:
        _fallback_codes = sorted(str(code) for code in _source_code_level)
        _fallback_bundle_windows, _ = _load_lookback_registry(compute_bundles)
        execution_plans = [
            {
                "bundle": bundle,
                "scope": "legacy_market",
                "target_keys": sorted(_bundle_targets(bundle)),
                "codes": _fallback_codes,
                "query_start": pd.Timestamp(QUERY_START_DATE).floor("D"),
                "plan_start": pd.Timestamp(globals().get("EFFECTIVE_START_DATE", START_DATE)).floor("D"),
                "plan_end": pd.Timestamp(END_DATE).floor("D"),
                "lookback_days": int(_fallback_bundle_windows.get(bundle, 0) or 0),
                "requires_full_history": int(_fallback_bundle_windows.get(bundle, 0) or 0) >= 10000,
            }
            for bundle in compute_bundles
        ]

    execution_batches = _split_execution_batches_by_codes(
        _split_execution_batches_by_window(
            _group_execution_plans_for_compute(execution_plans),
            max_years=MAX_COMPUTE_WINDOW_YEARS,
        ),
        batch_size=CHIP_CODE_BATCH_SIZE,
    )
    execution_batches = _extend_execution_plans_for_real_bars(
        execution_batches, connection=con, market_view=VIEW_NAME,
        stock_codes=_stock_source_code_set, lookback_loaders=BUNDLE_LOOKBACK_LOADERS,
    )
    # 组合信号依赖一组基础因子。分两组计算可让基础因子结果在处理后及时释放，
    # 同时保留依赖关系和横截面/行业因子的整市场计算语义。
    _dependent_bundle_keys = {
        "total_buy_signal",
        "total_sell_pair_test",
        "sell_factor_volume",
        "tdx_bottom_alert",
    }
    if globals().get("_daily_checkpoint_caches"):
        # 新增日期先产出基础因子，再复用其全精度值计算组合。
        execution_batches.sort(key=lambda plan:max((2 if b in _dependent_bundle_keys else
            1 if b=="total_sell_signal" else 0 for b in plan.get("bundles",[])),default=0))
    _all_start = perf_counter()
    for _plan_idx, _execution_plan in enumerate(execution_batches, start=1):
        _bundles = [
            str(bundle).strip().lower()
            for bundle in _execution_plan.get("bundles", [])
            if str(bundle).strip().lower() in compute_bundles
        ]
        _bundle_label = "+".join(_bundles)
        _scope = str(_execution_plan.get("scope", "market")).strip()
        _targets = {
            str(key).strip()
            for key in _execution_plan.get("target_keys", [])
            if str(key).strip()
        }
        if active_target_keys:
            _targets &= active_target_keys
        if not _bundles or not _targets:
            factor_log("bundle.skip", bundle=_bundle_label, scope=_scope, reason="no_target_intersection", sec=0.0)
            continue

        _compute_start = pd.Timestamp(_execution_plan["query_start"]).floor("D")
        _compute_end = pd.Timestamp(_execution_plan["plan_end"]).floor("D")
        _target_display_by_key: dict[str, str] = {}
        for _bundle in _bundles:
            for _ch_name, _eng_name in bundle_factor_catalog.get(_bundle, {}).items():
                _eng_key = str(_eng_name).strip()
                if _eng_key in _targets and _eng_key not in _target_display_by_key:
                    _target_display_by_key[_eng_key] = str(_ch_name).strip() or _eng_key
        _target_display_names = [
            _target_display_by_key.get(_target_key, _target_key)
            for _target_key in sorted(_targets)
        ]
        for _progress_line in _format_execution_plan_lines(
            plan_idx=_plan_idx,
            plan_total=len(execution_batches),
            bundle_label=_bundle_label,
            scope=_scope,
            target_keys=_target_display_names,
            code_count=len(_execution_plan.get("codes", [])),
            query_start=_compute_start,
            plan_start=pd.Timestamp(_execution_plan.get("write_start", _execution_plan["plan_start"])).floor("D"),
            plan_end=_compute_end,
        ):
            print(_progress_line)
        if _scope.lower() == "ths_aggregate":
            # 行业 PB/利润聚合直接读取估值源；这里只提供完整日期轴和
            # 成分股代码，避免为聚合计算构造多年 OHLC 宽矩阵。
            _aggregate_dates = EXECUTION_AGGREGATE_DATE_INDEX[
                (EXECUTION_AGGREGATE_DATE_INDEX >= _compute_start)
                & (EXECUTION_AGGREGATE_DATE_INDEX <= _compute_end)
            ]
            _aggregate_codes = sorted({
                str(code).strip().upper()
                for code in _execution_plan.get("codes", [])
                if str(code).strip()
            })
            if len(_aggregate_dates) == 0 or not _aggregate_codes:
                _market_frames = None
            else:
                _empty = pd.DataFrame(
                    np.nan,
                    index=_aggregate_dates,
                    columns=_aggregate_codes,
                    dtype=float,
                )
                _market_frames = {
                    "O": _empty,
                    "H": _empty,
                    "L": _empty,
                    "C": _empty,
                    "C_UNADJUSTED": _empty,
                    "V": _empty,
                    "valid_bar": _empty.astype(bool),
                }
        else:
            _market_frames = _build_execution_plan_market_frames(
                EXECUTION_MARKET_LONG,
                codes=_execution_plan.get("codes", []),
                query_start=_compute_start,
                plan_end=_compute_end,
                trading_dates=EXECUTION_TECHNICAL_DATE_INDEX,
            )
        if _market_frames is None:
            factor_log("bundle.skip", bundle=_bundle_label, scope=_scope, reason="no_input_data", sec=0.0)
            continue

        _local_O = _market_frames["O"]
        _local_H = _market_frames["H"]
        _local_L = _market_frames["L"]
        _local_C = _market_frames["C"]
        _local_C_unadjusted = _market_frames["C_UNADJUSTED"]
        _local_V = _market_frames["V"]
        _local_valid_bar = _market_frames["valid_bar"]
        _write_begin = pd.Timestamp(_execution_plan.get("write_start", _execution_plan["plan_start"]))
        if not _execution_needs_observed_bars(
                _bundles, _scope, _local_valid_bar, _write_begin, _compute_end):
            # 历史上下文存在不代表本次有新K线；不重放已停止交易证券的旧种子。
            factor_log("bundle.skip", bundle=_bundle_label, scope=_scope,
                       reason="no_observed_bars_in_write_range", sec=0.0)
            continue
        _turnover_bundles = {"chip_structure", "total_buy_signal", "tdx_bottom_alert"}
        _local_T = (
            load_turnover_wide(_local_C.index, _local_C.columns, base_dir=TURNOVER_BASE_PATH)
            if bool(set(_bundles) & _turnover_bundles) and _scope != "stock_canonical_close"
            else None
        )

        factor_log(
            "bundle.window",
            bundle=_bundle_label,
            scope=_scope,
            start=str(_compute_start.date()),
            write_start=str(pd.Timestamp(_execution_plan.get("write_start", _execution_plan["plan_start"])).date()),
            end=str(_compute_end.date()),
            rows=int(len(_local_C.index)),
            cols=int(len(_local_C.columns)),
            targets=sorted(_targets),
        )
        _batch_generated_keys: set[str] = set()
        _task_start = perf_counter()
        _bundle_groups = []
        _base_bundles = [b for b in _bundles if b not in _dependent_bundle_keys]
        if _base_bundles:
            _bundle_groups.append(_base_bundles)
        _dependent_bundles = [b for b in _bundles if b in _dependent_bundle_keys]
        if _dependent_bundles:
            _bundle_groups.append(_dependent_bundles)

        for _bundle_group in _bundle_groups:
            _group_targets = {
                key for key in _targets
                if any(
                    key in {
                        str(eng).strip()
                        for eng in bundle_factor_catalog.get(bundle, {}).values()
                    }
                    for bundle in _bundle_group
                )
            }
            if not _group_targets:
                continue
            _group_label = "+".join(_bundle_group)
            factor_log("bundle.start", bundle=_group_label, scope=_scope, selected_bundles=_bundle_group)
            if _scope == "stock_canonical_close":
                _direct_dfs = _canonical_target_frames(_group_targets, _local_C.index, _local_C.columns)
                _outputs = [{"factor_dfs": _direct_dfs,
                    "factor_name_map": {name: key for bundle in _bundle_group
                        for name, key in bundle_factor_catalog[bundle].items() if key in _group_targets}}]
            else:
                _, _outputs = compute_selected_bundles(
                    O=_local_O,
                    H=_local_H,
                    L=_local_L,
                    C=_local_C,
                    V=_local_V,
                    T=_local_T,
                    selected_bundles=_bundle_group,
                    enable_bottom_cache=False,
                    valid_bar=_local_valid_bar,
                    target_factor_keys=_group_targets,
                    unadjusted_close=_local_C_unadjusted,
                )

            for output in _outputs:
                _dfs = output.get("factor_dfs", {})
                _map = output.get("factor_name_map", {})
                _output_bundle = str(output.get("bundle_id", "")).strip().lower()
                for _ch, _eng in _map.items():
                    _eng_key = str(_eng).strip()
                    if _eng_key not in _group_targets or _eng_key not in _dfs:
                        continue
                    _batch_generated_keys.add(_eng_key)
                    _new_frame = _dfs[_eng_key]
                    # 计算可能需要很长历史，但增量运行通常只需写入尾部日期。
                    # 在合并到总结果前裁剪，避免把整段历史长期保留在 factor_dfs。
                    _global_write_range = PLANNED_FACTOR_TIME_RANGES.get(_eng_key)
                    _write_range = (
                        pd.Timestamp(_execution_plan.get("write_start", _execution_plan["plan_start"])).floor("D"),
                        pd.Timestamp(_execution_plan["plan_end"]).floor("D"),
                    )
                    if _global_write_range is not None:
                        _write_range = (max(_write_range[0], _global_write_range[0]),
                                        min(_write_range[1], _global_write_range[1]))
                    if isinstance(_new_frame, pd.DataFrame):
                        _write_start, _write_end = _write_range
                        _frame_index = pd.DatetimeIndex(pd.to_datetime(_new_frame.index, errors="coerce")).floor("D")
                        _keep = (_frame_index >= _write_start) & (_frame_index <= _write_end)
                        _new_frame = _new_frame.loc[_keep].copy()
                    if _new_frame.empty:
                        continue
                    _owners = [bundle for bundle in _bundle_group
                               if _eng_key in set(bundle_factor_catalog.get(bundle, {}).values())]
                    _new_frame = _mask_technical_input_errors(_eng_key, _new_frame,
                        C=_local_C, H=_local_H, L=_local_L, V=_local_V, O=_local_O,
                        valid_bar=_local_valid_bar, owners=_owners)
                    _new_frame = _align_stock_close_factor(_eng_key, _new_frame)
                    if globals().get("_daily_checkpoint_caches") and _eng_key in {
                        "mac_total","r_condition","bottom_fishing_score","kline_bottom","ma_class_zxw",
                        "concentration_total_score","chip_peak_score","single_peak_best","top_escape_score",
                        "j_overbought_factor","rsi_6_cross_down_rsi_12","rsi_6_overbought","ma_30","ma_60",
                        "total_sell_signal"}:
                        _current=globals().setdefault("_current_dependency_frames",{})
                        if _eng_key not in _current:_current[_eng_key]=_new_frame.copy()
                        else:
                            _old=_current[_eng_key]
                            _old=_old.reindex(index=_old.index.union(_new_frame.index),columns=_old.columns.union(_new_frame.columns))
                            _old.loc[_new_frame.index,_new_frame.columns]=_new_frame
                            _current[_eng_key]=_old
                    should_stream_output = (
                        _output_bundle in _STREAMED_BUNDLE_KEYS
                        or any(bundle in _STREAMED_BUNDLE_KEYS for bundle in _bundle_group)
                    )
                    if should_stream_output:
                        _written_rows = _stream_write_factor_frame_parts(
                            factor_key=_eng_key,
                            factor_frame=_new_frame,
                            base_dir=_STREAM_OUTPUT_BASE_DIR,
                            start_dt=_write_range[0] if _write_range is not None else _compute_start,
                            end_dt=_write_range[1] if _write_range is not None else _compute_end,
                            observed_bar=_local_valid_bar,
                        )
                        if _written_rows > 0:
                            _STREAMED_FACTOR_KEYS.add(_eng_key)
                            factor_name_map[_ch] = _eng_key
                            continue
                    if _eng_key in factor_dfs:
                        factor_dfs[_eng_key] = _merge_incremental_factor_frame(factor_dfs[_eng_key], _new_frame)
                    else:
                        factor_dfs[_eng_key] = _new_frame
                    factor_name_map[_ch] = _eng_key
            del _outputs
            if bool(set(_bundle_group) & {"chip_structure", "total_buy_signal", "tdx_bottom_alert"}):
                clear_chip_structure_bundle_cache()

        _task_sec = perf_counter() - _task_start
        factor_log(
            "bundle.finish",
            bundle=_bundle_label,
            scope=_scope,
            sec=round(float(_task_sec), 3),
            factors=len(factor_dfs),
            mapped_names=len(factor_name_map),
        )
        print(
            _format_batch_finish_line(
                plan_idx=_plan_idx,
                plan_total=len(execution_batches),
                bundle_label=_bundle_label,
                scope=_scope,
                factor_count=len(_batch_generated_keys),
                elapsed_seconds=_task_sec,
            )
        )
        del _market_frames, _local_O, _local_H, _local_L, _local_C, _local_C_unadjusted, _local_V, _local_valid_bar, _local_T
        # 引用计数正常释放批次矩阵；避免每个小组两次遍历全部存活状态。
        # 自动GC仍启用，周期性完整回收及末批回收处理循环引用。
        if _plan_idx % 64 == 0 or _plan_idx == len(execution_batches):
            gc.collect()

    _sec = perf_counter() - _all_start
    print(
        f"[计算汇总] 批次={len(execution_batches)}，生成因子={len(factor_dfs)}，"
        f"耗时={_sec:.2f}秒"
    )
else:
    factor_log("factor_cell.noop", reason="no_bundle_needs_compute")

peak_valley_v2_label_factor_dfs: dict[str, pd.DataFrame] = {}
peak_valley_v2_label_name_map: dict[str, str] = dict(V2_FACTOR_NAME_MAP)
peak_valley_v2_label_write_start = _PEAK_VALLEY_V2_WRITE_START
if (
    _PEAK_VALLEY_V2_NEEDS_REFRESH
    and _PEAK_VALLEY_V2_TARGET_CODES
    and len(_source_time_level) > 0
):
    _label_frames = _build_execution_plan_market_frames(
        EXECUTION_MARKET_LONG,
        codes=_PEAK_VALLEY_V2_TARGET_CODES,
        query_start=pd.Timestamp(_PEAK_VALLEY_V2_QUERY_START).floor("D"),
        plan_end=pd.Timestamp(_source_time_level.max()).floor("D"),
        trading_dates=EXECUTION_TECHNICAL_DATE_INDEX,
    )
    if _label_frames is not None:
        _label_valid_bar = _label_frames["valid_bar"]
        _label_output = build_peak_valley_expost_v2_label_bundle(
            H=_label_frames["H"].where(_label_valid_bar),
            L=_label_frames["L"].where(_label_valid_bar),
            C=_label_frames["C"].where(_label_valid_bar),
        )
        peak_valley_v2_label_factor_dfs = _label_output["factor_dfs"]
        if _label_output.get("missing_input_codes"):
            print("[波峰波谷 V2 label] 当前回看区间无有效行情，标签保持缺失: "
                  + ",".join(_label_output["missing_input_codes"]), flush=True)
        print(
            f"[波峰波谷 V2 label] 生成因子={len(peak_valley_v2_label_factor_dfs)}，"
            f"股票数={len(_label_frames['C'].columns)}，"
            f"区间={_label_frames['C'].index.min().date()} ~ {_label_frames['C'].index.max().date()}"
        )
        del _label_output, _label_frames, _label_valid_bar

def _attach_observed_factor_keys(frames, observed_index):
    """保存真实观测的未知值；相同矩阵范围共用只读主键索引。"""
    observed_dates = pd.DatetimeIndex(observed_index.get_level_values("time"))
    selected = {}
    for frame in frames:
        if not isinstance(frame, pd.DataFrame):
            continue
        key = (frame.index.min(), frame.index.max(), tuple(frame.columns))
        if key not in selected:
            relevant = ((observed_dates >= frame.index.min())
                        & (observed_dates <= frame.index.max())
                        & observed_index.get_level_values("htsc_code").isin(frame.columns))
            selected[key] = observed_index[relevant]
        frame.attrs["observed_keys"] = selected[key]
        frame.attrs["observed_key_names"] = list(observed_index.names)


_attach_observed_factor_keys(
    [factor_dfs.get(V2_PEAK_VALLEY_SIGNAL_FACTOR_ID), *peak_valley_v2_label_factor_dfs.values()],
    EXECUTION_MARKET_LONG.index,
)
del EXECUTION_MARKET_LONG
gc.collect()

# 过滤到真正需要的因子（自动计划优先；否则使用手动 TARGET_FACTORS）。
active_target_keys = set(auto_target_keys)
if not active_target_keys:
    manual_target_set = {str(x).strip() for x in (TARGET_FACTORS or []) if str(x).strip()}
    if manual_target_set:
        active_target_keys.update(manual_target_set)
        for ch_name, eng_name in factor_name_map.items():
            if str(ch_name).strip() in manual_target_set:
                active_target_keys.add(str(eng_name).strip())

if active_target_keys:
    factor_dfs = {k: v for k, v in factor_dfs.items() if str(k).strip() in active_target_keys}
    factor_name_map = {
        ch_name: eng_name
        for ch_name, eng_name in factor_name_map.items()
        if str(eng_name).strip() in active_target_keys or str(ch_name).strip() in active_target_keys
    }

EFFECTIVE_START_DATE = START_DATE
if PLANNED_FACTOR_TIME_RANGES:
    EFFECTIVE_START_DATE = min(x[0] for x in PLANNED_FACTOR_TIME_RANGES.values()).strftime("%Y-%m-%d")

if "mac_total" in factor_dfs:
    mac_total = factor_dfs["mac_total"]
if "r_condition" in factor_dfs:
    kdj_signal = factor_dfs["r_condition"]
if "bottom_fishing_score" in factor_dfs:
    bottom_fishing_score = factor_dfs["bottom_fishing_score"]
if "rsi_total_score" in factor_dfs:
    rsi_total_score = factor_dfs["rsi_total_score"]

print(f"本次实际执行 bundle: {sorted(selected_bundle_set)}")
print(f"计划后因子数量: {len(factor_dfs)}")
print(f"计划写入起点: {EFFECTIVE_START_DATE}")
if not factor_plan_df.empty:
    print("因子库体检概览:")
    display(factor_plan_df[["factor_cn", "factor_en", "status", "last_dt", "plan_start", "plan_end", "reason"]].head(30))

factor_dfs

# %% [markdown] cell 20
# # 生成因子矩阵

# %% cell 21
# ==========================================
# 将因子矩阵按股票合并成宽表（仅保留目标写入区间）
# 自动模式：仅保留“目标区间里缺失信号”的行（按缺失检测补写）
# 宽表结构：index=time, columns=中文因子名, values=因子值
# ==========================================
import os
from typing import Optional 

import duckdb
import numpy as np
import pandas as pd

OUTPUT_BASE_DIR = r"D:\database\signal_daily"

write_start_ts = pd.Timestamp(globals().get("EFFECTIVE_START_DATE", START_DATE))
write_end_ts = pd.Timestamp(END_DATE)

# 新存储方式直接从 factor_dfs 写入 factor=英文稳定ID/year/month 长表，
# 这里保留 stock_factor_tables 变量兼容后续临时查看，但跳过旧的逐股票宽表组装。
all_stocks = []
stock_factor_tables = {}
print("新存储方式已启用：跳过旧的按股票宽表组装，保存阶段将直接从 factor_dfs 写入。")

# 预先裁剪有效因子映射，减少逐股票重复查表开销。
usable_factor_items = [
    (ch_name, factor_dfs[eng_name])
    for ch_name, eng_name in factor_name_map.items()
    if eng_name in factor_dfs
]

for stock in all_stocks:
    stock_data = {}
    for ch_name, factor_df in usable_factor_items:
        if stock in factor_df.columns:
            stock_data[ch_name] = factor_df[stock]
    if not stock_data:
        continue

    stock_df = pd.DataFrame(stock_data)
    stock_df.index = pd.to_datetime(stock_df.index).floor("D")
    stock_df = stock_df.loc[(stock_df.index >= write_start_ts) & (stock_df.index <= write_end_ts)]
    if stock_df.empty:
        continue
    stock_factor_tables[stock] = stock_df


def _iter_year_month(start_dt: pd.Timestamp, end_dt: pd.Timestamp) -> list[tuple[int, int]]:
    cursor = pd.Timestamp(year=start_dt.year, month=start_dt.month, day=1)
    end_cursor = pd.Timestamp(year=end_dt.year, month=end_dt.month, day=1)
    result: list[tuple[int, int]] = []
    while cursor <= end_cursor:
        result.append((int(cursor.year), int(cursor.month)))
        cursor = cursor + pd.offsets.MonthBegin(1)
    return result


def _collect_existing_partition_paths(base_dir: str, start_dt: pd.Timestamp, end_dt: pd.Timestamp) -> list[str]:
    paths: list[str] = []
    for year, month in _iter_year_month(start_dt, end_dt):
        p = os.path.join(base_dir, f"year={year}", f"month={month:02d}", "merged.parquet")
        if os.path.exists(p):
            paths.append(p.replace("\\", "/"))
    return paths


def _build_target_pairs(factor_tables_dict: dict[str, pd.DataFrame]) -> pd.DataFrame:
    pair_frames: list[pd.DataFrame] = []
    for code, df in factor_tables_dict.items():
        idx = pd.to_datetime(df.index).floor("D")
        if len(idx) == 0:
            continue
        pair_frames.append(pd.DataFrame({"htsc_code": str(code), "time": idx}))

    if not pair_frames:
        return pd.DataFrame(columns=["htsc_code", "time"])

    out = pd.concat(pair_frames, ignore_index=True)
    out = out.drop_duplicates(subset=["htsc_code", "time"], keep="last")
    return out


def _load_existing_complete_pairs(
    base_dir: str,
    start_dt: pd.Timestamp,
    end_dt: pd.Timestamp,
    required_cols: list[str],
    target_codes: Optional[list[str]] = None,
) -> pd.DataFrame:
    paths = _collect_existing_partition_paths(base_dir, start_dt, end_dt)
    if not paths:
        return pd.DataFrame(columns=["time", "htsc_code"])

    placeholders = ", ".join(["?"] * len(paths))

    def _quote_ident(col: str) -> str:
        return '"' + str(col).replace('"', '""') + '"'

    conn = duckdb.connect(database=":memory:")
    try:
        schema_sql = f"DESCRIBE SELECT * FROM read_parquet([{placeholders}], union_by_name = true)"
        schema_df = conn.execute(schema_sql, paths).df()
        available_cols = set(schema_df["column_name"].astype(str)) if not schema_df.empty else set()

        if not {"time", "htsc_code"}.issubset(available_cols):
            return pd.DataFrame(columns=["time", "htsc_code"])

        selected_required_cols = [col for col in required_cols if col in available_cols]
        if len(selected_required_cols) < len(required_cols):
            return pd.DataFrame(columns=["time", "htsc_code"])

        nn_expr = " + ".join(
            [f"CASE WHEN {_quote_ident(col)} IS NOT NULL THEN 1 ELSE 0 END" for col in selected_required_cols]
        )
        sql = (
            f"SELECT {_quote_ident('time')} AS time, {_quote_ident('htsc_code')} AS htsc_code, "
            f"({nn_expr}) AS nn_cnt "
            f"FROM read_parquet([{placeholders}], union_by_name = true)"
        )
        old_df = conn.execute(sql, paths).df()
    finally:
        conn.close()

    if old_df.empty:
        return pd.DataFrame(columns=["time", "htsc_code"])

    old_df["time"] = pd.to_datetime(old_df["time"]).dt.floor("D")
    old_df["htsc_code"] = old_df["htsc_code"].astype(str).str.strip()
    old_df = old_df[(old_df["time"] >= start_dt) & (old_df["time"] <= end_dt)]

    if target_codes:
        code_set = {str(code).strip().upper() for code in target_codes if str(code).strip()}
        old_df = old_df[old_df["htsc_code"].str.upper().isin(code_set)]

    old_df = old_df[old_df["nn_cnt"] >= len(required_cols)]
    if old_df.empty:
        return pd.DataFrame(columns=["time", "htsc_code"])

    out = old_df[["time", "htsc_code"]].sort_values(["time", "htsc_code"])
    out = out.drop_duplicates(subset=["time", "htsc_code"], keep="last")
    return out


def _filter_factor_tables_by_pairs(
    factor_tables_dict: dict[str, pd.DataFrame],
    allowed_pairs: set[tuple[str, pd.Timestamp]],
) -> dict[str, pd.DataFrame]:
    allowed_by_code: dict[str, set[pd.Timestamp]] = {}
    for code, ts in allowed_pairs:
        allowed_by_code.setdefault(str(code), set()).add(pd.Timestamp(ts))

    filtered: dict[str, pd.DataFrame] = {}
    for code, df in factor_tables_dict.items():
        code_key = str(code)
        allowed_times = allowed_by_code.get(code_key)
        if not allowed_times:
            continue
        idx = pd.to_datetime(df.index).floor("D")
        keep_mask = idx.isin(allowed_times)
        sliced = df.loc[keep_mask]
        if not sliced.empty:
            filtered[code] = sliced
    return filtered


required_factor_columns = sorted({col for df in stock_factor_tables.values() for col in df.columns})

# auto / incremental 下不再做全历史 pair 扫描：
# 保存阶段会按因子 last_dt + 1 只补尾部；若因子库没有历史，则视为整段缺失。
if RUN_MODE.lower() in {"auto", "incremental"} and stock_factor_tables and required_factor_columns:
    print("自动模式启用：跳过全历史 pair 缺失扫描，保存阶段将按因子 last_dt 只补尾部。")

print(f"目标写入区间: {START_DATE} ~ {END_DATE}")
print(f"可写入股票数量: {len(stock_factor_tables)}")

if stock_factor_tables:
    example_stock = next(iter(stock_factor_tables.keys()))
    print(f"股票 {example_stock} 的因子宽表预览：")
    display(stock_factor_tables[example_stock].head())
else:
    print("当前批次没有需要补写的缺失因子。")

# %% cell 22
stock_factor_tables

# dtype 统一转换下沉至写盘（Polars）阶段执行，避免在这里逐股票逐列重复转换。

# %% cell 23


# stock_factor_tables['000001.SZ']['抄底总分']

# %% [markdown] cell 24
# # 本地历史信号保存

# %% cell 25
import time
import re
from concurrent.futures import ThreadPoolExecutor, as_completed

# ==========================================
# 将所有股票的因子宽表合并，并按 year/month 分区保存为 Parquet
# 增量模式下：旧值优先，仅在旧值为空时用新值补齐
# ==========================================
import os
import shutil
import uuid
from typing import Any
import polars as pl
from pathlib import Path

OUTPUT_BASE_DIR = r"D:\database\signal_daily"


def _align_polars_schema(df: pl.DataFrame, columns_order: list[str]) -> pl.DataFrame:
    aligned = df
    for col in columns_order:
        if col not in aligned.columns:
            aligned = aligned.with_columns(pl.lit(None).alias(col))
    return aligned.select(columns_order)


def _merge_preserve_old_values(old_df: pl.DataFrame, new_df: pl.DataFrame) -> pl.DataFrame:
    key_cols = ["time", "htsc_code"]
    all_cols = list(dict.fromkeys([*old_df.columns, *new_df.columns]))
    value_cols = [c for c in all_cols if c not in key_cols]

    old_aligned = (
        _align_polars_schema(old_df, all_cols)
        .sort(key_cols)
        .unique(subset=key_cols, keep="last")
        .with_columns(pl.lit(0).alias("__prio"))
    )
    new_aligned = (
        _align_polars_schema(new_df, all_cols)
        .sort(key_cols)
        .unique(subset=key_cols, keep="last")
        .with_columns(pl.lit(1).alias("__prio"))
    )

    # 普通日更保留整个已存主键的旧值，包括NULL；只补入尚未保存的新键。
    # 显式修复与V2事后确认走调用方独立的overwrite分支，不在这里补历史空值。
    combined = pl.concat([old_aligned, new_aligned], how="vertical_relaxed")
    agg_exprs = [pl.col(c).first().alias(c) for c in value_cols]

    merged = (
        combined
        .sort([*key_cols, "__prio"])
        .group_by(key_cols, maintain_order=True)
        .agg(agg_exprs)
        .select(all_cols)
        .sort(key_cols)
    )
    return merged


def _cast_value_columns_to_float32(df: pl.DataFrame) -> pl.DataFrame:
    key_cols = {"time", "htsc_code", "year", "month"}
    cast_exprs: list[pl.Expr] = []
    for col_name, col_dtype in df.schema.items():
        if col_name in key_cols:
            continue
        if col_dtype in (
            pl.Float32,
            pl.Float64,
            pl.Int8,
            pl.Int16,
            pl.Int32,
            pl.Int64,
            pl.UInt8,
            pl.UInt16,
            pl.UInt32,
            pl.UInt64,
            pl.Boolean,
        ) and col_dtype != pl.Float32:
            cast_exprs.append(pl.col(col_name).cast(pl.Float32).alias(col_name))
    return df.with_columns(cast_exprs) if cast_exprs else df


def _cleanup_tmp_file(tmp_path: str) -> None:
    if os.path.exists(tmp_path):
        try:
            os.remove(tmp_path)
        except OSError:
            pass


def _write_parquet_atomic_with_retry(
    df: pl.DataFrame,
    file_path: str,
    *,
    compression: str = "snappy",
    max_retries: int = 60,
    sleep_seconds: float = 1.0,
) -> None:
    """先写临时文件，再重试替换正式文件，降低 Windows 文件锁影响。"""
    dir_path = os.path.dirname(file_path)
    os.makedirs(dir_path, exist_ok=True)
    tmp_dir = os.path.join(dir_path, ".__tmp_writes__")
    os.makedirs(tmp_dir, exist_ok=True)

    last_error: Exception | None = None
    for attempt in range(1, max_retries + 1):
        tmp_path = os.path.join(
            tmp_dir,
            f"tmp_{os.getpid()}_{int(time.time() * 1000)}_{uuid.uuid4().hex}.bin",
        )
        try:
            df.write_parquet(tmp_path, compression=compression)
            os.replace(tmp_path, file_path)
            return
        except OSError as exc:
            last_error = exc
            _cleanup_tmp_file(tmp_path)
            if attempt == 1 or attempt % 5 == 0:
                print(f"临时写入或替换被占用，等待后重试: {file_path} ({attempt}/{max_retries})")
            time.sleep(sleep_seconds)

    raise OSError(f"写入 parquet 失败，文件可能被系统/杀软/其他程序持续占用: {file_path}") from last_error


def _move_corrupt_parquet(file_path: str, reason: str) -> None:
    corrupt_path = f"{file_path}.corrupt.{int(time.time())}"
    print(f"[WARN] 分区文件不可读，跳过旧文件并备份: {file_path} -> {corrupt_path}，原因: {reason}")
    try:
        os.replace(file_path, corrupt_path)
    except OSError as exc:
        print(f"[WARN] 备份损坏文件失败，可能仍被占用: {exc}")


def _read_existing_partition(file_path: str) -> pl.DataFrame | None:
    if not os.path.exists(file_path):
        return None

    try:
        if os.path.getsize(file_path) < 12:
            _move_corrupt_parquet(file_path, "文件小于 12 字节")
            return None
        return pl.read_parquet(file_path).with_columns([
            pl.col("time").cast(pl.Datetime),
            pl.col("htsc_code").cast(pl.Utf8),
        ])
    except Exception as exc:
        _move_corrupt_parquet(file_path, repr(exc))
        return None


def _write_staging_partition(
    staging_dir: str,
    year: int,
    month: int,
    buffered_frames: list[pl.DataFrame],
    part_no: int,
) -> int:
    if not buffered_frames:
        return 0

    part_dir = os.path.join(staging_dir, f"year={int(year)}", f"month={int(month):02d}")
    os.makedirs(part_dir, exist_ok=True)
    part_path = os.path.join(part_dir, f"part_{part_no:05d}_{uuid.uuid4().hex}.parquet")

    new_df = (
        pl.concat(buffered_frames, how="vertical_relaxed", rechunk=True)
        .sort(["time", "htsc_code"])
        .unique(subset=["time", "htsc_code"], keep="last")
        .sort(["time", "htsc_code"])
    )
    _write_parquet_atomic_with_retry(new_df, part_path, compression="snappy")
    return len(new_df)


def _compact_month_partition(
    base_dir: str,
    staging_dir: str,
    year: int,
    month: int,
) -> None:
    final_dir = os.path.join(base_dir, f"year={int(year)}", f"month={int(month):02d}")
    final_path = os.path.join(final_dir, "merged.parquet")
    staging_month_dir = os.path.join(staging_dir, f"year={int(year)}", f"month={int(month):02d}")

    part_paths = sorted(Path(staging_month_dir).glob("part_*.parquet"))
    if not part_paths:
        return

    new_frames = [pl.read_parquet(str(path)) for path in part_paths if path.stat().st_size >= 12]
    if not new_frames:
        print(f"[WARN] {year}-{month:02d} 没有可合并的 staging 文件，跳过")
        return

    new_df = (
        pl.concat(new_frames, how="vertical_relaxed", rechunk=True)
        .sort(["time", "htsc_code"])
        .unique(subset=["time", "htsc_code"], keep="last")
        .sort(["time", "htsc_code"])
    )

    old_df = _read_existing_partition(final_path)
    if old_df is None:
        save_df = new_df
        print(f"✓ 月度合并新建: {year}-{month:02d} -> {final_path} (新 {len(new_df)})")
    else:
        save_df = _merge_preserve_old_values(old_df, new_df)
        print(
            f"↻ 月度合并写入: {year}-{month:02d} -> {final_path} "
            f"(旧 {len(old_df)} + 新 {len(new_df)} => {len(save_df)})"
        )

    _write_parquet_atomic_with_retry(save_df, final_path, compression="snappy")


def save_factors_to_partitioned_parquet(factor_tables_dict: dict, base_dir: str):
    if not factor_tables_dict:
        print("没有可保存的因子数据。")
        return

    flush_every_codes = 200
    run_id = f"run_{os.getpid()}_{int(time.time() * 1000)}_{uuid.uuid4().hex[:8]}"
    staging_dir = os.path.join(base_dir, "_staging", run_id)
    print(f"开始按股票流式写入 staging，目标路径: {base_dir}")
    print(f"staging 临时目录: {staging_dir}")
    total_codes = len(factor_tables_dict)

    partition_buffers: dict[tuple[int, int], list[pl.DataFrame]] = {}
    touched_partitions: set[tuple[int, int]] = set()
    part_counters: dict[tuple[int, int], int] = {}

    def flush_all_buffers() -> None:
        if not partition_buffers:
            return
        keys = list(partition_buffers.keys())
        for year, month in keys:
            key = (int(year), int(month))
            frames = partition_buffers.pop(key, [])
            part_counters[key] = part_counters.get(key, 0) + 1
            rows = _write_staging_partition(staging_dir, key[0], key[1], frames, part_counters[key])
            if rows:
                touched_partitions.add(key)

    for i, (code, df) in enumerate(factor_tables_dict.items(), start=1):
        temp_df = df.reset_index()
        temp_df["time"] = pd.to_datetime(temp_df["time"]).dt.floor("D")
        temp_df = temp_df.drop_duplicates(subset=["time"], keep="last")
        temp_df.insert(1, "htsc_code", code)

        stock_df = (
            pl.from_pandas(temp_df, include_index=False)
            .with_columns([
                pl.col("time").cast(pl.Datetime).alias("time"),
                pl.col("htsc_code").cast(pl.Utf8).alias("htsc_code"),
            ])
            .pipe(_cast_value_columns_to_float32)
            .with_columns([
                pl.col("time").dt.year().alias("year"),
                pl.col("time").dt.month().alias("month"),
            ])
        )

        partition_map = stock_df.partition_by(["year", "month"], as_dict=True, maintain_order=True)
        for (year, month), partition_df in partition_map.items():
            key = (int(year), int(month))
            new_df = partition_df.drop(["year", "month"]).sort(["time", "htsc_code"])
            partition_buffers.setdefault(key, []).append(new_df)

        if i == 1 or i % 200 == 0 or i == total_codes:
            print(f"处理进度: {i}/{total_codes} ({code})")

        if i % flush_every_codes == 0:
            flush_all_buffers()

    flush_all_buffers()

    touched_list = sorted(touched_partitions)
    if touched_list:
        touched_text = ", ".join([f"{y}-{m:02d}" for y, m in touched_list])
        print(f"本次有增量写入的月份分区: {touched_text}")
        print("开始按月份合并 staging 并替换正式分区...")
        for year, month in touched_list:
            _compact_month_partition(base_dir, staging_dir, year, month)

    if os.path.exists(staging_dir):
        shutil.rmtree(staging_dir, ignore_errors=True)

    print("\n所有因子数据保存完成（staging + 月度合并模式）！")


# ==========================================
# 新版保存：按中文因子名分区 + 年月分区 + 长表 time/htsc_code/value
# 路径示例：D:\database\signal_daily\factor=顶背离\year=2026\month=05\merged.parquet
# 写入语义：旧值优先，仅用新值补旧值空缺或新增键
# ==========================================
def _month_start_range(start_dt: pd.Timestamp, end_dt: pd.Timestamp) -> list[pd.Timestamp]:
    cursor = pd.Timestamp(year=start_dt.year, month=start_dt.month, day=1)
    end_cursor = pd.Timestamp(year=end_dt.year, month=end_dt.month, day=1)
    result: list[pd.Timestamp] = []
    while cursor <= end_cursor:
        result.append(cursor)
        cursor = cursor + pd.offsets.MonthBegin(1)
    return result


def _factor_month_to_long_polars(
    factor_df: pd.DataFrame,
    month_start: pd.Timestamp,
    month_end: pd.Timestamp,
    drop_null_values: bool = False,
) -> pl.DataFrame | None:
    idx = pd.to_datetime(factor_df.index).floor("D")
    keep_mask = (idx >= month_start) & (idx <= month_end)
    if not keep_mask.any():
        return None

    # attrs中的观测键只用于下面的缺失行保留，不能随切片/reset/melt反复深复制。
    plain = pd.DataFrame(factor_df.to_numpy(copy=False), index=factor_df.index,
                         columns=factor_df.columns, copy=False)
    sliced = plain.loc[keep_mask].copy()
    if sliced.empty:
        return None

    sliced.index = idx[keep_mask]
    sliced.index.name = "time"
    long_df = (
        sliced.reset_index()
        .melt(id_vars="time", var_name="htsc_code", value_name="value")
        .drop_duplicates(subset=["time", "htsc_code"], keep="last")
    )
    numeric_values = pd.to_numeric(long_df["value"], errors="coerce")
    infinite = np.isinf(numeric_values.to_numpy(dtype=np.float64))
    if infinite.any():
        samples = long_df.loc[infinite, ["time", "htsc_code", "value"]].head(5).to_dict("records")
        raise FloatingPointError(f"因子结果存在 inf，拒绝进入落盘分区，样例={samples}")
    if drop_null_values:
        keep_values = np.isfinite(numeric_values)
        observed_keys = factor_df.attrs.get("observed_keys")
        if observed_keys is not None and len(observed_keys):
            if not isinstance(observed_keys, pd.MultiIndex):
                observed_keys = pd.MultiIndex.from_tuples(observed_keys, names=factor_df.attrs["observed_key_names"])
            keys = pd.MultiIndex.from_frame(long_df[list(observed_keys.names)])
            keep_values |= keys.isin(observed_keys)
        long_df = long_df.loc[keep_values].copy()
        long_df["value"] = numeric_values.loc[long_df.index]
    if long_df.empty:
        return None

    return (
        pl.from_pandas(long_df, include_index=False)
        .with_columns([
            pl.col("time").cast(pl.Datetime).alias("time"),
            pl.col("htsc_code").cast(pl.Utf8).alias("htsc_code"),
            pl.col("value").cast(pl.Float32).alias("value"),
        ])
        .sort(["time", "htsc_code"])
    )


def _write_factor_month_incremental_part(
    base_dir: str,
    factor_name: str,
    year: int,
    month: int,
    new_df: pl.DataFrame,
) -> tuple[str, int]:
    factor_dir_name = _sanitize_factor_dir_name(factor_name)
    if (factor_dir_name == "v2_signal_peak_valley"
            or factor_dir_name in globals().get("V2_FACTOR_NAME_MAP", {}).values()):
        # D28：只发布截止日后的事后标签；更早原始行情仍可作计算上下文。
        if (int(year), int(month)) <= (2026, 4):
            return "", 0
        new_df = new_df.filter(pl.col("time").dt.date() >= pl.lit(pd.Timestamp("2026-05-01").date()))
        if new_df.is_empty():
            return "", 0
    final_dir = os.path.join(base_dir, f"factor={factor_dir_name}", f"year={year}", f"month={month:02d}")
    os.makedirs(final_dir, exist_ok=True)

    part_path = os.path.join(
        final_dir,
        f"part_{int(time.time() * 1000)}_{os.getpid()}_{uuid.uuid4().hex}.parquet",
    )
    if factor_dir_name == "v2_signal_peak_valley":
        # 历史展示信号的部分月份带有实体分区列和double值，续写时保留原格式。
        original = Path(final_dir) / "merged.parquet"
        if original.exists():
            schema = pl.read_parquet_schema(original)
            constants = {"factor": factor_dir_name, "year": int(year), "month": f"{int(month):02d}"}
            if set(schema) - set(new_df.columns) - set(constants):
                raise ValueError("V2历史分区包含无法确认的附加列，拒绝覆盖")
            additions = [pl.lit(constants[key]).cast(dtype).alias(key)
                         for key, dtype in schema.items() if key not in new_df.columns]
            new_df = new_df.with_columns(additions).select([
                pl.col(key).cast(dtype) for key, dtype in schema.items()])
    _write_parquet_atomic_with_retry(new_df, part_path, compression="snappy")
    return part_path, len(new_df)


def _load_factor_storage_summary(
    base_dir: str,
    factor_names: list[str],
    factor_last_dt_map: dict[str, pd.Timestamp] | None = None,
) -> dict[str, dict[str, object]]:
    last_dates = factor_last_dt_map if factor_last_dt_map is not None else _load_factor_last_date_map(base_dir)
    result: dict[str, dict[str, object]] = {}
    for factor_name in factor_names:
        factor_key = _sanitize_factor_dir_name(factor_name)
        last_dt = last_dates.get(factor_key)
        if last_dt is not None:
            result[str(factor_name)] = {"last_dt": pd.Timestamp(last_dt).floor("D")}
    return result


MAX_SAVE_WORKERS = 10


def _build_factor_save_tasks(
    *,
    ch_name: str,
    eng_name: str,
    factor_df: pd.DataFrame,
    base_dir: str,
    start_dt: pd.Timestamp,
    end_dt: pd.Timestamp,
    existing_last_dt: pd.Timestamp | None,
    existing_codes: set[str] | None = None,
    drop_null_values: bool = False,
    rewrite_existing_range: bool = False,
) -> list[dict[str, Any]]:
    if not isinstance(factor_df, pd.DataFrame) or factor_df.empty:
        return []

    start_dt = pd.Timestamp(start_dt).floor("D")
    end_dt = pd.Timestamp(end_dt).floor("D")
    if (eng_name == "v2_signal_peak_valley"
            or eng_name in globals().get("V2_FACTOR_NAME_MAP", {}).values()):
        start_dt = max(start_dt, pd.Timestamp("2026-05-01"))
    if start_dt > end_dt:
        return []

    _ = existing_codes

    def _task(task_df: pd.DataFrame, task_start: pd.Timestamp, task_end: pd.Timestamp) -> dict[str, Any]:
        return {
            "factor_name": ch_name,
            "factor_key": eng_name,
            "factor_df": task_df,
            "base_dir": base_dir,
            "start_dt": pd.Timestamp(task_start).floor("D"),
            "end_dt": pd.Timestamp(task_end).floor("D"),
            "drop_null_values": bool(drop_null_values),
        }

    if REPAIR_MODE:
        repair_start_dt = max(start_dt, pd.Timestamp(REPAIR_START_DATE).floor("D"))
        repair_end_dt = min(end_dt, pd.Timestamp(REPAIR_END_DATE).floor("D"))
        return (
            [_task(factor_df, repair_start_dt, repair_end_dt)]
            if repair_start_dt <= repair_end_dt
            else []
        )

    if rewrite_existing_range:
        return [_task(factor_df, start_dt, end_dt)]

    if existing_last_dt is None:
        return [_task(factor_df, start_dt, end_dt)]

    tail_start_dt = max(start_dt, pd.Timestamp(existing_last_dt).floor("D") + pd.Timedelta(days=1))
    if tail_start_dt <= end_dt:
        return [_task(factor_df, tail_start_dt, end_dt)]
    return []


def _save_single_factor_task(
    task: dict[str, Any],
) -> tuple[str, int, int, float, pd.Timestamp, pd.Timestamp]:
    task_started_at = perf_counter()
    factor_name = task["factor_name"]
    factor_df = task["factor_df"]
    base_dir = task["base_dir"]
    start_dt = pd.Timestamp(task["start_dt"]).floor("D")
    end_dt = pd.Timestamp(task["end_dt"]).floor("D")

    written_months = 0
    written_rows = 0
    processed_date: pd.Timestamp | None = None
    if bool(task.get("drop_null_values", False)) and isinstance(factor_df, pd.DataFrame):
        input_dates = pd.DatetimeIndex(
            pd.to_datetime(factor_df.index, errors="coerce")
        ).floor("D")
        in_range = input_dates[(input_dates >= start_dt) & (input_dates <= end_dt)]
        if len(in_range) > 0:
            processed_date = pd.Timestamp(in_range.max()).floor("D")
    for month_start in _month_start_range(start_dt, end_dt):
        month_end = min(month_start + pd.offsets.MonthEnd(0), end_dt)
        month_start_clipped = max(month_start, start_dt)
        new_df = _factor_month_to_long_polars(
            factor_df,
            month_start_clipped,
            month_end,
            drop_null_values=bool(task.get("drop_null_values", False)),
        )
        if new_df is None or new_df.is_empty():
            continue
        part_path, part_rows = _write_factor_month_incremental_part(
            base_dir=base_dir,
            factor_name=factor_name,
            year=int(month_start.year),
            month=int(month_start.month),
            new_df=new_df,
        )
        if part_rows == 0:
            continue
        print(
            f"+ 因子增量落盘: {factor_name} {month_start.year}-{month_start.month:02d} "
            f"rows={part_rows} file={os.path.basename(part_path)}"
        )
        written_months += 1
        written_rows += int(part_rows)

    if processed_date is not None:
        _write_factor_processed_date_atomic(
            base_dir=base_dir,
            factor_name=factor_name,
            processed_date=processed_date,
        )
    elapsed_seconds = perf_counter() - task_started_at
    return factor_name, written_months, written_rows, elapsed_seconds, start_dt, end_dt


def save_factor_dfs_to_factor_partitioned_parquet(
    factor_dfs_dict: dict,
    factor_name_map_dict: dict,
    base_dir: str,
    start_date: str,
    end_date: str,
    max_workers: int = MAX_SAVE_WORKERS,
    factor_time_ranges: dict[str, tuple[pd.Timestamp, pd.Timestamp]] | None = None,
    factor_last_dt_map: dict[str, pd.Timestamp] | None = None,
    drop_null_factor_keys: set[str] | None = None,
    rewrite_existing_factor_keys: set[str] | None = None,
) -> None:
    if not factor_dfs_dict:
        print("没有可保存的因子数据。")
        return

    start_dt = pd.Timestamp(start_date).floor("D")
    end_dt = pd.Timestamp(end_date).floor("D")
    if start_dt > end_dt:
        raise ValueError(f"START_DATE 不能晚于 END_DATE: {start_date} > {end_date}")

    factor_items_by_id = {
        str(eng_name).strip(): factor_dfs_dict[eng_name]
        for eng_name in factor_name_map_dict.values()
        if str(eng_name).strip() and eng_name in factor_dfs_dict
    }
    factor_items = [
        (factor_id, factor_id, factor_df)
        for factor_id, factor_df in factor_items_by_id.items()
    ]
    if not factor_items:
        print("factor_name_map 中没有匹配 factor_dfs 的因子。")
        return

    sparse_factor_keys = {
        str(factor_key).strip()
        for factor_key in (drop_null_factor_keys or set())
        if str(factor_key).strip()
    }
    rewrite_factor_keys = {
        str(factor_key).strip()
        for factor_key in (rewrite_existing_factor_keys or set())
        if str(factor_key).strip()
    }

    safe_names: dict[str, str] = {}
    for factor_id, _, _ in factor_items:
        safe = _sanitize_factor_dir_name(factor_id)
        if safe in safe_names and safe_names[safe] != factor_id:
            raise ValueError(f"英文因子 ID 清洗后冲突: {safe_names[safe]} / {factor_id} -> {safe}")
        safe_names[safe] = factor_id

    print(f"开始按因子长表增量保存（part 文件），目标路径: {base_dir}")
    print(f"目标写入区间: {start_dt.date()} ~ {end_dt.date()}")
    print(f"可写入因子数量: {len(factor_items)}")
    print("说明: 本流程只追加 part_*.parquet，不在此处做 merged.parquet 月度合并。")

    factor_storage_summary = _load_factor_storage_summary(
        base_dir=base_dir,
        factor_names=[str(factor_id) for factor_id, _, _ in factor_items],
        factor_last_dt_map=factor_last_dt_map,
    )

    tasks: list[dict[str, Any]] = []
    for factor_id, eng_name, factor_df in factor_items:
        if not isinstance(factor_df, pd.DataFrame) or factor_df.empty:
            continue

        task_start_dt = start_dt
        task_end_dt = end_dt
        if factor_time_ranges and str(eng_name) in factor_time_ranges:
            range_start, range_end = factor_time_ranges[str(eng_name)]
            task_start_dt = max(start_dt, pd.Timestamp(range_start).floor("D"))
            task_end_dt = min(end_dt, pd.Timestamp(range_end).floor("D"))

        storage_item = factor_storage_summary.get(str(factor_id), {})
        tasks.extend(
            _build_factor_save_tasks(
                ch_name=str(factor_id),
                eng_name=str(eng_name),
                factor_df=factor_df,
                base_dir=base_dir,
                start_dt=task_start_dt,
                end_dt=task_end_dt,
                existing_last_dt=storage_item.get("last_dt"),
                drop_null_values=str(eng_name) in sparse_factor_keys,
                rewrite_existing_range=str(eng_name) in rewrite_factor_keys,
            )
        )

    if not tasks:
        print("没有可写入的有效因子任务（可能已全部写到最新日期）。")
        return

    workers = max(1, int(max_workers))
    workers = min(workers, len(tasks))
    print(f"并行线程数: {workers}")

    failed_tasks: list[tuple[str, dict[str, Any]]] = []
    total_written_rows = 0
    total_written_months = 0
    save_batch_started_at = perf_counter()
    if workers == 1:
        for task_idx, task in enumerate(tasks, start=1):
            (
                factor_name,
                written_months,
                written_rows,
                elapsed_seconds,
                task_start_dt,
                task_end_dt,
            ) = _save_single_factor_task(task)
            total_written_rows += int(written_rows)
            total_written_months += int(written_months)
            print(
                _format_save_progress_line(
                    task_idx=task_idx,
                    task_total=len(tasks),
                    factor_name=factor_name,
                    start_dt=task_start_dt,
                    end_dt=task_end_dt,
                    written_months=written_months,
                    written_rows=written_rows,
                    elapsed_seconds=elapsed_seconds,
                    storage_path=Path(task["base_dir"]) / f"factor={_sanitize_factor_dir_name(task['factor_key'])}",
                )
            )
    else:
        try:
            with ThreadPoolExecutor(max_workers=workers) as executor:
                future_to_task = {executor.submit(_save_single_factor_task, task): task for task in tasks}
                done_count = 0
                for future in as_completed(future_to_task):
                    task = future_to_task[future]
                    done_count += 1
                    factor_name = task["factor_name"]
                    try:
                        (
                            finished_name,
                            written_months,
                            written_rows,
                            elapsed_seconds,
                            task_start_dt,
                            task_end_dt,
                        ) = future.result()
                        total_written_rows += int(written_rows)
                        total_written_months += int(written_months)
                        print(
                            _format_save_progress_line(
                                task_idx=done_count,
                                task_total=len(tasks),
                                factor_name=finished_name,
                                start_dt=task_start_dt,
                                end_dt=task_end_dt,
                                written_months=written_months,
                                written_rows=written_rows,
                                elapsed_seconds=elapsed_seconds,
                                storage_path=Path(task["base_dir"]) / f"factor={_sanitize_factor_dir_name(task['factor_key'])}",
                            )
                        )
                    except Exception as exc:
                        print(f"[WARN] 因子任务失败，将顺序重试: {factor_name}，原因: {exc}")
                        failed_tasks.append((factor_name, task))
        except Exception as exc:
            print(f"[WARN] 线程池执行失败，回退顺序执行。原因: {exc}")
            failed_tasks = [(task["factor_name"], task) for task in tasks]

    if failed_tasks:
        print(f"顺序重试失败任务数量: {len(failed_tasks)}")
        for retry_idx, (factor_name, task) in enumerate(failed_tasks, start=1):
            (
                finished_name,
                written_months,
                written_rows,
                elapsed_seconds,
                task_start_dt,
                task_end_dt,
            ) = _save_single_factor_task(task)
            total_written_rows += int(written_rows)
            total_written_months += int(written_months)
            print(
                _format_save_progress_line(
                    task_idx=retry_idx,
                    task_total=len(failed_tasks),
                    factor_name=finished_name,
                    start_dt=task_start_dt,
                    end_dt=task_end_dt,
                    written_months=written_months,
                    written_rows=written_rows,
                    elapsed_seconds=elapsed_seconds,
                    storage_path=Path(task["base_dir"]) / f"factor={_sanitize_factor_dir_name(task['factor_key'])}",
                ).replace("[保存完成]", "[保存重试完成]", 1)
            )

    save_batch_seconds = perf_counter() - save_batch_started_at
    print(
        f"\n[保存汇总] 任务={len(tasks)}，月份={total_written_months}，"
        f"行数={total_written_rows}，耗时={save_batch_seconds:.2f}秒"
    )
    print("所有因子数据保存完成（按因子分区长表增量 part 模式）！")


# 执行保存
_planned_ranges = globals().get("PLANNED_FACTOR_TIME_RANGES", {})
save_factor_dfs_to_factor_partitioned_parquet(
    factor_dfs,
    factor_name_map,
    OUTPUT_BASE_DIR,
    globals().get("EFFECTIVE_START_DATE", START_DATE),
    END_DATE,
    factor_time_ranges=_planned_ranges if _planned_ranges else None,
    factor_last_dt_map=globals().get("_factor_last_dt_map"),
    drop_null_factor_keys={V2_PEAK_VALLEY_SIGNAL_FACTOR_ID},
    rewrite_existing_factor_keys={V2_PEAK_VALLEY_SIGNAL_FACTOR_ID},
)

def _run_stock_size_style_pure_post_write(
    *,
    base_dir: str,
    plan_df: pd.DataFrame,
    factor_last_dt_map: dict[str, pd.Timestamp] | None,
) -> dict[str, object] | None:
    score_keys = set(SIZE_STYLE_PURE_FACTOR_NAME_MAP.values())
    if not isinstance(plan_df, pd.DataFrame) or plan_df.empty:
        print("纯市值风格评分派生阶段跳过：没有因子缺失计划。")
        return None
    needed = plan_df[
        plan_df["factor_en"].astype(str).isin(score_keys)
        & plan_df["status"].isin(["missing", "stale"])
        & plan_df["plan_start"].notna()
        & plan_df["plan_end"].notna()
    ].copy()
    if needed.empty:
        print("纯市值风格评分派生阶段跳过：相关因子已是最新。")
        return None

    factor_ranges = {
        str(row["factor_en"]): (
            pd.Timestamp(row["plan_start"]).floor("D"),
            pd.Timestamp(row["plan_end"]).floor("D"),
        )
        for _, row in needed.iterrows()
    }
    run_start = min(start for start, _ in factor_ranges.values())
    run_end = max(end for _, end in factor_ranges.values())
    selected_name_map = {
        ch_name: factor_key
        for ch_name, factor_key in SIZE_STYLE_PURE_FACTOR_NAME_MAP.items()
        if factor_key in factor_ranges
    }
    print(
        f"\n[派生阶段] 纯市值风格评分，"
        f"区间={run_start.date()} ~ {run_end.date()}，因子={len(selected_name_map)}"
    )

    last_result: dict[str, object] | None = None
    for month_start in _month_start_range(run_start, run_end):
        chunk_start = max(run_start, month_start)
        chunk_end = min(run_end, month_start + pd.offsets.MonthEnd(0))
        # 不传股票子集，始终使用当月完整沪深股票横截面排名。
        chunk_result = build_stock_size_style_pure_bundle(
            base_dir=base_dir,
            start_date=chunk_start,
            end_date=chunk_end,
        )
        chunk_factor_dfs = {
            key: frame
            for key, frame in chunk_result["factor_dfs"].items()
            if key in factor_ranges
        }
        # D17: 真实行情日即使自由流通市值未知也保留评分NULL；无K线槽位不补行。
        observed_rows = con.execute(
            f"SELECT htsc_code, CAST(time AS TIMESTAMP) AS time FROM {VIEW_NAME} "
            "WHERE CAST(time AS DATE) BETWEEN ? AND ?",
            [chunk_start.date(), chunk_end.date()],
        ).df()
        observed_index = pd.MultiIndex.from_frame(observed_rows[["htsc_code", "time"]])
        _attach_observed_factor_keys(chunk_factor_dfs.values(), observed_index)
        save_factor_dfs_to_factor_partitioned_parquet(
            chunk_factor_dfs,
            selected_name_map,
            base_dir,
            str(chunk_start.date()),
            str(chunk_end.date()),
            factor_time_ranges=factor_ranges,
            factor_last_dt_map=factor_last_dt_map,
            drop_null_factor_keys=set(chunk_factor_dfs),
        )
        last_result = {
            "bundle_id": chunk_result["bundle_id"],
            "factor_dfs": chunk_factor_dfs,
            "factor_name_map": selected_name_map,
        }
        print(f"[派生完成] 纯市值风格评分 {chunk_start.date()} ~ {chunk_end.date()}")
    return last_result



_size_style_pure_result = _run_stock_size_style_pure_post_write(
    base_dir=OUTPUT_BASE_DIR,
    plan_df=factor_plan_df,
    factor_last_dt_map=globals().get("_factor_last_dt_map"),
)
if _size_style_pure_result is not None:
    factor_dfs.update(_size_style_pure_result["factor_dfs"])
    factor_name_map.update(_size_style_pure_result["factor_name_map"])


def _run_stock_momentum_style_post_write(
    *,
    base_dir: str,
    plan_df: pd.DataFrame,
    factor_last_dt_map: dict[str, pd.Timestamp] | None,
) -> dict[str, object] | None:
    score_keys = set(MOMENTUM_STYLE_FACTOR_NAME_MAP.values())
    if not isinstance(plan_df, pd.DataFrame) or plan_df.empty:
        print("股票动量风格评分派生阶段跳过：没有因子缺失计划。")
        return None
    needed = plan_df[
        plan_df["factor_en"].astype(str).isin(score_keys)
        & plan_df["status"].isin(["missing", "stale"])
        & plan_df["plan_start"].notna()
        & plan_df["plan_end"].notna()
    ].copy()
    if needed.empty:
        print("股票动量风格评分派生阶段跳过：相关因子已是最新。")
        return None

    factor_ranges = {
        str(row["factor_en"]): (
            pd.Timestamp(row["plan_start"]).floor("D"),
            pd.Timestamp(row["plan_end"]).floor("D"),
        )
        for _, row in needed.iterrows()
    }
    run_start = min(start for start, _ in factor_ranges.values())
    run_end = max(end for _, end in factor_ranges.values())
    selected_name_map = {
        ch_name: factor_key
        for ch_name, factor_key in MOMENTUM_STYLE_FACTOR_NAME_MAP.items()
        if factor_key in factor_ranges
    }
    print(
        f"\n[派生阶段] 股票动量风格评分，"
        f"区间={run_start.date()} ~ {run_end.date()}，因子={len(selected_name_map)}"
    )

    last_result: dict[str, object] | None = None
    for month_start in _month_start_range(run_start, run_end):
        chunk_start = max(run_start, month_start)
        chunk_end = min(run_end, month_start + pd.offsets.MonthEnd(0))
        chunk_result = build_stock_momentum_style_bundle(
            signal_base_dir=base_dir,
            market_base_dir=BASE_PATH,
            start_date=chunk_start,
            end_date=chunk_end,
            target_codes=(PRODUCTION_SCOPE["stock_codes"] if PRODUCTION_SCOPE else None),
        )
        chunk_factor_dfs = {
            key: frame
            for key, frame in chunk_result["factor_dfs"].items()
            if key in factor_ranges
        }
        save_factor_dfs_to_factor_partitioned_parquet(
            chunk_factor_dfs,
            selected_name_map,
            base_dir,
            str(chunk_start.date()),
            str(chunk_end.date()),
            factor_time_ranges=factor_ranges,
            factor_last_dt_map=factor_last_dt_map,
            drop_null_factor_keys=set(),  # 缺失是未知值，不能删掉预热或异常输入的记录。
        )
        last_result = {
            "bundle_id": chunk_result["bundle_id"],
            "factor_dfs": chunk_factor_dfs,
            "factor_name_map": selected_name_map,
        }
        print(f"[派生完成] 股票动量风格评分 {chunk_start.date()} ~ {chunk_end.date()}")
    return last_result


_momentum_style_result = _run_stock_momentum_style_post_write(
    base_dir=OUTPUT_BASE_DIR,
    plan_df=factor_plan_df,
    factor_last_dt_map=globals().get("_factor_last_dt_map"),
)
if _momentum_style_result is not None:
    factor_dfs.update(_momentum_style_result["factor_dfs"])
    factor_name_map.update(_momentum_style_result["factor_name_map"])


def _run_stock_liquidity_composite_post_write(
    *,
    base_dir: str,
    plan_df: pd.DataFrame,
    factor_last_dt_map: dict[str, pd.Timestamp] | None,
) -> dict[str, object] | None:
    score_keys = set(LIQUIDITY_COMPOSITE_FACTOR_NAME_MAP.values())
    if not isinstance(plan_df, pd.DataFrame) or plan_df.empty:
        print("股票流动性综合评分派生阶段跳过：没有因子缺失计划。")
        return None
    needed = plan_df[
        plan_df["factor_en"].astype(str).isin(score_keys)
        & plan_df["status"].isin(["missing", "stale"])
        & plan_df["plan_start"].notna()
        & plan_df["plan_end"].notna()
    ].copy()
    if needed.empty:
        print("股票流动性综合评分派生阶段跳过：相关因子已是最新。")
        return None

    factor_ranges = {
        str(row["factor_en"]): (
            pd.Timestamp(row["plan_start"]).floor("D"),
            pd.Timestamp(row["plan_end"]).floor("D"),
        )
        for _, row in needed.iterrows()
    }
    run_start = min(start for start, _ in factor_ranges.values())
    run_end = max(end for _, end in factor_ranges.values())
    selected_name_map = {
        ch_name: factor_key
        for ch_name, factor_key in LIQUIDITY_COMPOSITE_FACTOR_NAME_MAP.items()
        if factor_key in factor_ranges
    }
    print(
        f"\n[派生阶段] 股票流动性综合评分，"
        f"区间={run_start.date()} ~ {run_end.date()}，因子={len(selected_name_map)}"
    )

    last_result: dict[str, object] | None = None
    for month_start in _month_start_range(run_start, run_end):
        chunk_start = max(run_start, month_start)
        chunk_end = min(run_end, month_start + pd.offsets.MonthEnd(0))
        chunk_result = build_stock_liquidity_composite_bundle(
            base_dir=base_dir,
            start_date=chunk_start,
            end_date=chunk_end,
        )
        chunk_factor_dfs = {
            key: frame
            for key, frame in chunk_result["factor_dfs"].items()
            if key in factor_ranges
        }
        save_factor_dfs_to_factor_partitioned_parquet(
            chunk_factor_dfs,
            selected_name_map,
            base_dir,
            str(chunk_start.date()),
            str(chunk_end.date()),
            factor_time_ranges=factor_ranges,
            factor_last_dt_map=factor_last_dt_map,
            drop_null_factor_keys=set(),  # 缺失是未知值，不能删掉预热或异常输入的记录。
        )
        last_result = {
            "bundle_id": chunk_result["bundle_id"],
            "factor_dfs": chunk_factor_dfs,
            "factor_name_map": selected_name_map,
        }
        print(f"[派生完成] 股票流动性综合评分 {chunk_start.date()} ~ {chunk_end.date()}")
    return last_result


_liquidity_composite_result = _run_stock_liquidity_composite_post_write(
    base_dir=OUTPUT_BASE_DIR,
    plan_df=factor_plan_df,
    factor_last_dt_map=globals().get("_factor_last_dt_map"),
)
if _liquidity_composite_result is not None:
    factor_dfs.update(_liquidity_composite_result["factor_dfs"])
    factor_name_map.update(_liquidity_composite_result["factor_name_map"])


def _run_stock_low_volatility_style_post_write(
    *,
    base_dir: str,
    plan_df: pd.DataFrame,
    factor_last_dt_map: dict[str, pd.Timestamp] | None,
) -> dict[str, object] | None:
    score_keys = set(LOW_VOLATILITY_STYLE_FACTOR_NAME_MAP.values())
    if not isinstance(plan_df, pd.DataFrame) or plan_df.empty:
        print("股票低波风格评分派生阶段跳过：没有因子缺失计划。")
        return None
    needed = plan_df[
        plan_df["factor_en"].astype(str).isin(score_keys)
        & plan_df["status"].isin(["missing", "stale"])
        & plan_df["plan_start"].notna()
        & plan_df["plan_end"].notna()
    ].copy()
    if needed.empty:
        print("股票低波风格评分派生阶段跳过：相关因子已是最新。")
        return None

    factor_ranges = {
        str(row["factor_en"]): (
            pd.Timestamp(row["plan_start"]).floor("D"),
            pd.Timestamp(row["plan_end"]).floor("D"),
        )
        for _, row in needed.iterrows()
    }
    run_start = min(start for start, _ in factor_ranges.values())
    run_end = max(end for _, end in factor_ranges.values())
    selected_name_map = {
        ch_name: factor_key
        for ch_name, factor_key in LOW_VOLATILITY_STYLE_FACTOR_NAME_MAP.items()
        if factor_key in factor_ranges
    }
    print(
        f"\n[派生阶段] 股票低波风格评分，"
        f"区间={run_start.date()} ~ {run_end.date()}，因子={len(selected_name_map)}"
    )

    last_result: dict[str, object] | None = None
    for month_start in _month_start_range(run_start, run_end):
        chunk_start = max(run_start, month_start)
        chunk_end = min(run_end, month_start + pd.offsets.MonthEnd(0))
        # 不传股票子集，始终使用当月完整沪深股票横截面排名。
        chunk_result = build_stock_low_volatility_style_bundle(
            base_dir=base_dir,
            start_date=chunk_start,
            end_date=chunk_end,
        )
        chunk_factor_dfs = {
            key: frame
            for key, frame in chunk_result["factor_dfs"].items()
            if key in factor_ranges
        }
        save_factor_dfs_to_factor_partitioned_parquet(
            chunk_factor_dfs,
            selected_name_map,
            base_dir,
            str(chunk_start.date()),
            str(chunk_end.date()),
            factor_time_ranges=factor_ranges,
            factor_last_dt_map=factor_last_dt_map,
            drop_null_factor_keys=set(),  # 缺失是未知值，不能删掉预热或异常输入的记录。
        )
        last_result = {
            "bundle_id": chunk_result["bundle_id"],
            "factor_dfs": chunk_factor_dfs,
            "factor_name_map": selected_name_map,
        }
        print(f"[派生完成] 股票低波风格评分 {chunk_start.date()} ~ {chunk_end.date()}")
    return last_result


_low_volatility_style_result = _run_stock_low_volatility_style_post_write(
    base_dir=OUTPUT_BASE_DIR,
    plan_df=factor_plan_df,
    factor_last_dt_map=globals().get("_factor_last_dt_map"),
)
if _low_volatility_style_result is not None:
    factor_dfs.update(_low_volatility_style_result["factor_dfs"])
    factor_name_map.update(_low_volatility_style_result["factor_name_map"])


def _run_stock_value_normalized_post_write(
    *,
    base_dir: str,
    plan_df: pd.DataFrame,
    factor_last_dt_map: dict[str, pd.Timestamp] | None,
) -> dict[str, object] | None:
    normalized_keys = set(VALUE_NORMALIZED_FACTOR_NAME_MAP.values())
    if not isinstance(plan_df, pd.DataFrame) or plan_df.empty:
        print("价值标准化派生阶段跳过：没有因子缺失计划。")
        return None
    needed = plan_df[
        plan_df["factor_en"].astype(str).isin(normalized_keys)
        & plan_df["status"].isin(["missing", "stale"])
        & plan_df["plan_start"].notna()
        & plan_df["plan_end"].notna()
    ].copy()
    if needed.empty:
        print("价值标准化派生阶段跳过：相关因子已是最新。")
        return None

    factor_ranges = {
        str(row["factor_en"]): (
            pd.Timestamp(row["plan_start"]).floor("D"),
            pd.Timestamp(row["plan_end"]).floor("D"),
        )
        for _, row in needed.iterrows()
    }
    run_start = min(start for start, _ in factor_ranges.values())
    run_end = max(end for _, end in factor_ranges.values())
    selected_name_map = {
        ch_name: factor_key
        for ch_name, factor_key in VALUE_NORMALIZED_FACTOR_NAME_MAP.items()
        if factor_key in factor_ranges
    }
    print(
        f"\n[派生阶段] 价值去极值与标准化因子，"
        f"区间={run_start.date()} ~ {run_end.date()}，因子={len(selected_name_map)}"
    )

    last_result: dict[str, object] | None = None
    for month_start in _month_start_range(run_start, run_end):
        chunk_start = max(run_start, month_start)
        chunk_end = min(run_end, month_start + pd.offsets.MonthEnd(0))
        # 标准化入口不接收股票子集，始终使用当月完整 A 股横截面。
        chunk_result = build_stock_value_normalized_factor_bundle(
            base_dir=base_dir,
            start_date=chunk_start,
            end_date=chunk_end,
        )
        chunk_factor_dfs = {
            key: frame
            for key, frame in chunk_result["factor_dfs"].items()
            if key in factor_ranges
        }
        save_factor_dfs_to_factor_partitioned_parquet(
            chunk_factor_dfs,
            selected_name_map,
            base_dir,
            str(chunk_start.date()),
            str(chunk_end.date()),
            factor_time_ranges=factor_ranges,
            factor_last_dt_map=factor_last_dt_map,
        )
        last_result = {
            "bundle_id": chunk_result["bundle_id"],
            "factor_dfs": chunk_factor_dfs,
            "factor_name_map": selected_name_map,
        }
        print(f"[派生完成] 价值标准化 {chunk_start.date()} ~ {chunk_end.date()}")
    return last_result


_value_normalized_result = _run_stock_value_normalized_post_write(
    base_dir=OUTPUT_BASE_DIR,
    plan_df=factor_plan_df,
    factor_last_dt_map=globals().get("_factor_last_dt_map"),
)
if _value_normalized_result is not None:
    factor_dfs.update(_value_normalized_result["factor_dfs"])
    factor_name_map.update(_value_normalized_result["factor_name_map"])


def _run_stock_value_model_post_write(
    *,
    base_dir: str,
    plan_df: pd.DataFrame,
    factor_last_dt_map: dict[str, pd.Timestamp] | None,
) -> dict[str, object] | None:
    model_keys = set(VALUE_MODEL_FACTOR_NAME_MAP.values())
    if not isinstance(plan_df, pd.DataFrame) or plan_df.empty:
        print("价值模型综合评分派生阶段跳过：没有因子缺失计划。")
        return None
    needed = plan_df[
        plan_df["factor_en"].astype(str).isin(model_keys)
        & plan_df["status"].isin(["missing", "stale"])
        & plan_df["plan_start"].notna()
        & plan_df["plan_end"].notna()
    ].copy()
    if needed.empty:
        print("价值模型综合评分派生阶段跳过：相关因子已是最新。")
        return None

    factor_ranges = {
        str(row["factor_en"]): (
            max(pd.Timestamp(row["plan_start"]).floor("D"), VALUE_MODEL_START_DATE),
            pd.Timestamp(row["plan_end"]).floor("D"),
        )
        for _, row in needed.iterrows()
    }
    factor_ranges = {
        key: date_range
        for key, date_range in factor_ranges.items()
        if date_range[0] <= date_range[1]
    }
    if not factor_ranges:
        print("价值模型综合评分派生阶段跳过：目标区间早于 2015-01-01。")
        return None

    run_start = min(start for start, _ in factor_ranges.values())
    run_end = max(end for _, end in factor_ranges.values())
    selected_name_map = {
        ch_name: factor_key
        for ch_name, factor_key in VALUE_MODEL_FACTOR_NAME_MAP.items()
        if factor_key in factor_ranges
    }
    print(
        f"\n[派生阶段] 价值模型综合评分，"
        f"区间={run_start.date()} ~ {run_end.date()}"
    )

    last_result: dict[str, object] | None = None
    for month_start in _month_start_range(run_start, run_end):
        chunk_start = max(run_start, month_start)
        chunk_end = min(run_end, month_start + pd.offsets.MonthEnd(0))
        chunk_result = build_stock_value_model_composite_score_bundle(
            base_dir=base_dir,
            start_date=chunk_start,
            end_date=chunk_end,
        )
        save_factor_dfs_to_factor_partitioned_parquet(
            chunk_result["factor_dfs"],
            selected_name_map,
            base_dir,
            str(chunk_start.date()),
            str(chunk_end.date()),
            factor_time_ranges=factor_ranges,
            factor_last_dt_map=factor_last_dt_map,
        )
        last_result = {
            "bundle_id": chunk_result["bundle_id"],
            "factor_dfs": chunk_result["factor_dfs"],
            "factor_name_map": selected_name_map,
        }
        print(f"[派生完成] 价值模型综合评分 {chunk_start.date()} ~ {chunk_end.date()}")
    return last_result


_value_model_result = _run_stock_value_model_post_write(
    base_dir=OUTPUT_BASE_DIR,
    plan_df=factor_plan_df,
    factor_last_dt_map=globals().get("_factor_last_dt_map"),
)
if _value_model_result is not None:
    factor_dfs.update(_value_model_result["factor_dfs"])
    factor_name_map.update(_value_model_result["factor_name_map"])


def _run_stock_growth_normalized_post_write(
    *,
    base_dir: str,
    plan_df: pd.DataFrame,
    stock_codes: set[str],
    factor_last_dt_map: dict[str, pd.Timestamp] | None,
) -> dict[str, object] | None:
    normalized_keys = set(GROWTH_NORMALIZED_FACTOR_NAME_MAP.values())
    if not isinstance(plan_df, pd.DataFrame) or plan_df.empty:
        print("成长标准化派生阶段跳过：没有因子缺失计划。")
        return None
    needed = plan_df[
        plan_df["factor_en"].astype(str).isin(normalized_keys)
        & plan_df["status"].isin(["missing", "stale"])
        & plan_df["plan_start"].notna()
        & plan_df["plan_end"].notna()
    ].copy()
    if needed.empty:
        print("成长标准化派生阶段跳过：相关因子已是最新。")
        return None

    factor_ranges = {
        str(row["factor_en"]): (
            pd.Timestamp(row["plan_start"]).floor("D"),
            pd.Timestamp(row["plan_end"]).floor("D"),
        )
        for _, row in needed.iterrows()
    }
    run_start = min(start for start, _ in factor_ranges.values())
    run_end = max(end for _, end in factor_ranges.values())
    selected_name_map = {
        ch_name: factor_key
        for ch_name, factor_key in GROWTH_NORMALIZED_FACTOR_NAME_MAP.items()
        if factor_key in factor_ranges
    }
    print(
        f"\n[派生阶段] 成长标准化因子，区间={run_start.date()} ~ {run_end.date()}，"
        f"因子={len(selected_name_map)}，股票={len(stock_codes)}"
    )

    last_result: dict[str, object] | None = None
    for month_start in _month_start_range(run_start, run_end):
        chunk_start = max(run_start, month_start)
        chunk_end = min(run_end, month_start + pd.offsets.MonthEnd(0))
        chunk_result = build_stock_growth_normalized_factor_bundle(
            base_dir=base_dir,
            start_date=chunk_start,
            end_date=chunk_end,
            stock_codes=stock_codes,
        )
        chunk_factor_dfs = {
            key: frame
            for key, frame in chunk_result["factor_dfs"].items()
            if key in factor_ranges
        }
        save_factor_dfs_to_factor_partitioned_parquet(
            chunk_factor_dfs,
            selected_name_map,
            base_dir,
            str(chunk_start.date()),
            str(chunk_end.date()),
            factor_time_ranges=factor_ranges,
            factor_last_dt_map=factor_last_dt_map,
        )
        last_result = {
            "bundle_id": chunk_result["bundle_id"],
            "factor_dfs": chunk_factor_dfs,
            "factor_name_map": selected_name_map,
        }
        print(f"[派生完成] 成长标准化 {chunk_start.date()} ~ {chunk_end.date()}")
    return last_result


_growth_normalized_result = _run_stock_growth_normalized_post_write(
    base_dir=OUTPUT_BASE_DIR,
    plan_df=factor_plan_df,
    stock_codes=set(_stock_source_code_set),
    factor_last_dt_map=globals().get("_factor_last_dt_map"),
)
if _growth_normalized_result is not None:
    factor_dfs.update(_growth_normalized_result["factor_dfs"])
    factor_name_map.update(_growth_normalized_result["factor_name_map"])


def _run_stock_growth_industry_normalized_post_write(
    *,
    base_dir: str,
    plan_df: pd.DataFrame,
    factor_last_dt_map: dict[str, pd.Timestamp] | None,
) -> dict[str, object] | None:
    factor_keys = set(GROWTH_INDUSTRY_NORMALIZED_FACTOR_NAME_MAP.values())
    if not isinstance(plan_df, pd.DataFrame) or plan_df.empty:
        print("成长行业标准化派生阶段跳过：没有因子缺失计划。")
        return None
    needed = plan_df[
        plan_df["factor_en"].astype(str).isin(factor_keys)
        & plan_df["status"].isin(["missing", "stale"])
        & plan_df["plan_start"].notna()
        & plan_df["plan_end"].notna()
    ].copy()
    if needed.empty:
        print("成长行业标准化派生阶段跳过：相关因子已是最新。")
        return None

    factor_ranges = {
        str(row["factor_en"]): (
            max(
                pd.Timestamp(row["plan_start"]).floor("D"),
                GROWTH_INDUSTRY_NORMALIZED_START_DATE,
            ),
            pd.Timestamp(row["plan_end"]).floor("D"),
        )
        for _, row in needed.iterrows()
    }
    factor_ranges = {
        key: value for key, value in factor_ranges.items() if value[0] <= value[1]
    }
    if not factor_ranges:
        print("成长行业标准化派生阶段跳过：目标区间早于首个 881 快照。")
        return None
    run_start = min(start for start, _ in factor_ranges.values())
    run_end = max(end for _, end in factor_ranges.values())
    selected_name_map = {
        name: key
        for name, key in GROWTH_INDUSTRY_NORMALIZED_FACTOR_NAME_MAP.items()
        if key in factor_ranges
    }
    print(
        f"\n[派生阶段] 成长风格综合评分(行业标准化)，"
        f"区间={run_start.date()} ~ {run_end.date()}"
    )

    last_result: dict[str, object] | None = None
    for month_start in _month_start_range(run_start, run_end):
        chunk_start = max(run_start, month_start)
        chunk_end = min(run_end, month_start + pd.offsets.MonthEnd(0))
        chunk_result = build_stock_growth_industry_normalized_factor_bundle(
            base_dir=base_dir,
            start_date=chunk_start,
            end_date=chunk_end,
        )
        chunk_factor_dfs = {
            key: frame
            for key, frame in chunk_result["factor_dfs"].items()
            if key in factor_ranges
        }
        save_factor_dfs_to_factor_partitioned_parquet(
            chunk_factor_dfs,
            selected_name_map,
            base_dir,
            str(chunk_start.date()),
            str(chunk_end.date()),
            factor_time_ranges=factor_ranges,
            factor_last_dt_map=factor_last_dt_map,
            drop_null_factor_keys=set(),  # D17: 缺少必要输入的适用记录保留NULL。
        )
        last_result = {
            "bundle_id": chunk_result["bundle_id"],
            "factor_dfs": chunk_factor_dfs,
            "factor_name_map": selected_name_map,
        }
        print(
            f"[派生完成] 成长风格综合评分(行业标准化) "
            f"{chunk_start.date()} ~ {chunk_end.date()}"
        )
    return last_result



_growth_industry_normalized_result = _run_stock_growth_industry_normalized_post_write(
    base_dir=OUTPUT_BASE_DIR,
    plan_df=factor_plan_df,
    factor_last_dt_map=globals().get("_factor_last_dt_map"),
)
if _growth_industry_normalized_result is not None:
    factor_dfs.update(_growth_industry_normalized_result["factor_dfs"])
    factor_name_map.update(_growth_industry_normalized_result["factor_name_map"])


def _run_stock_value_model_industry_normalized_post_write(
    *,
    base_dir: str,
    plan_df: pd.DataFrame,
    factor_last_dt_map: dict[str, pd.Timestamp] | None,
) -> dict[str, object] | None:
    factor_keys = set(VALUE_MODEL_INDUSTRY_NORMALIZED_FACTOR_NAME_MAP.values())
    if not isinstance(plan_df, pd.DataFrame) or plan_df.empty:
        print("价值行业标准化派生阶段跳过：没有因子缺失计划。")
        return None
    needed = plan_df[
        plan_df["factor_en"].astype(str).isin(factor_keys)
        & plan_df["status"].isin(["missing", "stale"])
        & plan_df["plan_start"].notna()
        & plan_df["plan_end"].notna()
    ].copy()
    if needed.empty:
        print("价值行业标准化派生阶段跳过：相关因子已是最新。")
        return None

    factor_ranges = {
        str(row["factor_en"]): (
            max(
                pd.Timestamp(row["plan_start"]).floor("D"),
                VALUE_MODEL_INDUSTRY_NORMALIZED_START_DATE,
            ),
            pd.Timestamp(row["plan_end"]).floor("D"),
        )
        for _, row in needed.iterrows()
    }
    factor_ranges = {
        key: value for key, value in factor_ranges.items() if value[0] <= value[1]
    }
    if not factor_ranges:
        print("价值行业标准化派生阶段跳过：目标区间早于首个 881 快照。")
        return None
    run_start = min(start for start, _ in factor_ranges.values())
    run_end = max(end for _, end in factor_ranges.values())
    selected_name_map = {
        name: key
        for name, key in VALUE_MODEL_INDUSTRY_NORMALIZED_FACTOR_NAME_MAP.items()
        if key in factor_ranges
    }
    print(
        f"\n[派生阶段] 价值模型综合评分(行业标准化)，"
        f"区间={run_start.date()} ~ {run_end.date()}"
    )

    last_result: dict[str, object] | None = None
    for month_start in _month_start_range(run_start, run_end):
        chunk_start = max(run_start, month_start)
        chunk_end = min(run_end, month_start + pd.offsets.MonthEnd(0))
        chunk_result = build_stock_value_model_industry_normalized_score_bundle(
            base_dir=base_dir,
            start_date=chunk_start,
            end_date=chunk_end,
        )
        chunk_factor_dfs = {
            key: frame
            for key, frame in chunk_result["factor_dfs"].items()
            if key in factor_ranges
        }
        save_factor_dfs_to_factor_partitioned_parquet(
            chunk_factor_dfs,
            selected_name_map,
            base_dir,
            str(chunk_start.date()),
            str(chunk_end.date()),
            factor_time_ranges=factor_ranges,
            factor_last_dt_map=factor_last_dt_map,
            drop_null_factor_keys=set(),  # D17: 缺少必要输入的适用记录保留NULL。
        )
        last_result = {
            "bundle_id": chunk_result["bundle_id"],
            "factor_dfs": chunk_factor_dfs,
            "factor_name_map": selected_name_map,
        }
        print(
            f"[派生完成] 价值模型综合评分(行业标准化) "
            f"{chunk_start.date()} ~ {chunk_end.date()}"
        )
    return last_result



_value_model_industry_normalized_result = (
    _run_stock_value_model_industry_normalized_post_write(
        base_dir=OUTPUT_BASE_DIR,
        plan_df=factor_plan_df,
        factor_last_dt_map=globals().get("_factor_last_dt_map"),
    )
)
if _value_model_industry_normalized_result is not None:
    factor_dfs.update(_value_model_industry_normalized_result["factor_dfs"])
    factor_name_map.update(_value_model_industry_normalized_result["factor_name_map"])


def _run_stock_growth_multi_board_normalized_post_write(
    *,
    base_dir: str,
    plan_df: pd.DataFrame,
    factor_last_dt_map: dict[str, pd.Timestamp] | None,
) -> dict[str, object] | None:
    factor_keys = set(GROWTH_MULTI_BOARD_NORMALIZED_FACTOR_NAME_MAP.values())
    if not isinstance(plan_df, pd.DataFrame) or plan_df.empty:
        print("成长多板块标准化派生阶段跳过：没有因子缺失计划。")
        return None
    needed = plan_df[
        plan_df["factor_en"].astype(str).isin(factor_keys)
        & plan_df["status"].isin(["missing", "stale"])
        & plan_df["plan_start"].notna()
        & plan_df["plan_end"].notna()
    ].copy()
    if needed.empty:
        print("成长多板块标准化派生阶段跳过：相关因子已是最新。")
        return None

    factor_ranges = {
        str(row["factor_en"]): (
            max(
                pd.Timestamp(row["plan_start"]).floor("D"),
                GROWTH_MULTI_BOARD_NORMALIZED_START_DATE,
            ),
            pd.Timestamp(row["plan_end"]).floor("D"),
        )
        for _, row in needed.iterrows()
    }
    factor_ranges = {
        key: value for key, value in factor_ranges.items() if value[0] <= value[1]
    }
    if not factor_ranges:
        print("成长多板块标准化派生阶段跳过：目标区间早于首个板块快照。")
        return None
    run_start = min(start for start, _ in factor_ranges.values())
    run_end = max(end for _, end in factor_ranges.values())
    selected_name_map = {
        name: key
        for name, key in GROWTH_MULTI_BOARD_NORMALIZED_FACTOR_NAME_MAP.items()
        if key in factor_ranges
    }
    print(
        f"\n[派生阶段] 成长风格综合评分(多板块标准化)，"
        f"区间={run_start.date()} ~ {run_end.date()}"
    )

    last_result: dict[str, object] | None = None
    for month_start in _month_start_range(run_start, run_end):
        chunk_start = max(run_start, month_start)
        chunk_end = min(run_end, month_start + pd.offsets.MonthEnd(0))
        chunk_result = build_stock_growth_multi_board_normalized_factor_bundle(
            base_dir=base_dir,
            start_date=chunk_start,
            end_date=chunk_end,
        )
        chunk_factor_dfs = {
            key: frame
            for key, frame in chunk_result["factor_dfs"].items()
            if key in factor_ranges
        }
        save_factor_dfs_to_factor_partitioned_parquet(
            chunk_factor_dfs,
            selected_name_map,
            base_dir,
            str(chunk_start.date()),
            str(chunk_end.date()),
            factor_time_ranges=factor_ranges,
            factor_last_dt_map=factor_last_dt_map,
            drop_null_factor_keys=set(),  # D17: 缺少必要输入的适用记录保留NULL。
        )
        last_result = {
            "bundle_id": chunk_result["bundle_id"],
            "factor_dfs": chunk_factor_dfs,
            "factor_name_map": selected_name_map,
        }
        print(
            f"[派生完成] 成长风格综合评分(多板块标准化) "
            f"{chunk_start.date()} ~ {chunk_end.date()}"
        )
    return last_result



_growth_multi_board_normalized_result = (
    _run_stock_growth_multi_board_normalized_post_write(
        base_dir=OUTPUT_BASE_DIR,
        plan_df=factor_plan_df,
        factor_last_dt_map=globals().get("_factor_last_dt_map"),
    )
)
if _growth_multi_board_normalized_result is not None:
    factor_dfs.update(_growth_multi_board_normalized_result["factor_dfs"])
    factor_name_map.update(_growth_multi_board_normalized_result["factor_name_map"])


def _run_stock_value_model_multi_board_normalized_post_write(
    *,
    base_dir: str,
    plan_df: pd.DataFrame,
    factor_last_dt_map: dict[str, pd.Timestamp] | None,
) -> dict[str, object] | None:
    factor_keys = set(VALUE_MODEL_MULTI_BOARD_NORMALIZED_FACTOR_NAME_MAP.values())
    if not isinstance(plan_df, pd.DataFrame) or plan_df.empty:
        print("价值多板块标准化派生阶段跳过：没有因子缺失计划。")
        return None
    needed = plan_df[
        plan_df["factor_en"].astype(str).isin(factor_keys)
        & plan_df["status"].isin(["missing", "stale"])
        & plan_df["plan_start"].notna()
        & plan_df["plan_end"].notna()
    ].copy()
    if needed.empty:
        print("价值多板块标准化派生阶段跳过：相关因子已是最新。")
        return None

    factor_ranges = {
        str(row["factor_en"]): (
            max(
                pd.Timestamp(row["plan_start"]).floor("D"),
                VALUE_MODEL_MULTI_BOARD_NORMALIZED_START_DATE,
            ),
            pd.Timestamp(row["plan_end"]).floor("D"),
        )
        for _, row in needed.iterrows()
    }
    factor_ranges = {
        key: value for key, value in factor_ranges.items() if value[0] <= value[1]
    }
    if not factor_ranges:
        print("价值多板块标准化派生阶段跳过：目标区间早于首个板块快照。")
        return None
    run_start = min(start for start, _ in factor_ranges.values())
    run_end = max(end for _, end in factor_ranges.values())
    selected_name_map = {
        name: key
        for name, key in VALUE_MODEL_MULTI_BOARD_NORMALIZED_FACTOR_NAME_MAP.items()
        if key in factor_ranges
    }
    print(
        f"\n[派生阶段] 价值模型综合评分(多板块标准化)，"
        f"区间={run_start.date()} ~ {run_end.date()}"
    )

    last_result: dict[str, object] | None = None
    for month_start in _month_start_range(run_start, run_end):
        chunk_start = max(run_start, month_start)
        chunk_end = min(run_end, month_start + pd.offsets.MonthEnd(0))
        chunk_result = build_stock_value_model_multi_board_normalized_score_bundle(
            base_dir=base_dir,
            start_date=chunk_start,
            end_date=chunk_end,
        )
        chunk_factor_dfs = {
            key: frame
            for key, frame in chunk_result["factor_dfs"].items()
            if key in factor_ranges
        }
        save_factor_dfs_to_factor_partitioned_parquet(
            chunk_factor_dfs,
            selected_name_map,
            base_dir,
            str(chunk_start.date()),
            str(chunk_end.date()),
            factor_time_ranges=factor_ranges,
            factor_last_dt_map=factor_last_dt_map,
            drop_null_factor_keys=set(),  # D17: 缺少必要输入的适用记录保留NULL。
        )
        last_result = {
            "bundle_id": chunk_result["bundle_id"],
            "factor_dfs": chunk_factor_dfs,
            "factor_name_map": selected_name_map,
        }
        print(
            f"[派生完成] 价值模型综合评分(多板块标准化) "
            f"{chunk_start.date()} ~ {chunk_end.date()}"
        )
    return last_result



_value_model_multi_board_normalized_result = (
    _run_stock_value_model_multi_board_normalized_post_write(
        base_dir=OUTPUT_BASE_DIR,
        plan_df=factor_plan_df,
        factor_last_dt_map=globals().get("_factor_last_dt_map"),
    )
)
if _value_model_multi_board_normalized_result is not None:
    factor_dfs.update(_value_model_multi_board_normalized_result["factor_dfs"])
    factor_name_map.update(_value_model_multi_board_normalized_result["factor_name_map"])


def _run_stock_dividend_normalized_post_write(
    *,
    base_dir: str,
    plan_df: pd.DataFrame,
    stock_codes: set[str],
    factor_last_dt_map: dict[str, pd.Timestamp] | None,
) -> dict[str, object] | None:
    normalized_keys = set(DIVIDEND_NORMALIZED_FACTOR_NAME_MAP.values())
    if not isinstance(plan_df, pd.DataFrame) or plan_df.empty:
        print("红利标准化派生阶段跳过：没有因子缺失计划。")
        return None
    needed = plan_df[
        plan_df["factor_en"].astype(str).isin(normalized_keys)
        & plan_df["status"].isin(["missing", "stale"])
        & plan_df["plan_start"].notna()
        & plan_df["plan_end"].notna()
    ].copy()
    if needed.empty:
        print("红利标准化派生阶段跳过：相关因子已是最新。")
        return None

    factor_ranges = {
        str(row["factor_en"]): (
            pd.Timestamp(row["plan_start"]).floor("D"),
            pd.Timestamp(row["plan_end"]).floor("D"),
        )
        for _, row in needed.iterrows()
    }
    run_start = min(start for start, _ in factor_ranges.values())
    run_end = max(end for _, end in factor_ranges.values())
    selected_name_map = {
        ch_name: factor_key
        for ch_name, factor_key in DIVIDEND_NORMALIZED_FACTOR_NAME_MAP.items()
        if factor_key in factor_ranges
    }
    print(
        f"\n[派生阶段] 红利标准化因子，区间={run_start.date()} ~ {run_end.date()}，"
        f"因子={len(selected_name_map)}，股票={len(stock_codes)}"
    )

    last_result: dict[str, object] | None = None
    for month_start in _month_start_range(run_start, run_end):
        chunk_start = max(run_start, month_start)
        chunk_end = min(run_end, month_start + pd.offsets.MonthEnd(0))
        chunk_result = build_stock_dividend_normalized_factor_bundle(
            base_dir=base_dir,
            start_date=chunk_start,
            end_date=chunk_end,
            stock_codes=stock_codes,
        )
        chunk_factor_dfs = {
            key: frame
            for key, frame in chunk_result["factor_dfs"].items()
            if key in factor_ranges
        }
        save_factor_dfs_to_factor_partitioned_parquet(
            chunk_factor_dfs,
            selected_name_map,
            base_dir,
            str(chunk_start.date()),
            str(chunk_end.date()),
            factor_time_ranges=factor_ranges,
            factor_last_dt_map=factor_last_dt_map,
        )
        last_result = {
            "bundle_id": chunk_result["bundle_id"],
            "factor_dfs": chunk_factor_dfs,
            "factor_name_map": selected_name_map,
        }
        print(f"[派生完成] 红利标准化 {chunk_start.date()} ~ {chunk_end.date()}")
    return last_result


_dividend_normalized_result = _run_stock_dividend_normalized_post_write(
    base_dir=OUTPUT_BASE_DIR,
    plan_df=factor_plan_df,
    stock_codes=set(_stock_source_code_set),
    factor_last_dt_map=globals().get("_factor_last_dt_map"),
)
if _dividend_normalized_result is not None:
    factor_dfs.update(_dividend_normalized_result["factor_dfs"])
    factor_name_map.update(_dividend_normalized_result["factor_name_map"])


# %% cell 增量信号保存.py 逻辑
SIGNAL_PART_KEY_COLS = ["time", "htsc_code"]


def _normalize_signal_part_schema(frame: pl.DataFrame) -> pl.DataFrame:
    """Normalize Parquet column order before Polars vertical concatenation."""
    signal_columns = [*SIGNAL_PART_KEY_COLS, "value"]
    missing = [column for column in signal_columns if column not in frame.columns]
    if missing:
        raise ValueError(f"signal part 缺少字段: {missing}")
    return frame.select(signal_columns).with_columns(
        pl.col("time").cast(pl.Datetime),
        pl.col("htsc_code").cast(pl.Utf8),
    )


def _signal_part_resolve_target_month_dirs(
    base_dir: Path,
    factor: str | None = None,
    year: int | None = None,
    month: int | None = None,
) -> list[Path]:
    if factor:
        factor_dirs = [base_dir / f"factor={factor}"]
    else:
        factor_dirs = sorted(base_dir.glob("factor=*"))

    month_dirs: list[Path] = []
    for factor_dir in factor_dirs:
        if not factor_dir.exists():
            continue
        year_dirs = [factor_dir / f"year={int(year)}"] if year else sorted(factor_dir.glob("year=*"))
        for year_dir in year_dirs:
            if not year_dir.exists():
                continue
            cur_month_dirs = (
                [year_dir / f"month={int(month):02d}"]
                if month
                else sorted(year_dir.glob("month=*"))
            )
            for month_dir in cur_month_dirs:
                if month_dir.exists():
                    month_dirs.append(month_dir)
    return month_dirs


def _signal_part_compact_month_partition(
    month_dir: Path,
    keep_parts: bool = False,
    overwrite: bool = False,
    replace_start: pd.Timestamp | None = None,
    replace_end: pd.Timestamp | None = None,
    replace_codes: set[str] | None = None,
) -> tuple[int, int]:
    factor_key = month_dir.parent.parent.name.removeprefix("factor=")
    protected_v2 = (factor_key == "v2_signal_peak_valley"
                    or factor_key in globals().get("V2_FACTOR_NAME_MAP", {}).values())
    if protected_v2:
        partition_month = (int(month_dir.parent.name.removeprefix("year=")),
                           int(month_dir.name.removeprefix("month=")))
        if partition_month <= (2026, 4):
            return 0, 0
        if replace_end is not None and pd.Timestamp(replace_end).floor("D") < pd.Timestamp("2026-05-01"):
            return 0, 0
        if replace_start is not None:
            replace_start = max(pd.Timestamp(replace_start).floor("D"), pd.Timestamp("2026-05-01"))
    part_paths = sorted(month_dir.glob("part_*.parquet"))
    if not part_paths:
        return 0, 0

    merged_path = month_dir / "merged.parquet"
    new_frames = [
        _normalize_signal_part_schema(pl.read_parquet(str(path)))
        for path in part_paths
        if path.stat().st_size >= 12
    ]
    if not new_frames:
        print(f"[SKIP] 无有效 part 文件: {month_dir}")
        return 0, 0

    new_df = (
        pl.concat(new_frames, how="vertical_relaxed", rechunk=True)
        .sort(SIGNAL_PART_KEY_COLS)
        .unique(subset=SIGNAL_PART_KEY_COLS, keep="last")
        .sort(SIGNAL_PART_KEY_COLS)
    )

    if protected_v2:
        new_df = new_df.filter(pl.col("time").dt.date() >= pl.lit(pd.Timestamp("2026-05-01").date()))
        if new_df.is_empty():
            return 0, 0

    normalized_replace_codes = sorted({
        str(code).strip().upper()
        for code in (replace_codes or set())
        if str(code).strip()
    })
    if normalized_replace_codes:
        unexpected_codes = new_df.filter(
            ~pl.col("htsc_code").str.to_uppercase().is_in(normalized_replace_codes)
        )
        if not unexpected_codes.is_empty():
            samples = unexpected_codes.select("htsc_code").unique().head(5).to_series().to_list()
            raise ValueError(
                "指定代码修复生成了范围外代码，拒绝合并以防覆盖错误: "
                f"{month_dir}，样例={samples}"
            )

    old_df = _read_existing_partition(str(merged_path))
    if old_df is not None:
        old_df = _normalize_signal_part_schema(old_df)
    if old_df is None:
        save_df = new_df
        print(f"[NEW] {month_dir} 新建 merged (新 {len(new_df)})")
    elif overwrite:
        if replace_start is not None and replace_end is not None:
            replace_start = pd.Timestamp(replace_start).floor("D")
            replace_end = pd.Timestamp(replace_end).floor("D")
            keep_old = (pl.col("time") < replace_start) | (pl.col("time") > replace_end)
            if normalized_replace_codes:
                # 指定代码修复只能替换这些代码，不能删除同日其他批次已写入的数据。
                keep_old = keep_old | ~pl.col("htsc_code").str.to_uppercase().is_in(
                    normalized_replace_codes
                )
            old_outside = old_df.filter(keep_old)
            save_df = (
                pl.concat([old_outside, new_df], how="vertical_relaxed")
                .sort(SIGNAL_PART_KEY_COLS)
                .unique(subset=SIGNAL_PART_KEY_COLS, keep="last")
                .sort(SIGNAL_PART_KEY_COLS)
            )
        else:
            save_df = new_df
        print(f"[REPLACE] {month_dir} 覆盖 merged (新={len(new_df)})")
    else:
        save_df = _merge_preserve_old_values(old_df, new_df)
        print(f"[MERGE] {month_dir} (旧 {len(old_df)} + 新 {len(new_df)} => {len(save_df)})")

    _write_parquet_atomic_with_retry(save_df, str(merged_path), compression="snappy")

    if not keep_parts:
        for path in part_paths:
            try:
                path.unlink()
            except OSError as exc:
                print(f"[WARN] 删除 part 文件失败: {path}，原因: {exc}")

    return len(part_paths), len(save_df)


def _signal_part_default_workers() -> int:
    cpu = os.cpu_count() or 4
    return max(1, min(4, cpu))


def _signal_part_compact_month_partition_task(
    month_dir: Path,
    keep_parts: bool,
    overwrite: bool = False,
    replace_start: pd.Timestamp | None = None,
    replace_end: pd.Timestamp | None = None,
    replace_codes: set[str] | None = None,
) -> tuple[Path, int, int]:
    parts, rows = _signal_part_compact_month_partition(
        month_dir,
        keep_parts=keep_parts,
        overwrite=overwrite,
        replace_start=replace_start,
        replace_end=replace_end,
        replace_codes=replace_codes,
    )
    return month_dir, parts, rows


def compact_signal_daily_parts(
    base_dir: str = r"D:\database\signal_daily",
    factor: str | None = None,
    year: int | None = None,
    month: int | None = None,
    keep_parts: bool = False,
    workers: int | None = None,
    overwrite: bool = False,
    replace_start: pd.Timestamp | None = None,
    replace_end: pd.Timestamp | None = None,
    replace_codes: set[str] | None = None,
) -> None:
    base_path = Path(base_dir)
    if not base_path.exists():
        raise FileNotFoundError(f"base_dir 不存在: {base_path}")

    target_month_dirs = _signal_part_resolve_target_month_dirs(
        base_dir=base_path,
        factor=factor,
        year=year,
        month=month,
    )
    if not target_month_dirs:
        print("没有找到需要处理的月份目录。")
        return

    worker_count = max(1, int(workers if workers is not None else _signal_part_default_workers()))
    print(f"待处理月份目录数: {len(target_month_dirs)}，workers={worker_count}")
    total_parts = 0
    touched_months = 0
    failed_months: list[tuple[Path, Exception]] = []

    if worker_count == 1 or len(target_month_dirs) <= 1:
        for month_dir in target_month_dirs:
            parts, _ = _signal_part_compact_month_partition(
                month_dir,
                keep_parts=keep_parts,
                overwrite=overwrite,
                replace_start=replace_start,
                replace_end=replace_end,
                replace_codes=replace_codes,
            )
            if parts > 0:
                touched_months += 1
                total_parts += parts
    else:
        with ThreadPoolExecutor(max_workers=worker_count) as executor:
            task_args = {
                month_dir: (
                    (month_dir, keep_parts, overwrite, replace_start, replace_end, replace_codes)
                    if overwrite
                    else (month_dir, keep_parts)
                )
                for month_dir in target_month_dirs
            }
            futures = {
                executor.submit(
                    _signal_part_compact_month_partition_task,
                    *task_args[month_dir],
                ): month_dir
                for month_dir in target_month_dirs
            }
            for future in as_completed(futures):
                month_dir = futures[future]
                try:
                    _, parts, _rows = future.result()
                except Exception as exc:
                    print(f"[ERROR] 处理失败: {month_dir}，原因: {exc}")
                    failed_months.append((month_dir, exc))
                    continue
                if parts > 0:
                    touched_months += 1
                    total_parts += parts

    if failed_months:
        failure_details = "；".join(f"{month_dir}: {exc}" for month_dir, exc in failed_months)
        raise RuntimeError(f"月度 part 合并失败，共 {len(failed_months)} 个目录：{failure_details}")

    print(f"处理完成: 命中月份 {touched_months}，合并 part 文件总数 {total_parts}")


# V2 波峰波谷是 label 专用的事后因子，单独写入 signal_daily_label，
# 不混入普通 signal_daily，也不输出人工锚点列。
if peak_valley_v2_label_factor_dfs and peak_valley_v2_label_name_map:
    _v2_label_start_date = (
        pd.Timestamp(peak_valley_v2_label_write_start).strftime("%Y-%m-%d")
        if peak_valley_v2_label_write_start is not None
        else START_DATE
    )
    save_factor_dfs_to_factor_partitioned_parquet(
        peak_valley_v2_label_factor_dfs,
        peak_valley_v2_label_name_map,
        PEAK_VALLEY_V2_LABEL_OUTPUT_BASE_DIR,
        _v2_label_start_date,
        END_DATE,
        factor_last_dt_map={},
        drop_null_factor_keys=set(peak_valley_v2_label_factor_dfs),
    )
    for _v2_label_factor_name in dict.fromkeys(peak_valley_v2_label_name_map.values()):
        compact_signal_daily_parts(
            base_dir=PEAK_VALLEY_V2_LABEL_OUTPUT_BASE_DIR,
            factor=_v2_label_factor_name,
            overwrite=True,
            replace_start=pd.Timestamp(_v2_label_start_date).floor("D"),
            replace_end=pd.Timestamp(END_DATE).floor("D"),
            replace_codes=set(_peak_valley_v2_manual_codes) or None,
        )
    _write_factor_identity_catalog(
        PEAK_VALLEY_V2_LABEL_OUTPUT_BASE_DIR,
        {"peak_valley_v2": peak_valley_v2_label_name_map},
    )
    print(
        f"[波峰波谷 V2 label] 已写入: {PEAK_VALLEY_V2_LABEL_OUTPUT_BASE_DIR}，"
        f"因子数={len(peak_valley_v2_label_name_map)}"
    )


def _finalize_factor_batch(
    *,
    base_dir: str,
    factor_dfs_dict: dict[str, pd.DataFrame],
    factor_name_map_dict: dict[str, str],
    target_date: pd.Timestamp,
    current_complete_date: pd.Timestamp | None = None,
    all_market_codes: set[str],
    ths_codes: set[str],
    ths_only_factor_keys: set[str],
    compact_func=None,
    watermark_writer=None,
    managed_factor_name_map: dict[str, str] | None = None,
    factor_last_date_loader=None,
    after_compaction=None,
) -> Path:
    target_dt = pd.Timestamp(target_date).floor("D")
    current_dt = (
        pd.Timestamp(current_complete_date).floor("D")
        if current_complete_date is not None
        else None
    )
    streamed_factor_keys = {
        str(value).strip()
        for value in globals().get("_STREAMED_FACTOR_KEYS", set())
        if str(value).strip()
    }
    # 中断前写出的 part 可能已让计划判为最新；仍须在正式验收前合并。
    # 只恢复当前受管字段的目标月份，子集任务不接管其他运行的分片。
    recovered_part_keys = set()
    if not SCOPED_RUN and managed_factor_name_map is not None:
        for value in managed_factor_name_map.values():
            factor_id = str(value).strip()
            if not factor_id:
                continue
            folder = (Path(base_dir) / f"factor={_sanitize_factor_dir_name(factor_id)}"
                      / f"year={target_dt.year}" / f"month={target_dt.month:02d}")
            if next(folder.glob("part_*.parquet"), None) is not None:
                recovered_part_keys.add(factor_id)
    current_factor_keys = streamed_factor_keys | {
        str(value).strip() for value in factor_name_map_dict.values() if str(value).strip()
    }
    streamed_factor_keys.update(recovered_part_keys)
    has_factor_updates = bool(factor_dfs_dict or factor_name_map_dict or streamed_factor_keys)
    if not has_factor_updates and managed_factor_name_map is None:
        if current_dt is not None and current_dt >= target_dt:
            path = _batch_watermark_path(base_dir)
            print(f"整批完成水位已覆盖行情终点，无需补写: {current_dt.date()}")
            return path
        path = _batch_watermark_path(base_dir)
        print("本次因子计划为空，保留现有整批完成水位。")
        return path
    elif has_factor_updates and factor_name_map_dict:
        summary = _validate_factor_frames_for_batch(
            factor_dfs_dict=factor_dfs_dict,
            factor_name_map_dict=factor_name_map_dict,
            target_date=target_date,
            all_market_codes=all_market_codes,
            ths_codes=ths_codes,
            ths_only_factor_keys=ths_only_factor_keys,
        )
    else:
        summary = {}

    selected_compact_func = compact_func or compact_signal_daily_parts
    selected_watermark_writer = watermark_writer or _write_batch_watermark_atomic
    if has_factor_updates:
        compact_factor_names = [
            str(value).strip() for value in factor_name_map_dict.values() if str(value).strip()
        ]
        # 流式 bundle 已从 factor_dfs 移除，但其 part 文件仍需在收尾阶段
        # 合并为 merged.parquet，供后续读取路径和前端使用。
        compact_factor_names.extend(
            str(value).strip()
            for value in streamed_factor_keys
            if str(value).strip()
        )
        for factor_name in dict.fromkeys(compact_factor_names):
            compact_kwargs: dict[str, object] = {
                "base_dir": base_dir,
                "factor": factor_name,
            }
            if factor_name in recovered_part_keys - current_factor_keys:
                compact_kwargs.update(year=int(target_dt.year), month=int(target_dt.month))
            planned_range = globals().get("PLANNED_FACTOR_TIME_RANGES", {}).get(factor_name)
            if factor_name == V2_PEAK_VALLEY_SIGNAL_FACTOR_ID and planned_range and not REPAIR_MODE:
                compact_kwargs.update(
                    overwrite=True,
                    replace_start=pd.Timestamp(planned_range[0]).floor("D"),
                    replace_end=pd.Timestamp(planned_range[1]).floor("D"),
                )
                if globals().get("PRODUCTION_SCOPE"):
                    compact_kwargs["replace_codes"] = set(PRODUCTION_SCOPE["stock_codes"])
            elif REPAIR_MODE:
                compact_kwargs.update(
                    overwrite=True,
                    replace_start=pd.Timestamp(REPAIR_START_DATE).floor("D"),
                    replace_end=pd.Timestamp(REPAIR_END_DATE).floor("D"),
                    replace_codes={
                        str(code).strip().upper()
                        for code in (TARGET_CODES or [])
                        if str(code).strip()
                    } or None,
                )
                repair_start = pd.Timestamp(REPAIR_START_DATE).floor("D")
                repair_end = pd.Timestamp(REPAIR_END_DATE).floor("D")
                if repair_start.to_period("M") == repair_end.to_period("M"):
                    compact_kwargs.update(
                        year=int(repair_start.year),
                        month=int(repair_start.month),
                    )
            selected_compact_func(**compact_kwargs)

    if after_compaction is not None:
        after_compaction()

    if SCOPED_RUN:
        path = _batch_watermark_path(base_dir)
        print(f"定向/子集运行不改写整批完成水位: {path}")
        return path

    complete_date = target_dt
    if managed_factor_name_map is not None:
        managed_ids = {
            str(eng_name).strip()
            for eng_name in managed_factor_name_map.values()
            if str(eng_name).strip()
        }
        if not managed_ids:
            path = _batch_watermark_path(base_dir)
            print("整批水位保持不变：受管因子目录为空。")
            return path
        selected_last_date_loader = factor_last_date_loader or _load_factor_last_date_map
        persisted_last_dates = selected_last_date_loader(base_dir)
        normalized_last_dates = {
            _sanitize_factor_dir_name(name): pd.Timestamp(last_dt).floor("D")
            for name, last_dt in persisted_last_dates.items()
            if last_dt is not None and not pd.isna(last_dt)
        }
        missing_factor_names = [
            factor_id
            for factor_id in managed_ids
            if _sanitize_factor_dir_name(factor_id) not in normalized_last_dates
        ]
        if missing_factor_names:
            path = _batch_watermark_path(base_dir)
            preview = "、".join(missing_factor_names[:5])
            suffix = "..." if len(missing_factor_names) > 5 else ""
            print(
                f"整批水位保持不变：{len(missing_factor_names)} 个受管因子尚无落盘日期"
                f"（{preview}{suffix}）"
            )
            return path

        complete_date = min(
            target_dt,
            min(
                normalized_last_dates[_sanitize_factor_dir_name(ch_name)]
                for ch_name in managed_ids
            ),
        )
        managed_keys = list(managed_ids)
        summary = {
            "factor_count": len(managed_ids),
            "all_market_factor_count": sum(
                factor_key not in ths_only_factor_keys
                for factor_key in managed_keys
            ),
            "ths_factor_count": sum(
                factor_key in ths_only_factor_keys
                for factor_key in managed_keys
            ),
        }

    payload: dict[str, object] = {
        "status": "complete",
        "last_complete_date": complete_date.strftime("%Y-%m-%d"),
        "completed_at": datetime.now().isoformat(timespec="seconds"),
        **summary,
    }
    path = selected_watermark_writer(base_dir, payload)
    print(f"整批因子日期水位已处理: {path} -> {payload['last_complete_date']}（正式发布还需覆盖验收）")
    return path


# 股票短周期动量与 THS 板块动量分目录落盘。必须先完成这两项，
# 才能发布整批完成水位并触发模型有效性账本更新。
from 生成5日动量因子 import OUTPUT_DIR as STOCK_MOMENTUM_5D_OUTPUT_DIR
from 生成5日动量因子 import rebuild_factor as rebuild_stock_momentum_5d
from 生成20日动量因子 import OUTPUT_DIR as STOCK_MOMENTUM_20D_OUTPUT_DIR
from 生成20日动量因子 import rebuild_factor as rebuild_stock_momentum_20d


def _stock_momentum_rebuild_start(
    output_dir: Path,
    end_date: str,
) -> str | None:
    month_files: list[tuple[int, int, Path]] = []
    for path in output_dir.glob("year=*/month=*/merged.parquet"):
        try:
            year = int(path.parent.parent.name.split("=", 1)[1])
            month = int(path.parent.name.split("=", 1)[1])
        except (IndexError, ValueError):
            continue
        month_files.append((year, month, path))
    if not month_files:
        return "2010-01-01"
    latest_path = max(month_files)[2]
    latest_frame = pd.read_parquet(latest_path, columns=["time"])
    latest_date = pd.to_datetime(latest_frame["time"], errors="coerce").max()
    if pd.isna(latest_date):
        return "2010-01-01"
    latest_date = pd.Timestamp(latest_date).floor("D")
    if latest_date >= pd.Timestamp(end_date).floor("D"):
        return None
    month_start = latest_date.to_period("M").start_time
    return max(month_start, pd.Timestamp(START_DATE)).strftime("%Y-%m-%d")


def _run_stock_momentum_updates(
    *, builders, explicit_bundles, target_factors, target_codes, stock_codes,
    repair_start, default_start, end_date, incremental_start,
    production_codes=None,
) -> set[str]:
    """后处理服从因子/代码/日期范围；不得因子集运行扩展成全市场重建。"""
    aliases = {"股票5日动量": "stock_momentum_5d", "股票20日动量": "stock_momentum_20d"}
    if target_factors is not None:
        requested = {aliases.get(str(item).strip(), str(item).strip()) for item in target_factors}
        selected = set(builders) & requested
    elif explicit_bundles is None or "stock_short_momentum" in explicit_bundles:
        selected = set(builders)
    else:
        selected = set()
    codes = None
    if target_codes is not None:
        codes = sorted({str(code).strip().upper() for code in target_codes} & set(stock_codes))
        if not codes:
            return set()
    elif production_codes is not None:
        codes = sorted(set(production_codes) & set(stock_codes))
        if not codes:
            return set()
    rebuilt = set()
    for factor_id in sorted(selected):
        output_dir, builder = builders[factor_id]
        # 定向日期修复必须重算已存在记录；代码子集不能用全市场最大日期掩盖缺口。
        start = repair_start or (default_start if target_codes is not None else incremental_start(output_dir, end_date))
        if start is None:
            continue
        kwargs = dict(start_date=start, end_date=end_date)
        if codes is not None:
            kwargs["target_codes"] = codes
        builder(**kwargs)
        rebuilt.add(factor_id)
    return rebuilt


_rebuilt_stock_momentum_factor_ids = _run_stock_momentum_updates(
    builders={
        "stock_momentum_5d": (STOCK_MOMENTUM_5D_OUTPUT_DIR, rebuild_stock_momentum_5d),
        "stock_momentum_20d": (STOCK_MOMENTUM_20D_OUTPUT_DIR, rebuild_stock_momentum_20d),
    },
    explicit_bundles=_env_selected_bundles,
    target_factors=TARGET_FACTORS,
    target_codes=TARGET_CODES,
    stock_codes=_stock_source_code_set,
    repair_start=REPAIR_START_DATE if REPAIR_MODE else None,
    default_start=START_DATE,
    end_date=END_DATE,
    incremental_start=_stock_momentum_rebuild_start,
    production_codes=PRODUCTION_SCOPE["stock_codes"] if PRODUCTION_SCOPE else None,
)


# 保存、校验和增量 part 合并全部成功后，最后更新整批完成水位。
_managed_factor_name_map = {
    str(ch_name): str(eng_name)
    for bundle_name in SELECTED_BUNDLES
    for ch_name, eng_name in bundle_factor_catalog.get(bundle_name, {}).items()
    if str(eng_name).strip() not in RETIRED_FACTOR_IDS
}
_managed_factor_name_map.update(
    {
        "股票5日动量": "stock_momentum_5d",
        "股票20日动量": "stock_momentum_20d",
    }
)
_managed_factor_name_map.update(EXTERNAL_MANAGED_FACTOR_NAME_MAP)
if PRODUCTION_SCOPE:
    _managed_factor_name_map = {name: key for name, key in _managed_factor_name_map.items()
                                if key in _production_factor_ids}
bundle_factor_catalog["stock_short_momentum"] = {
    "股票5日动量": "stock_momentum_5d",
    "股票20日动量": "stock_momentum_20d",
}
bundle_factor_catalog["external_daily"] = dict(EXTERNAL_MANAGED_FACTOR_NAME_MAP)
_factor_identity_catalog_path = _write_factor_identity_catalog(
    OUTPUT_BASE_DIR,
    bundle_factor_catalog,
    retired_factor_ids=RETIRED_FACTOR_IDS,
)
print(f"因子身份目录已更新: {_factor_identity_catalog_path}")
try:
    with open(_factor_identity_catalog_path, "r", encoding="utf-8") as _identity_stream:
        _factor_identity_payload = json.load(_identity_stream)
except (OSError, ValueError) as _identity_exc:
    raise RuntimeError(f"因子身份目录无法读取: {_identity_exc}") from _identity_exc
_factor_manifest_ids = {
    str(factor_id).strip()
    for factor_id in _factor_identity_payload.get("factor_aliases", {})
    if str(factor_id).strip() and str(factor_id).strip() not in RETIRED_FACTOR_IDS
}
if PRODUCTION_SCOPE:
    _factor_manifest_ids &= _production_factor_ids
if not _factor_manifest_ids:
    raise RuntimeError("因子身份目录没有可用受管因子，拒绝更新全量缓存清单")
_updated_factor_ids = {
    str(factor_id).strip()
    for factor_id in factor_dfs
    if str(factor_id).strip()
}
_updated_factor_ids.update(
    str(factor_id).strip()
    for factor_id in globals().get("_STREAMED_FACTOR_KEYS", set())
    if str(factor_id).strip()
)
_updated_factor_ids.update(_rebuilt_stock_momentum_factor_ids)


def _publish_planned_sell_no_volume():
    write_range = PLANNED_FACTOR_TIME_RANGES.get(sell_no_volume.FACTOR_ID)
    if write_range is None:
        return
    # 三个组件可能仍在本轮 part 中。合并成功后读取，再进行整批水位验收。
    added = sell_no_volume.publish_range(
        OUTPUT_BASE_DIR, BASE_PATH, ADJ_SEGMENTS_PATH, *write_range,
        approved=PRODUCTION_SCOPE["stock_codes"] if PRODUCTION_SCOPE else _stock_source_code_set,
        target_codes=TARGET_CODES or (PRODUCTION_SCOPE["stock_codes"] if PRODUCTION_SCOPE else None),
    )
    if added:
        _updated_factor_ids.add(sell_no_volume.FACTOR_ID)
    print(f"[派生完成] {sell_no_volume.LABEL}，新增 {added} 个股票交易日主键")


def _publish_planned_stock_industry_divergence():
    write_range = PLANNED_FACTOR_TIME_RANGES.get(stock_industry_divergence.FACTOR_ID)
    if write_range is None:
        return
    added = stock_industry_divergence.publish_range(
        Path(FACTOR_LIBRARY_BASE_DIR).parent,
        stock_industry_divergence.MEMBERS,
        *write_range,
        Path(FACTOR_LIBRARY_BASE_DIR),
        target_codes=TARGET_CODES or (PRODUCTION_SCOPE["stock_codes"] if PRODUCTION_SCOPE else None),
    )
    if added:
        _updated_factor_ids.add(stock_industry_divergence.FACTOR_ID)
    print(
        f"[派生完成] {stock_industry_divergence.LABEL}，新增 {added} 个股票交易日主键"
    )


def _publish_planned_stock_industry_independent_rise():
    planned = {
        factor_id: PLANNED_FACTOR_TIME_RANGES[factor_id]
        for factor_id in stock_industry_independent_rise.FACTOR_IDS
        if factor_id in PLANNED_FACTOR_TIME_RANGES
    }
    if not planned:
        return
    codes = TARGET_CODES or (PRODUCTION_SCOPE["stock_codes"] if PRODUCTION_SCOPE else _stock_source_code_set)
    added = stock_industry_independent_rise.publish_range(
        Path(FACTOR_LIBRARY_BASE_DIR).parent,
        Path(FACTOR_LIBRARY_BASE_DIR),
        planned,
        codes,
    )
    _updated_factor_ids.update(planned)
    print(f"[派生完成] 个股行业独立上涨参数组，新增行数={added}")


_finalize_memory_factor_name_map = {
    ch_name: eng_name
    for ch_name, eng_name in factor_name_map.items()
    if str(eng_name).strip() in factor_dfs
}
_finalize_factor_batch(
    base_dir=OUTPUT_BASE_DIR,
    factor_dfs_dict=factor_dfs,
    # 流式写入的因子已落在 part 文件中，不再参与内存矩阵校验；
    # managed_factor_name_map 仍会负责它们的分区压缩和完整水位校验。
    factor_name_map_dict=_finalize_memory_factor_name_map,
    target_date=pd.Timestamp(END_DATE),
    current_complete_date=BATCH_COMPLETE_DATE,
    all_market_codes=set(_source_code_set),
    ths_codes=set(_sector_source_code_set),
    ths_only_factor_keys=SECTOR_OUTPUT_FACTOR_KEYS,
    managed_factor_name_map=_managed_factor_name_map,
    watermark_writer=_stage_batch_watermark,
    after_compaction=lambda: (
        _publish_planned_sell_no_volume(),
        _publish_planned_stock_industry_divergence(),
        _publish_planned_stock_industry_independent_rise(),
    ),
)
_factor_cache_manifest_path = Path(OUTPUT_BASE_DIR) / "_state" / "factor_cache_manifest.json"
if SCOPED_RUN:
    # 历史日期、指定因子或指定代码运行不代表全量水位，不能把全局
    # asof_date 倒退，也不能在每个代码批次重复扫描最近覆盖。
    discard_pending_sector_aggregate_state()
    print(f"定向/子集运行不改写全局因子热缓存清单: {_factor_cache_manifest_path}")
else:
    _factor_cache_manifest_path = update_factor_cache_manifest(
        factor_base_dir=OUTPUT_BASE_DIR,
        target_date=pd.Timestamp(END_DATE),
        factor_ids=_factor_manifest_ids,
        state_dir=Path(OUTPUT_BASE_DIR) / "_state",
        retired_factor_ids=RETIRED_FACTOR_IDS,
        updated_factor_ids=_updated_factor_ids,
        production_scope=PRODUCTION_SCOPE,
        rotate_snapshots=True,
    )
    print(f"因子热缓存清单已更新: {_factor_cache_manifest_path}")

# 板块聚合状态只在整批因子清单 complete 后提交；否则丢弃本次进程内
# 暂存，避免失败运行把未验收的中间结果发布成 latest。提交后再次刷新清单，
# 让板块状态的 status 和当日快照与实际文件一致。
try:
    _factor_cache_manifest_payload = (
        json.loads(_factor_cache_manifest_path.read_text(encoding="utf-8"))
        if not SCOPED_RUN
        else {}
    )
except (OSError, ValueError) as _manifest_exc:
    discard_pending_sector_aggregate_state()
    raise RuntimeError(f"因子热缓存清单无法读取，拒绝提交板块聚合状态: {_manifest_exc}") from _manifest_exc

if SCOPED_RUN:
    print("定向/子集运行跳过板块聚合状态提交和快照轮转。")
elif str(_factor_cache_manifest_payload.get("status", "")).strip().lower() == "complete":
    from 筹码日更增量 import commit_canonical_chip_state
    commit_canonical_chip_state(globals().get("_pending_canonical_chip_state"))
    commit_sector_aggregate_state()
    for _hold_key, _hold_cache in _total_buy_hold_caches.items():
        if _hold_cache.pending:
            _hold_provenance = factor_prefix_provenance(OUTPUT_BASE_DIR,
                _total_buy_hold_dependencies[_hold_key], END_DATE,
                _hold_cache.provenance.get("input_prefixes"))
            _hold_cache.commit(END_DATE, batch_complete=True,
                provenance={"input_prefixes": _hold_provenance,
                            "formula_version": "canonical_close_v6_real_bar_axis_20261118"})
    for _tdx_key, _tdx_cache in _tdx_state_caches.items():
        if _tdx_cache.pending:
            _tdx_provenance = factor_prefix_provenance(OUTPUT_BASE_DIR,
                _tdx_state_dependencies[_tdx_key], END_DATE,
                _tdx_cache.provenance.get("input_prefixes"))
            _tdx_cache.commit(END_DATE, batch_complete=True,
                provenance={"input_prefixes": _tdx_provenance,
                            "formula_version": "canonical_close_v6_real_bar_axis_20261118"})
    if _daily_checkpoint_source_contract and not SCOPED_RUN:
        _gate,_source,_source_options=_daily_checkpoint_source_contract
        _checkpoint_codes=set().union(*(set(cache.rows)|set(cache.pending)
            for stores in [*_daily_checkpoint_caches.values(),*_financial_event_caches.values()]
            for cache in stores.values()))
        commit_independent_input_contract(_daily_checkpoint_gate,_gate,_source,**_source_options,
            target_date=END_DATE,codes=_checkpoint_codes)
    for _stores in _daily_checkpoint_caches.values():
        for _cache in _stores.values():
            if _cache.pending:
                _cache.commit(END_DATE,batch_complete=True,scoped_run=SCOPED_RUN,
                    provenance={"input_mode":"adjusted_real_bars","verified_by":"three_day_full_value_comparison"})
    for _stores in _financial_event_caches.values():
        for _cache in _stores.values():
            if _cache.pending:
                _cache.commit(END_DATE,batch_complete=True,scoped_run=SCOPED_RUN,
                    provenance={"input_mode":"per_factor_per_security_quarter_event_digest",
                                "unchanged_input":"reuse_verified_event_values","changed_input":"recompute_changed_security_only"})
    _factor_cache_manifest_path = update_factor_cache_manifest(
        factor_base_dir=OUTPUT_BASE_DIR,
        target_date=pd.Timestamp(END_DATE),
        factor_ids=_factor_manifest_ids,
        state_dir=Path(OUTPUT_BASE_DIR) / "_state",
        retired_factor_ids=RETIRED_FACTOR_IDS,
        updated_factor_ids=_updated_factor_ids,
            production_scope=PRODUCTION_SCOPE,
        rotate_snapshots=True,
    )
    print(f"板块聚合状态已提交，热缓存清单已刷新: {_factor_cache_manifest_path}")
    _commit_staged_batch_watermark(
        OUTPUT_BASE_DIR,
        json.loads(_factor_cache_manifest_path.read_text(encoding="utf-8")),
    )
    clear_completed_factor_resume_journals()
    _seed_module = sys.modules.get("_zxw_after_close_realtime_core")
    if _seed_module is not None:
        for _seed_day in globals().get("_aligned_close_bundles", {}):
            try:
                _seed_module.complete_close_preopen_seed(_seed_day, _seed_module.factor_state_db_path())
            except Exception as _seed_exc:
                # 仅种子留存维护失败；正式因子和缓存此前已经提交。
                print(f"[SEED_RETENTION_DEFERRED] {_seed_day}: {_seed_exc}", flush=True)
else:
    discard_pending_sector_aggregate_state()
    raise RuntimeError("因子热缓存清单 incomplete；保留原完成水位，停止快照轮转和模型更新。")


_style_monitor_backtrader_root = Path(__file__).resolve().parents[1] / "backtrader"
if str(_style_monitor_backtrader_root) not in sys.path:
    sys.path.append(str(_style_monitor_backtrader_root))
from models.style_portfolio_monitor.generator_hook import run_after_factor_generation


if REPAIR_MODE:
    print("定向修复跳过风格回测账本 hook；因子数据审计通过后再由正常全链路更新。")
else:
    run_after_factor_generation(
        signal_base_dir=OUTPUT_BASE_DIR,
        market_base_dir=BASE_PATH,
        through_date=END_DATE,
    )
