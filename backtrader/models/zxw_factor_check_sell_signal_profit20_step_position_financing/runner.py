from __future__ import annotations

import importlib
import json
import sys
from pathlib import Path
from typing import Any, Callable

import pandas as pd

from settings import run_zxw_backtest

from models.zxw_factor_check_common.init_alloc import compute_backscan_initial_weights
from models.configurable_signal_rules.data import factor_rule_to_payload, normalize_rules
from models.zxw_factor_check_common.run_naming import build_full_run_name, strip_run_name_date_prefix
from models.zxw_factor_check_common.signal_data import (
    merge_strong_buy_signal,
    merge_strong_sell_signal,
    template_from_frontend,
)
from models.zxw_factor_check_sell_signal_profit20_step_position_financing.strategy_params import default_strategy_params
from models.zxw_factor_check_sell_signal_profit20_step_position_financing.daily_move_guard import DEFAULT_DAILY_MOVE_LIMIT
from models.zxw_factor_check_sell_signal_profit20_step_position_financing.ep_allocation import load_ep_schedule
from models.zxw_factor_check_sell_signal_profit20_step_position_financing.financing_broker import (
    DEFAULT_ANNUAL_INTEREST_RATE,
    DEFAULT_MAX_GROSS_LEVERAGE,
    create_financing_cerebro,
)
from models.zxw_factor_check_sell_signal_profit20_step_position_financing.profit_threshold_strategy import (
    DEFAULT_MIN_SELL_PROFIT_MULTIPLIER,
    DEFAULT_FULL_PROFIT_MULTIPLIER,
    DEFAULT_HALF_PROFIT_MULTIPLIER,
    FactorCheckSellSignalProfit20StepPositionFinancingZxwStrategy,
)

ProgressCallback = Callable[[str, int, str], None]

_zxw_mod: Any | None = None

