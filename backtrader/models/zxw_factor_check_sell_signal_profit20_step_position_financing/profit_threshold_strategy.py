"""独立融资版：个股20%盈利阶梯卖出 + 全市场E/P组合仓位管理。"""

from __future__ import annotations

from typing import Any
import math

import numpy as np
import pandas as pd

from models.zxw_factor_check_sell_signal_profit20_step_position_financing.daily_move_guard import (
    FactorCheckDailyMoveGuardStrategy,
)
from models.zxw_factor_check_sell_signal_profit20_step_position_financing.ep_allocation import (
    DRIFT_THRESHOLD, linear_grid,
)

DEFAULT_MIN_SELL_PROFIT_MULTIPLIER = 1.2
DEFAULT_HALF_PROFIT_MULTIPLIER = 1.5
DEFAULT_FULL_PROFIT_MULTIPLIER = 2.0


class FactorCheckSellSignalProfit20StepPositionFinancingZxwStrategy(FactorCheckDailyMoveGuardStrategy):
    """
    在双假设因子检验基础上增加 20% 盈利门槛和卖出信号阶梯减仓：
    - 当前盈利超过 20% 且 strong_sell_signal>=1 时，卖出信号才有效。
    - 有效卖出信号默认按本轮最大持股数的 10% 减仓，累计最多 30%。
    - 盈利超过 50% 且低于 100% 时，累计最多卖出 80%。
    - 盈利超过 100% 时，累计卖出先补到 80%；之后再按 10% 继续减仓。
    - 本轮最大持股数在完全清仓前保持为卖出基准。
    """

    params = dict(
        daily_move_limit=0.098,
        min_sell_profit_multiplier=DEFAULT_MIN_SELL_PROFIT_MULTIPLIER,
        half_profit_multiplier=DEFAULT_HALF_PROFIT_MULTIPLIER,
        full_profit_multiplier=DEFAULT_FULL_PROFIT_MULTIPLIER,
        ep_schedule=None,
        ep_enabled=True,  # 仅旧规则隔离回归测试可关闭；网页runner始终开启。
    )

    def __init__(self) -> None:
        super().__init__()
        self._position_base_size_by_code: dict[str, float] = {}
        self._sold_from_base_size_by_code: dict[str, float] = {}
        self._buy_locked_after_partial_sell: set[str] = set()
        self._pending_step_sell: dict[str, int] = {}
        self._step_sell_executed: dict[int, float] = {}
        self.ep_allocation_log: list[dict[str, Any]] = []
        self._ep_schedule: dict[str, dict[str, Any]] = {}
        self._ep_last_target: float | None = None
        self._ep_retry = False
        self._ep_reduction_refs: set[int] = set()
        self._allocation_exposure_cap = float(self.broker.p.max_gross_leverage)
        if self.p.ep_enabled:
            if not self.p.ep_schedule:
                raise ValueError("E/P仓位管理必须提供逐日E/P，不能退回旧融资规则")
            for source in self.p.ep_schedule:
                row = dict(source)
                day = pd.Timestamp(row["execution_date"]).date().isoformat()
                if day in self._ep_schedule:
                    raise ValueError(f"E/P调仓日期重复：{day}")
                if pd.Timestamp(row["signal_date"]).date().isoformat() != day:
                    raise ValueError("本模型要求当日收盘E/P，不能混入隔日信号")
                target = linear_grid(row["ep"])
                if not math.isclose(float(row["target_fraction"]), target, abs_tol=1e-10):
                    raise ValueError("E/P目标不符合原刻度2个百分点取整")
                row["target_exposure"] = 2 * target
                self._ep_schedule[day] = row

    def _can_trade_today(self, data: Any) -> bool:
        if self.p.ep_enabled:
            if not len(data) or data.datetime.date(0) != self.datetime.date(0):
                return False
            volume = float(data.volume[0])
            if not np.isfinite(volume) or volume <= 0:
                return False
        return super()._can_trade_today(data)

    def _reserve_sell(self, data: Any, shares: int) -> None:
        key = self._code_key(data)
        px = float(data.close[0])
        self._bar_planned_sell_size[key] = self._bar_planned_sell_size.get(key, 0) + shares
        self._bar_planned_sell_value[key] = self._bar_planned_sell_value.get(key, 0.0) + shares * px
        self._bar_planned_commission += float(self.broker.getcommissioninfo(data).getcommission(-shares, px))

    def _refresh_threshold_state(self, data: Any) -> None:
        code = self._code_key(data)
        pos_size = float(self.getposition(data).size)
        if pos_size <= 0:
            self._position_base_size_by_code.pop(code, None)
            self._sold_from_base_size_by_code.pop(code, None)
            self._buy_locked_after_partial_sell.discard(code)
            return
        cur_base = float(self._position_base_size_by_code.get(code, 0.0))
        if pos_size > cur_base:
            self._position_base_size_by_code[code] = pos_size

    def _is_buy_locked_after_partial_sell(self, data: Any) -> bool:
        self._refresh_threshold_state(data)
        return self._code_key(data) in self._buy_locked_after_partial_sell

    def _collect_strong_buy_signals(self, sorted_ds: list[Any]) -> list[Any]:
        return [
            d
            for d in super()._collect_strong_buy_signals(sorted_ds)
            if not self._is_buy_locked_after_partial_sell(d)
        ]

    def _held_for_emergency(self, sorted_ds: list[Any]) -> list[Any]:
        held: list[Any] = []
        for d in sorted_ds:
            if self._is_buy_locked_after_partial_sell(d):
                continue
            if self.getposition(d).size > 0 or self._planned_buy_value(d) > 1e-6:
                held.append(d)
        return held

    def _estimated_post_normal_cash(self, sorted_ds: list[Any]) -> float:
        del sorted_ds
        return self._remaining_actual_cash()

    def _profit_multiple(self, data: Any) -> float:
        pos = self.getposition(data)
        cost = float(pos.price)
        close_px = float(data.close[0])
        if pos.size <= 0 or not np.isfinite(close_px) or not np.isfinite(cost) or cost <= 0:
            return 0.0
        return close_px / cost

    def _target_sold_ratio_for_signal(self, data: Any) -> float:
        code = self._code_key(data)
        base_size = float(self._position_base_size_by_code.get(code, 0.0))
        if base_size <= 0:
            return 0.0
        sold_size = float(self._sold_from_base_size_by_code.get(code, 0.0))
        current_ratio = sold_size / base_size
        multiple = self._profit_multiple(data)
        full_line = float(self.p.full_profit_multiplier)
        half_line = float(self.p.half_profit_multiplier)

        if multiple > full_line:
            return min(1.0, max(0.8, current_ratio + 0.1))
        if multiple > half_line:
            return min(0.8, max(0.3, current_ratio + 0.1))
        return min(0.3, current_ratio + 0.1)

    def _submit_sell_signal_step_position(self, data: Any) -> bool:
        self._refresh_threshold_state(data)
        pos = self.getposition(data)
        if pos.size <= 0 or not self._strong_sell_hit(data) or not self._can_trade_today(data):
            return False
        if self._profit_multiple(data) <= float(self.p.min_sell_profit_multiplier):
            return False

        code = self._code_key(data)
        if code in self._pending_step_sell:
            return False
        base_size = float(self._position_base_size_by_code.get(code, 0.0))
        if base_size <= 0:
            return False
        sold_size = float(self._sold_from_base_size_by_code.get(code, 0.0))
        target_sold_size = base_size * self._target_sold_ratio_for_signal(data)
        sell_size = int(round(target_sold_size - sold_size))
        if sell_size <= 0:
            return False
        sell_size = min(sell_size, int(abs(float(pos.size))))
        if sell_size <= 0:
            return False

        order = self.sell(data=data, size=sell_size)
        if order is not None:
            close_px = float(data.close[0])
            if self.p.ep_enabled:
                self._reserve_sell(data, sell_size)
            self._pending_step_sell[code] = order.ref
            self._step_sell_executed[order.ref] = 0.0
            self._buy_locked_after_partial_sell.add(code)
            self.order_meta[order.ref] = {
                "signal": "FACTOR_CHECK_SELL_SIGNAL_PROFIT20_STEP_POSITION_FINANCING",
                "target_value": max(0.0, (float(pos.size) - float(sell_size)) * close_px),
                "date": self._dt_str(data),
            }
            return True
        return False

    def notify_order(self, order: Any) -> None:
        super().notify_order(order)
        if self.p.ep_enabled and order.status in (order.Margin, order.Rejected, order.Canceled):
            self._ep_retry = True
        if order.ref in self._ep_reduction_refs:
            if order.status == order.Completed:
                # 组合减仓不消耗个股信号卖出配额，不产生新锁买。
                # 按真实成交前剩余持仓缩放两者，保留原阶梯累计比例。
                code = self._code_key(order.data)
                before = float(order.info["position_size_before"])
                sold = abs(float(order.executed.size))
                scale = max(0.0, (before - sold) / before) if before > 0 else 0.0
                self._position_base_size_by_code[code] = self._position_base_size_by_code.get(code, before) * scale
                self._sold_from_base_size_by_code[code] = self._sold_from_base_size_by_code.get(code, 0.0) * scale
                if scale <= 0:
                    self._position_base_size_by_code.pop(code, None)
                    self._sold_from_base_size_by_code.pop(code, None)
                    self._buy_locked_after_partial_sell.discard(code)
            if not order.alive():
                self._ep_reduction_refs.discard(order.ref)
            return
        if order.ref not in self._step_sell_executed:
            return
        code = self._code_key(order.data)
        executed = abs(float(order.executed.size))
        delta = max(0.0, executed - self._step_sell_executed[order.ref])
        self._sold_from_base_size_by_code[code] = self._sold_from_base_size_by_code.get(code, 0.0) + delta
        self._step_sell_executed[order.ref] = executed
        if not order.alive():
            self._pending_step_sell.pop(code, None)
            self._step_sell_executed.pop(order.ref, None)
            if self._sold_from_base_size_by_code.get(code, 0.0) <= 0:
                self._buy_locked_after_partial_sell.discard(code)

    def _run_legacy_bar(self) -> None:
        if self._before_backtest_window():
            return

        total_value = float(self.broker.getvalue())
        sorted_ds = self._active_datas()
        if not sorted_ds:
            return

        for d in sorted_ds:
            self._record_position_snapshot(d)

        for d in sorted_ds:
            close_px = float(d.close[0])
            if not np.isfinite(close_px) or close_px <= 0:
                continue
            if self.getposition(d).size <= 0:
                self._refresh_threshold_state(d)
                continue
            self._submit_sell_signal_step_position(d)

        total_value = float(self.broker.getvalue())
        if total_value <= 0:
            return

        self._reset_bar_planned_buys()

        if not self._init_deployed:
            if self._init_w:
                for d in sorted_ds:
                    code = str(d._name)
                    w = float(self._init_w.get(code, 0.0) or 0.0)
                    if w > 0:
                        self._submit_order_target_value(
                            d, total_value * w, "INIT_BACKSCAN_TARGET_WEIGHT"
                        )
            self._init_deployed = True

        signals = self._collect_strong_buy_signals(sorted_ds)
        target_w = float(self.p.max_weight)
        for d in signals:
            if self._is_at_position_cap(d):
                continue
            self._submit_order_target_value(
                d,
                total_value * target_w,
                "FACTOR_CHECK_STRONG_BUY_TARGET_WEIGHT",
            )

        est_cash = self._estimated_post_normal_cash(sorted_ds)
        est_cash_ratio = est_cash / total_value if total_value > 0 else 0.0
        cash_gate = float(self.p.cash_ratio_gate)
        if est_cash_ratio <= cash_gate + 1e-9:
            return

        held = self._held_for_emergency(sorted_ds)
        if not held:
            return

        self._distribute_cash_equal_emergency(
            held,
            est_cash,
            "FACTOR_CHECK_CASH_EMERGENCY_EQUAL",
        )

    def _projected_account(self) -> tuple[float, float]:
        equity = float(self.broker.getvalue()) - self._bar_planned_commission
        holdings = sum(self._effective_position_value(d) for d in self.datas)
        return equity, holdings

    def _reduce_portfolio(self, *, credit_breach: bool, blocked: set[str]) -> int:
        equity, holdings = self._projected_account()
        target = self._allocation_exposure_cap
        excess = holdings - target * max(0.0, equity)
        if excess <= 1e-7 or holdings <= 0:
            return 0
        remaining = []
        for data in self.datas:
            shares = max(0, int(self.getposition(data).size) - self._bar_planned_sell_size.get(self._code_key(data), 0))
            if shares:
                remaining.append((data, shares, shares * float(data.close[0])))
        weighted_fee = sum(value * self._commission_rate(d) for d, _, value in remaining) / holdings
        if 1.0 - target * weighted_fee <= 0:
            raise ValueError("佣金过高，无法解出组合减仓后的净资产目标")
        ratio = min(1.0, excess / (1.0 - target * weighted_fee) / holdings)
        count = 0
        for data, shares, _ in remaining:
            code = self._code_key(data)
            if not self._can_trade_today(data):
                blocked.add(code)
                continue
            # 向上到整股，使可成交部分不会因向下舍入残留超授信。
            size = min(shares, int(math.ceil(shares * ratio - 1e-12)))
            if not size:
                continue
            order = self.sell(data=data, size=size, ep_portfolio_reduction=True)
            if order is None:
                continue
            self._ep_reduction_refs.add(order.ref)
            self._reserve_sell(data, size)
            self.order_meta[order.ref] = {
                "signal": "EP_CREDIT_PROPORTIONAL_REDUCE" if credit_breach else "EP_TARGET_PROPORTIONAL_REDUCE",
                "target_value": max(0.0, self._effective_position_value(data)),
                "date": self._dt_str(data),
            }
            count += 1
        return count

    def _increase_portfolio(self, *, blocked: set[str]) -> int:
        equity, holdings = self._projected_account()
        target = self._allocation_exposure_cap
        gap = target * equity - holdings
        if equity <= 0 or gap <= 1e-7:
            return 0
        eligible = []
        for data in self.datas:
            value = self._effective_position_value(data)
            if value <= 0 or self._is_buy_locked_after_partial_sell(data):
                continue
            block_value = self._line_value(data, "block_halving_future_buy")
            if not np.isfinite(block_value) or block_value >= 1:
                continue
            eligible.append((data, value))
        base = sum(value for _, value in eligible)
        if base <= 0:
            return 0
        weighted_fee = sum(value * self._commission_rate(d) for d, value in eligible) / base
        budget = gap / (1.0 + target * weighted_fee)
        count = 0
        for data, value in eligible:
            if not self._can_trade_today(data):
                blocked.add(self._code_key(data))
                continue
            px = float(data.close[0])
            buy_value = min(budget * value / base, self._financed_buy_room(data))
            size = int(buy_value / px)
            if not size:
                continue
            order = self.buy(data=data, size=size, finance_allowed=True, allocation_exposure_cap=target)
            if order is None:
                continue
            self._add_planned_buy(data, size * px)
            self._bar_planned_commission += float(self.broker.getcommissioninfo(data).getcommission(size, px))
            self.order_meta[order.ref] = {
                "signal": "EP_TARGET_PROPORTIONAL_ADD",
                "target_value": self._effective_position_value(data),
                "date": self._dt_str(data),
            }
            count += 1
        return count

    def _run_bar(self) -> None:
        if not self.p.ep_enabled:
            self._run_legacy_bar()
            return
        if self.datetime.date(0) < self._backtest_start_date().date():
            return
        day = self.datetime.date(0).isoformat()
        if day not in self._ep_schedule:
            raise ValueError(f"{day}缺少当日E/P，不能沿用旧目标")
        source = self._ep_schedule[day]
        fraction = float(source["target_fraction"])
        self._allocation_exposure_cap = 2.0 * fraction
        active = self._active_datas()
        self._reset_bar_planned_buys()
        equity_before, holdings_before = self._projected_account()
        changed = self._ep_last_target is None or abs(fraction - self._ep_last_target) > 1e-10
        self._ep_last_target = fraction
        credit_breach = holdings_before > 2 * max(0.0, equity_before) + 1e-7
        drift = abs(holdings_before / (2 * equity_before) - fraction) if equity_before > 0 else float("inf")
        trigger = changed or credit_breach or drift >= DRIFT_THRESHOLD - 1e-10 or self._ep_retry
        reasons = []
        if changed:
            reasons.append("target_changed")
        if credit_breach:
            reasons.append("credit_breach")
        if drift >= DRIFT_THRESHOLD - 1e-10:
            reasons.append("drift")
        if self._ep_retry:
            reasons.append("retry_unfilled")
        self._ep_retry = False
        blocked: set[str] = set()
        for data in active:
            self._record_position_snapshot(data)
            self._refresh_threshold_state(data)
            self._submit_sell_signal_step_position(data)
        eq, mv = self._projected_account()
        # 个股卖出也可能造成组合偏离；所有已提交订单都计入计划。
        if eq > 0 and abs(mv / (2 * eq) - fraction) >= DRIFT_THRESHOLD - 1e-10:
            trigger = True
            if "drift" not in reasons:
                reasons.append("post_signal_drift")
        sell_count = self._reduce_portfolio(credit_breach=credit_breach, blocked=blocked) if trigger else 0
        eq, _ = self._projected_account()
        if eq > 0:
            if not self._init_deployed:
                for data in active:
                    weight = float(self._init_w.get(str(data._name), 0.0))
                    if weight > 0:
                        self._submit_order_target_value(data, eq * weight, "INIT_BACKSCAN_TARGET_WEIGHT")
                self._init_deployed = True
            for data in self._collect_strong_buy_signals(active):
                if not self._is_at_position_cap(data):
                    self._submit_order_target_value(data, eq * float(self.p.max_weight), "FACTOR_CHECK_STRONG_BUY_TARGET_WEIGHT")
        add_count = self._increase_portfolio(blocked=blocked) if trigger else 0
        self._ep_retry = bool(blocked)
        equity_plan, holdings_plan = self._projected_account()
        self.ep_allocation_log.append({
            "date": day, "signal_date": day, "ep": float(source["ep"]),
            "target_fraction": fraction, "target_exposure": self._allocation_exposure_cap,
            "net_equity_before": equity_before, "positions_value_before": holdings_before,
            "actual_exposure_before": holdings_before / equity_before if equity_before > 0 else None,
            "rebalance_trigger": trigger, "trigger_reasons": ",".join(reasons),
            "credit_breach_before": credit_breach,
            "planned_buy_value": sum(self._bar_planned_buy_value.values()),
            "planned_sell_value": sum(self._bar_planned_sell_value.values()),
            "planned_commission": self._bar_planned_commission,
            "planned_net_equity": equity_plan, "planned_positions_value": holdings_plan,
            "planned_exposure": holdings_plan / equity_plan if equity_plan > 0 else None,
            "planned_target_gap": self._allocation_exposure_cap * max(0.0, equity_plan) - holdings_plan,
            "portfolio_add_orders": add_count, "portfolio_reduce_orders": sell_count,
            "blocked_codes": ",".join(sorted(blocked)),
            "no_unlocked_holdings": not any(self._effective_position_value(d) > 0 and
                self._code_key(d) not in self._buy_locked_after_partial_sell for d in self.datas),
        })
