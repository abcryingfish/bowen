from __future__ import annotations

import importlib
import json
import sys
from pathlib import Path
from typing import Any, Callable

import pandas as pd

from settings import run_zxw_backtest

from models.zxw_factor_check_common.init_alloc import compute_backscan_initial_weights
from models.configurable_signal_rules.data import normalize_rules
from models.zxw_factor_check_common.run_naming import build_full_run_name, strip_run_name_date_prefix
from models.zxw_factor_check_common.signal_data import (
    merge_strong_buy_signal,
    merge_strong_sell_signal,
    template_from_frontend,
)
from models.zxw_factor_check_profit_threshold_dual_assumption_legacy.strategy_params import default_strategy_params
from models.zxw_factor_check_profit_threshold_dual_assumption_legacy.dual_assumption_strategy import DEFAULT_DAILY_MOVE_LIMIT
from models.zxw_factor_check_profit_threshold_dual_assumption_legacy.profit_threshold_strategy import (
    DEFAULT_FULL_PROFIT_MULTIPLIER,
    DEFAULT_HALF_PROFIT_MULTIPLIER,
    FactorCheckProfitThresholdDualAssumptionZxwStrategy,
)

ProgressCallback = Callable[[str, int, str], None]

_zxw_mod: Any | None = None

INIT_LOOKBACK_CALENDAR_DAYS = 1100
INIT_PER_STOCK_CAP = 0.02


LEGACY_FACTOR_ALIASES = {
    "五日内六级（去掉集中总）": "tdx_five_day_level6_no_concentration",
    "卖出因子（1.5-120）": "sell_factor_1_5_120",
}


def _resolve_legacy_factor_names(rules: Any) -> Any:
    if not isinstance(rules, list):
        return rules
    return [dict(item, factor=LEGACY_FACTOR_ALIASES.get(str(item.get("factor", "")), item.get("factor")))
            if isinstance(item, dict) else item for item in rules]


def _load_zxw() -> Any:
    global _zxw_mod
    if _zxw_mod is not None:
        return _zxw_mod
    bt_dir = str(Path(__file__).resolve().parents[2])
    if bt_dir not in sys.path:
        sys.path.append(bt_dir)
    _zxw_mod = importlib.import_module("models.zxw_data_pipeline.zxw_view_results_full")
    return _zxw_mod