INIT_LOOKBACK_CALENDAR_DAYS = 1100
INIT_PER_STOCK_CAP = 0.02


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
) -> dict[str, Any]:
    """全市场E/P原刻度2个百分点调仓，保留个股阶梯卖出；融资年利率6%。"""
    del strategy_param_overrides

    def p(stage: str, value: int, message: str) -> None:
        if progress:
            progress(stage, value, message)

    buy_template = template_from_frontend(frontend_buy_rules)
    if not buy_template:
        raise ValueError("因子检验模型请至少配置一个买入因子")
    sell_template = normalize_rules(frontend_sell_rules, "sell")
    if not sell_template:
        raise ValueError("因子检验模型请至少配置一个卖出因子")

    user_base = str(run_name_user_base or "").strip() or strip_run_name_date_prefix(
        run_name, start_date, end_date
    ) or "ZXW组合规则(20%盈利门槛+卖出信号阶梯减仓+可融)"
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

    start_ts = pd.Timestamp(start_date).normalize()
    clip_df = bt_df[(bt_df["time"] >= start_ts) & (bt_df["time"] < pd.Timestamp(end_date).normalize())].copy()
    if clip_df.empty:
        raise ValueError("裁剪到回测起点后宽表为空")
    p("读取E/P仓位", 38, "全市场沪深A股聚合E/P，原刻度每2个百分点取整，当天收盘执行")
    ep_schedule, ep_metadata = load_ep_schedule(clip_df["time"].unique())
    ep_metadata.update({
        "rule_version": "ep_linear_grid2_close_v1",
        "increase_allocation": "market_value_proportional_existing_unlocked_including_planned_seed_positions",
        "increase_may_exceed_single_stock_2pct": True,
        "reduction_allocation": "market_value_proportional_all_holdings",
        "portfolio_reduction_overrides_profit20_and_sell_signal": True,
        "portfolio_reduction_creates_buy_lock": False,
        "signal_tier_bookkeeping": "scale_base_and_sold_by_actual_remaining_position_ratio",
        "credit_breach_action": "proportional_reduce_to_ep_target_retry_if_untradeable",
        "rebalance_triggers": "grid_change_or_original_scale_drift_ge_0.02_or_credit_breach_or_unfilled_retry",
        "rounding": "buys_floor_sells_ceil_whole_shares",
        "execution_assumption": "最终当日收盘E/P决定并按同一收盘价模拟成交；理想化CoC，非可保证的实盘成交",
        "terminal_orders": "末根bar之后无撮合机会的订单保持未成交，不虚构借款或成交",
    })

    strategy_kwargs = strat_params.to_strategy_kwargs(
        backtest_start=start_date,
        initial_target_weight_by_code=init_w,
    )
    strategy_kwargs["daily_move_limit"] = DEFAULT_DAILY_MOVE_LIMIT
    strategy_kwargs["min_sell_profit_multiplier"] = DEFAULT_MIN_SELL_PROFIT_MULTIPLIER
    strategy_kwargs["half_profit_multiplier"] = DEFAULT_HALF_PROFIT_MULTIPLIER
    strategy_kwargs["full_profit_multiplier"] = DEFAULT_FULL_PROFIT_MULTIPLIER
    strategy_kwargs["ep_enabled"] = True
    strategy_kwargs["ep_schedule"] = ep_schedule.to_dict("records")

    p("运行回测", 40, "执行E/P组合调仓及个股阶梯规则，按净资产及6%实际融资成本记账")
    result = run_zxw_backtest(
        progress=progress,
        target_codes=actual_codes,
        df_multi=clip_df,
        strategy_cls=FactorCheckSellSignalProfit20StepPositionFinancingZxwStrategy,
        benchmark_cls=zxw.BuyAndHoldBenchmarkStrategy,
        strategy_kwargs=strategy_kwargs,
        backtest_start=start_date,
        backtest_end=end_date,
        backtest_end_inclusive=False,
        verbose=False,
        write_frontend_curves=True,
        run_name=effective_run_name,
        create_cerebro_fn=create_financing_cerebro,
    )

    broker = result["cerebro"].broker
    financing_frame = pd.DataFrame(broker.financing_log)
    summary_file = Path(result["saved_paths"]["summary"])
    financing_path = Path(result["saved_paths"]["order_log"]).with_name(
        f"financing_log_{result['run_tag']}.parquet"
    )
    financing_frame.to_parquet(financing_path, index=False, compression="zstd")
    result["saved_paths"]["financing_log"] = str(financing_path)
    strat = result["strat"]
    allocation_frame = pd.DataFrame(strat.ep_allocation_log)
    for name, frame in (
        ("ep_schedule", ep_schedule),
        ("ep_allocation_log", allocation_frame),
        ("execution_ledger", pd.DataFrame(broker.execution_log)),
    ):
        path = financing_path.with_name(f"{name}_{result['run_tag']}.parquet")
        frame.to_parquet(path, index=False, compression="zstd")
        result["saved_paths"][name] = str(path)
    ep_metadata["schedule_path"] = result["saved_paths"]["ep_schedule"]
    ep_metadata["allocation_log_path"] = result["saved_paths"]["ep_allocation_log"]
    ep_metadata["execution_ledger_path"] = result["saved_paths"]["execution_ledger"]

    buy_rules_payload = [factor_rule_to_payload(r) for r in buy_template]
    sell_rules_payload = [factor_rule_to_payload(r) for r in sell_template]
    config_payload: dict[str, Any] = {
        "codes": codes,
        "actual_codes": actual_codes,
        "start_date": start_date,
        "end_date": end_date,
        "run_name": effective_run_name,
        "run_name_user_base": user_base,
        "adopt_model": "zxw_factor_check_sell_signal_profit20_step_position_financing",
        "backtest_engine": "models/zxw_factor_check_sell_signal_profit20_step_position_financing + zxw_data_pipeline 宽表",
        "strategy_class": "FactorCheckSellSignalProfit20StepPositionFinancingZxwStrategy",
        "financing": {
            "annual_interest_rate": DEFAULT_ANNUAL_INTEREST_RATE,
            "max_gross_leverage": DEFAULT_MAX_GROSS_LEVERAGE,
            "position_weight_basis": "net_equity",
            "cash_reinvestment_includes_unused_credit": True,
            "legacy_cash_equal_reinvestment_enabled": False,
            "over_limit_action": "proportional_reduce_to_ep_target",
            "interest_method": "actual_principal_ACT_365_simple",
            "repayment_order": "interest_then_principal",
            "benchmark_financing": False,
            "ledger_path": str(financing_path),
        },
        "ep_allocation": ep_metadata,
        "enable_future_halving_mask": False,
        "daily_move_limit": DEFAULT_DAILY_MOVE_LIMIT,
        "init_lookback_calendar_days": INIT_LOOKBACK_CALENDAR_DAYS,
        "init_per_stock_cap": INIT_PER_STOCK_CAP,
        "initial_target_weight_by_code": init_w,
        "strategy_params": {
            "max_weight": strat_params.max_weight,
            "ep_enabled": True,
            "daily_move_limit": DEFAULT_DAILY_MOVE_LIMIT,
            "min_sell_profit_multiplier": DEFAULT_MIN_SELL_PROFIT_MULTIPLIER,
            "half_profit_multiplier": DEFAULT_HALF_PROFIT_MULTIPLIER,
            "full_profit_multiplier": DEFAULT_FULL_PROFIT_MULTIPLIER,
        },
        "frontend_rules_ignored": False,
        "frontend_buy_rules": buy_rules_payload,
        "frontend_sell_rules": sell_rules_payload,
        "frontend_buy_operator": frontend_buy_operator,
        "frontend_sell_operator": frontend_sell_operator,
        "frontend_sell_signal_effective": True,
        "exhaustive_traversal": False,
    }
    summary_payload = result.get("summary_payload", {})
    if isinstance(summary_payload, dict):
        summary_payload.update(
            {
                "回测标的": actual_codes,
                "买入组合逻辑": f"ZXW_FACTOR_CHECK_BUY ({frontend_buy_operator})",
                "卖出组合逻辑": f"ZXW_FACTOR_CHECK_SELL ({frontend_sell_operator})",
                "融资年利率": DEFAULT_ANNUAL_INTEREST_RATE,
                "最大主动买入敞口倍数": DEFAULT_MAX_GROSS_LEVERAGE,
                "策略规则版本": ep_metadata["rule_version"],
                "E/P目标最低敞口倍数": float(ep_schedule.target_exposure.min()),
                "E/P目标最高敞口倍数": float(ep_schedule.target_exposure.max()),
                "E/P调仓计划路径": result["saved_paths"]["ep_allocation_log"],
                "逐笔真实成交资金账本路径": result["saved_paths"]["execution_ledger"],
                "E/P调仓触发天数": int(allocation_frame.rebalance_trigger.sum()),
                "E/P组合加仓订单数": int(allocation_frame.portfolio_add_orders.sum()),
                "E/P组合减仓订单数": int(allocation_frame.portfolio_reduce_orders.sum()),
                "E/P调仓受阻天数": int(allocation_frame.blocked_codes.ne("").sum()),
                "终止日未成交订单数": len(broker.get_orders_open()),
                "E/P成交时点说明": ep_metadata["execution_assumption"],
                "累计融资利息": float(broker.interest_total),
                "已支付融资利息": float(broker.interest_paid_total),
                "期末未付融资利息": float(broker.interest_due),
                "期末融资本金": float(broker.financing_principal),
                "最大融资本金": float(financing_frame["financing_principal"].max()),
                "实际平均敞口倍数": float(financing_frame["gross_exposure"].mean()),
                "调仓前被动超杠杆交易日数": int(financing_frame["over_leverage_limit"].sum()),
                "期末自有净资产（扣手续费及融资利息）": float(broker.getvalue()),
                "融资账本路径": str(financing_path),
                "融资计息说明": f"实际借款本金×{DEFAULT_ANNUAL_INTEREST_RATE:.0%}×自然日数/365；每日估值计提，未付利息不复利；卖出回款先还息后还本。",
                "收益口径说明": "账户收益、净值和回撤按自有净资产计算，已扣交易手续费及融资利息；个股成交盈亏未分摊账户融资利息；买入持有基准不融资。",
                "因子锁定说明": "不使用 block_halving_future_buy；当日最终E/P及收盘价同日撮合为理想化假设；"
                f"单日 |收盘/昨收-1|>{DEFAULT_DAILY_MOVE_LIMIT:.1%} 时该标的当天不可买卖；"
                "持仓、当前盈利超过20%、且前端卖出因子触发时，按本轮最大持股数阶梯减仓："
                "盈利不超过50%时每次卖出10%，累计最多30%；"
                "超过50%且不超过100%时累计至少补到30%，此后每次10%，最多80%；"
                "超过100%涨幅时累计先补到80%，之后再按10%继续卖；"
                "个股部分信号卖出后至清仓前锁买；组合减仓实际成交时同比缩放阶梯基数和累计已卖股数，保留原卖出比例；"
                "强买=前端买入因子尽量买到自有净资产2%，现金不足可融资；"
                "总仓位改为全市场E/P原始线性，原刻度50%—100%每2个百分点半格向上取整，再乘以2；"
                "目标市值=取整比例×2×扣费后净资产，目标变化、原刻度偏离≥2个百分点或授信不足触发调整；"
                "按未锁买已有持仓（含当日计划首建仓）的市值比例加仓，可突破单股2%；"
                "按全部持仓市值比例组合减仓，不要求盈利20%或卖出信号，不新增锁买；"
                "取消旧现金>10%等额补仓分支；无可补仓持仓则保留现金；"
                "缺当日E/P报错，不沿用旧值；缺行情、无成交量、涨跌幅受限的调仓重试并记录缺口；"
                "买单逐笔受E/P目标及2倍硬上限约束；尾日未成交订单不借款；无参数穷举。",
                "回测配置": config_payload,
            }
        )
        summary_file.write_text(
            json.dumps(summary_payload, ensure_ascii=False, indent=2), encoding="utf-8",
        )

    p("保存结果", 95, "整理回测输出")
    return {
        "run_tag": result.get("run_tag"),
        "summary": summary_payload,
        "saved_paths": result.get("saved_paths", {}),
        "curve_info": result.get("curve_info", {}),
        "config": config_payload,
    }
