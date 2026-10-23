"""自有净资产口径的融资账户；只扩展资金约束，成交仍交给 BackBroker。

内部 signed cash = 实际现金 - 融资本金 - 未付利息，因此原生 getvalue、
收益和回撤分析器天然返回自有净资产。对外 getcash 仅返回实际现金。
"""

from __future__ import annotations

import math
from datetime import date
from typing import Any

import backtrader as bt

DEFAULT_ANNUAL_INTEREST_RATE = 0.06
DEFAULT_MAX_GROSS_LEVERAGE = 2.0


class FinancingBroker(bt.brokers.BackBroker):
    params = (
        ("annual_interest_rate", DEFAULT_ANNUAL_INTEREST_RATE),
        ("max_gross_leverage", DEFAULT_MAX_GROSS_LEVERAGE),
    )

    def __init__(self) -> None:
        super().__init__()
        if not math.isfinite(self.p.annual_interest_rate) or self.p.annual_interest_rate < 0:
            raise ValueError("融资年利率必须是非负有限数")
        if not math.isfinite(self.p.max_gross_leverage) or self.p.max_gross_leverage < 1:
            raise ValueError("最大总敞口倍数必须不小于 1")
        # 原生提交检查不允许负现金；在实际成交时执行含费融资检查。
        self.set_checksubmit(False)
        self._reset_financing()

    def _reset_financing(self) -> None:
        self.interest_due = 0.0
        self.interest_total = 0.0
        self.interest_paid_total = 0.0
        self.borrowed_total = 0.0
        self.repaid_total = 0.0
        self._interest_date: date | None = None
        self.financing_log: list[dict[str, Any]] = []
        self.financing_events: list[dict[str, Any]] = []
        self.execution_log: list[dict[str, Any]] = []

    def start(self) -> None:
        super().start()
        self._reset_financing()

    @property
    def financing_principal(self) -> float:
        return max(0.0, -float(self.cash) - self.interest_due)

    def get_cash(self) -> float:
        """实际可用现金，不包含未使用授信，也不把借款展示成现金。"""
        return max(0.0, float(self.cash))

    getcash = get_cash

    def _accrue_interest_to(self, day: date) -> None:
        if self._interest_date is None:
            self._interest_date = day
            return
        days = (day - self._interest_date).days
        if days < 0:
            raise ValueError("融资事件日期倒退，不能用未来账户余额回填历史成交")
        if not days:
            return
        interest = self.financing_principal * float(self.p.annual_interest_rate) * days / 365.0
        self.cash -= interest
        self.interest_due += interest
        self.interest_total += interest
        self._interest_date = day

    def _positions_value_at(self, dt: float) -> float:
        """CoC 在下一根 bar 撮合，额度检查必须使用成交日及之前的价格。"""
        value = 0.0
        for data, position in self.positions.items():
            if not position.size or not len(data):
                continue
            ago = 0
            while -ago < len(data) and float(data.datetime[ago]) > dt + 1e-9:
                ago -= 1
            if -ago >= len(data):
                raise ValueError("持仓缺少成交日及之前的有效估值")
            value += float(position.size) * float(data.close[ago])
        return value

    def _reject_for_cash(self, order: Any) -> None:
        order.margin()
        self.notify(order)
        self._ococheck(order)
        self._bracketize(order, cancel=True)

    def _execute(self, order, ago=None, price=None, cash=None, position=None, dtcoc=None):
        if ago is None:
            raise RuntimeError("融资 broker 必须关闭原生 checksubmit，使用实际成交检查")
        if price is None:
            return
        if self.p.filler is not None:
            raise ValueError("本融资模型只支持原策略的日线整单成交")
        dt = float(dtcoc if dtcoc is not None else order.data.datetime[ago])
        self._accrue_interest_to(bt.num2date(dt).date())
        size = float(order.executed.remsize)
        px = float(price)
        if not math.isfinite(px) or px <= 0:
            self._reject_for_cash(order)
            return
        comminfo = self.getcommissioninfo(order.data)
        if not comminfo.stocklike or comminfo.get_leverage() != 1:
            raise ValueError("融资账户要求普通股票现金计价，不能再叠加原生保证金杠杆")
        if order.issell() and abs(size) > self.positions[order.data].size + 1e-8:
            self._reject_for_cash(order)
            return

        offset = 0.0
        if order.isbuy():
            market_value = self._positions_value_at(dt)
            equity = float(self.cash) + market_value
            trade_value = size * px
            fee = float(comminfo.getcommission(size, px))
            # E/P预算随该笔信号日固定；逐笔按真实成交后的净资产重新核验。
            # 即使更早的卖单失败，后续买单也不能使用尚未到账的减仓资金。
            exposure_cap = float(order.info.get("allocation_exposure_cap", self.p.max_gross_leverage))
            if not math.isfinite(exposure_cap) or exposure_cap < 0:
                raise ValueError("订单目标敞口必须是非负有限数")
            exposure_cap = min(exposure_cap, float(self.p.max_gross_leverage))
            limit = exposure_cap * (equity - fee)
            cash_only = not bool(order.info.get("finance_allowed", False))
            if (
                equity <= 0
                or market_value + trade_value > limit + 1e-7
                or (cash_only and trade_value + fee > self.getcash() + 1e-7)
            ):
                self._reject_for_cash(order)
                return
            # 仅在已通过额度检查的这次原生成交中提供结算额度；随后原样撤回，
            # 不走 add_cash，不增本金/份额，真实负现金就是账户负债。
            offset = max(0.0, trade_value + fee - float(self.cash))
            if offset:
                offset += 1e-7

        cash_before = float(self.cash)
        principal_before = self.financing_principal
        order.addinfo(position_size_before=float(self.positions[order.data].size))
        self.cash += offset
        try:
            super()._execute(order, ago=ago, price=price, cash=cash, position=position, dtcoc=dtcoc)
        finally:
            self.cash -= offset
        received = max(0.0, float(self.cash) - cash_before)
        paid = min(received, self.interest_due)
        self.interest_due -= paid
        self.interest_paid_total += paid
        principal_after = self.financing_principal
        drawn = max(0.0, principal_after - principal_before)
        repaid = max(0.0, principal_before - principal_after)
        self.borrowed_total += drawn
        self.repaid_total += repaid
        if drawn or repaid or paid:
            self.financing_events.append({
                "date": bt.num2date(dt).date().isoformat(),
                "order_ref": order.ref,
                "borrowed": drawn,
                "principal_repaid": repaid,
                "interest_paid": paid,
                "principal_after": principal_after,
            })
        if order.status == order.Completed:
            positions_after = self._positions_value_at(dt)
            equity_after = positions_after + float(self.cash)
            self.execution_log.append({
                "date": bt.num2date(dt).date().isoformat(), "order_ref": order.ref,
                "code": str(order.data._name), "side": "BUY" if order.isbuy() else "SELL",
                "size": float(order.executed.size), "price": px,
                "commission": float(order.executed.comm),
                "position_size_before": float(order.info["position_size_before"]),
                "position_size_after": float(self.positions[order.data].size),
                "positions_value_after": positions_after, "net_equity_after": equity_after,
                "gross_exposure_after": positions_after / equity_after if equity_after > 0 else None,
                "allocation_exposure_cap": order.info.get("allocation_exposure_cap"),
                "portfolio_reduction": bool(order.info.get("ep_portfolio_reduction", False)),
                "financing_principal_after": principal_after, "interest_due_after": self.interest_due,
            })

    def next(self) -> None:
        # 先撮合上个交易日收盘单，再对真实借款计到当前估值日；周末也计息。
        super().next()
        dates = [d.datetime.date(0) for d in self.cerebro.datas if len(d)]
        if not dates:
            return
        day = max(dates)
        self._accrue_interest_to(day)
        self._get_value()
        equity = float(self.getvalue())
        positions_value = equity - float(self.cash)
        payload = {
            "date": day.isoformat(),
            "cash_value": self.getcash(),
            "signed_cash": float(self.cash),
            "positions_value": positions_value,
            "net_equity": equity,
            "financing_principal": self.financing_principal,
            "interest_due": self.interest_due,
            "interest_total": self.interest_total,
            "interest_paid_total": self.interest_paid_total,
            "borrowed_total": self.borrowed_total,
            "principal_repaid_total": self.repaid_total,
            "gross_exposure": positions_value / equity if equity > 0 else None,
            "over_leverage_limit": positions_value > max(0.0, equity) * self.p.max_gross_leverage + 1e-7,
        }
        if self.financing_log and self.financing_log[-1]["date"] == payload["date"]:
            self.financing_log[-1] = payload
        else:
            self.financing_log.append(payload)


def create_financing_cerebro(target_codes, df_multi, verbose=True):
    """沿用既有宽表 feed，独立替换融资 broker；基准买入不允许融资。"""
    from models.zxw_data_pipeline.zxw_view_results_full import (
        COMMISSION, INITIAL_CASH, create_cerebro,
    )

    cerebro = create_cerebro(target_codes, df_multi, verbose=verbose)
    broker = FinancingBroker()
    broker.set_coc(True)
    broker.setcash(INITIAL_CASH)
    broker.setcommission(commission=COMMISSION)
    cerebro.setbroker(broker)
    return cerebro
