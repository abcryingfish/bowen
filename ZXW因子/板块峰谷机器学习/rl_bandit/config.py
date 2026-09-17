from __future__ import annotations

from dataclasses import dataclass

INITIAL_CASH = 10_000_000.0
COMMISSION_RATE = 0.0003
SLIPPAGE_RATE = 0.0


SIGNAL_COLUMNS = tuple(
    f"{horizon}_prob_{side}_{day}"
    for day in ("t", "t_1", "t_2")
    for horizon in ("ultra_short", "5d", "20d")
    for side in ("valley_bullish", "peak_bearish")
)


@dataclass(frozen=True)
class BanditConstraints:
    max_total_weight: float = 0.90
    target_total_weight: float = 0.70
    max_single_weight: float = 0.10
    max_daily_turnover: float = 0.20
    max_single_delta: float = 0.50
    first_day_turnover: float = 1.0
    loss_replenish_extra: float = 0.02
    loss_replenish_threshold: float = 0.05

    def __post_init__(self) -> None:
        for name in ("max_total_weight", "target_total_weight", "max_single_weight", "max_daily_turnover", "max_single_delta", "first_day_turnover", "loss_replenish_extra", "loss_replenish_threshold"):
            value = float(getattr(self, name))
            if not 0 <= value <= 1:
                raise ValueError(f"{name} 必须位于[0,1]")
        if self.max_single_weight > self.max_total_weight:
            raise ValueError("单板块仓位上限不能超过总仓位上限")
        if self.target_total_weight > self.max_total_weight:
            raise ValueError("目标总仓位不能超过总仓位上限")