def run(
    *,
    codes: list[str],
    start_date: str,
    end_date: str,
    run_name: str,
    frontend_buy_rules: Any,
    frontend_sell_rules: Any,
    frontend_buy_operator: str,
    frontend_sell_operator: str,
    progress: ProgressCallback | None,
    strategy_param_overrides: dict[str, Any] | None = None,
    run_name_user_base: str | None = None,
    initial_weights_override: dict[str, float] | None = None,
) -> dict[str, Any]:
    """因子检验（双假设 + 卖出阈值）：150% 半仓锁买，200% 清仓解锁。"""
    del strategy_param_overrides

    def p(stage: str, value: int, message: str) -> None:
        if progress:
            progress(stage, value, message)

    frontend_buy_rules = _resolve_legacy_factor_names(frontend_buy_rules)
    frontend_sell_rules = _resolve_legacy_factor_names(frontend_sell_rules)
    buy_template = template_from_frontend(frontend_buy_rules)
    if not buy_template:
        raise ValueError("因子检验模型请至少配置一个买入因子")
    sell_template = normalize_rules(frontend_sell_rules, "sell")
    if not sell_template:
        raise ValueError("因子检验模型请至少配置一个卖出因子")

    user_base = str(run_name_user_base or "").strip() or strip_run_name_date_prefix(
        run_name, start_date, end_date
    ) or "ZXW因子检验双假设卖出阈值"
    user_base += "_旧版20260617"
    effective_run_name = build_full_run_name(
        start_date=start_date,
        end_date=end_date,
        user_base=user_base,
        buy_rules=buy_template,
        sell_rules=sell_template,
    )

    strat_params = default_strategy_params()

    p("读取行情与信号", 25, "加载宽表（去前视）并合并前端买入/卖出因子")
    zxw = _load_zxw()
    bt_df, actual_codes = zxw.build_zxw_rule_bt_dataframe_for_range(
        codes,
        start_date,
        end_date,
        init_lookback_calendar_days=INIT_LOOKBACK_CALENDAR_DAYS,
        enable_future_halving_mask=False,
    )
    if bt_df.empty or not actual_codes:
        raise ValueError("目标标的和日期范围内没有有效回测数据")

    p("合并买卖信号", 30, "合并前端选择的买卖因子")
    bt_df = merge_strong_buy_signal(bt_df, frontend_buy_rules, frontend_buy_operator)
    bt_df = merge_strong_sell_signal(bt_df, frontend_sell_rules, frontend_sell_operator)

    p("回溯初始持仓", 35, "按模型既有规则确定初始持仓")
    init_w = compute_backscan_initial_weights(
        bt_df,
        actual_codes,
        start_date,
        max_stocks=50,
        per_stock_cap=INIT_PER_STOCK_CAP,
        total_cap=1.0,
    )

    if initial_weights_override is not None:
        import math
        init_w = {str(k).strip().upper(): float(v) for k, v in initial_weights_override.items()}
        if (not set(init_w).issubset(actual_codes) or len(init_w) > 50
                or any(not math.isfinite(v) or not 0 < v <= INIT_PER_STOCK_CAP for v in init_w.values())
                or sum(init_w.values()) > 1.0 + 1e-9):
            raise ValueError("旧版初始权重须来自有效股票池、最多50只、单股不超过2%、总和不超过100%")

    start_ts = pd.Timestamp(start_date).normalize()
    clip_df = bt_df[(bt_df["time"] >= start_ts) & (bt_df["time"] < pd.Timestamp(end_date))].copy()
    if clip_df.empty:
        raise ValueError("裁剪到回测起点后宽表为空")

    strategy_kwargs = strat_params.to_strategy_kwargs(
        backtest_start=start_date,
        initial_target_weight_by_code=init_w,
    )
    strategy_kwargs["daily_move_limit"] = DEFAULT_DAILY_MOVE_LIMIT
    strategy_kwargs["half_profit_multiplier"] = DEFAULT_HALF_PROFIT_MULTIPLIER
    strategy_kwargs["full_profit_multiplier"] = DEFAULT_FULL_PROFIT_MULTIPLIER

    p("运行回测", 40, "Backtrader 执行 FactorCheckProfitThresholdDualAssumptionZxwStrategy")
    result = run_zxw_backtest(
        progress=progress,
        target_codes=actual_codes,
        df_multi=clip_df,
        strategy_cls=FactorCheckProfitThresholdDualAssumptionZxwStrategy,
        benchmark_cls=zxw.BuyAndHoldBenchmarkStrategy,
        strategy_kwargs=strategy_kwargs,
        backtest_start=start_date,
        backtest_end=end_date,
        backtest_end_inclusive=False,
        verbose=False,
        write_frontend_curves=True,
        run_name=effective_run_name,
        create_cerebro_fn=zxw.create_cerebro,
    )

    buy_rules_payload = [{"factor": r.factor, "threshold": r.threshold} for r in buy_template]
    sell_rules_payload = [{"factor": r.factor, "threshold": r.threshold} for r in sell_template]
    config_payload: dict[str, Any] = {
        "adopt_model": "zxw_factor_check_profit_threshold_dual_assumption_legacy",
        "rules_version": "legacy_20260617_from_git_97ccb89b",
        "source_commit": "97ccb89b",
        "data_version_note": "历史规则读取当前本地数据；不是2026-06-17数据快照",
        "initial_weights_source": "explicit_historical_weights" if initial_weights_override is not None else "backscan_current_data",
        "frontend_sell_signal_effective": True,
        "codes": codes,
        "actual_codes": actual_codes,
        "start_date": start_date,
        "end_date": end_date,
        "run_name": effective_run_name,
        "run_name_user_base": user_base,
        "backtest_engine": "models/zxw_factor_check_profit_threshold_dual_assumption_legacy + zxw_data_pipeline 宽表",
        "strategy_class": "FactorCheckProfitThresholdDualAssumptionZxwStrategy",
        "enable_future_halving_mask": False,
        "daily_move_limit": DEFAULT_DAILY_MOVE_LIMIT,
        "init_lookback_calendar_days": INIT_LOOKBACK_CALENDAR_DAYS,
        "init_per_stock_cap": INIT_PER_STOCK_CAP,
        "initial_target_weight_by_code": init_w,
        "strategy_params": {
            "max_weight": strat_params.max_weight,
            "cash_ratio_gate": strat_params.cash_ratio_gate,
            "daily_move_limit": DEFAULT_DAILY_MOVE_LIMIT,
            "half_profit_multiplier": DEFAULT_HALF_PROFIT_MULTIPLIER,
            "full_profit_multiplier": DEFAULT_FULL_PROFIT_MULTIPLIER,
        },
        "frontend_rules_ignored": False,
        "frontend_buy_rules": buy_rules_payload,
        "frontend_sell_rules": sell_rules_payload,
        "frontend_buy_operator": frontend_buy_operator,
        "frontend_sell_operator": frontend_sell_operator,
        "exhaustive_traversal": False,
    }
    summary_payload = result.get("summary_payload", {})
    if isinstance(summary_payload, dict):
        summary_payload.update(
            {
                "回测标的": actual_codes,
                "买入组合逻辑": f"ZXW_FACTOR_CHECK_BUY ({frontend_buy_operator})",
                "卖出组合逻辑": f"ZXW_FACTOR_CHECK_SELL ({frontend_sell_operator})",
                "因子锁定说明": "去前视（无 block_halving_future_buy）；"
                f"单日 |收盘/昨收-1|>{DEFAULT_DAILY_MOVE_LIMIT:.1%} 时该标的当天不可买卖；"
                f"收盘价>持仓均价×{DEFAULT_FULL_PROFIT_MULTIPLIER:.0f} 时清仓并解除买入锁定；"
                f"持仓均价×{DEFAULT_HALF_PROFIT_MULTIPLIER:.1f}<收盘价<持仓均价×{DEFAULT_FULL_PROFIT_MULTIPLIER:.0f} 时仅半仓卖出一次，未清仓前禁止再买；"
                "强买=前端买入因子尽量买到2%；强卖=前端卖出因子≥1 无条件清仓；"
                "卖完且强买处理完后现金仍≥10%则等额补仓（可突破2%），无持仓则保持空仓；无参数穷举。",
                "回测配置": config_payload,
            }
        )
        summary_path = (
            result.get("saved_paths", {}).get("summary")
            if isinstance(result.get("saved_paths"), dict)
            else ""
        )
        if summary_path:
            Path(summary_path).write_text(
                json.dumps(summary_payload, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )

    p("保存结果", 95, "整理回测输出")
    return {
        "run_tag": result.get("run_tag"),
        "summary": summary_payload,
        "saved_paths": result.get("saved_paths", {}),
        "curve_info": result.get("curve_info", {}),
        "config": config_payload,
    }
