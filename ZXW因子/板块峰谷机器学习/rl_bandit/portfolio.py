from __future__ import annotations

import numpy as np

from .config import BanditConstraints


def project_target_weights(
    current: np.ndarray,
    proposed: np.ndarray,
    constraints: BanditConstraints = BanditConstraints(),
    *,
    first_day: bool = False,
    drawdown: float = 0.0,
) -> np.ndarray:
    """把策略输出投影到仓位、换手和单板块调整约束内。"""
    current = np.asarray(current, dtype=float)
    proposed = np.asarray(proposed, dtype=float)
    if current.ndim != 1 or proposed.shape != current.shape:
        raise ValueError("current/proposed 必须是一维且长度一致")
    if not np.isfinite(current).all() or not np.isfinite(proposed).all():
        raise ValueError("仓位不能包含 NaN 或无穷值")
    single_cap = constraints.max_single_weight
    if drawdown >= constraints.loss_replenish_threshold:
        single_cap += constraints.loss_replenish_extra
    current = np.clip(current, 0.0, single_cap)
    proposed = np.clip(proposed, 0.0, single_cap)
    proposed = _scale_total(proposed, constraints.max_total_weight)
    delta = proposed - current
    # max_single_delta 表示单板块仓位上限的比例，例如 50% × 10% = 5个百分点。
    delta_cap = single_cap * constraints.max_single_delta
    delta = np.clip(delta, -delta_cap, delta_cap)
    turnover = float(np.abs(delta).sum())
    turnover_cap = constraints.first_day_turnover if first_day else constraints.max_daily_turnover
    if turnover > turnover_cap and turnover > 0:
        delta *= turnover_cap / turnover
    # current 与 proposed 都不超过总仓位上限，且 delta 是二者之间的受限插值，
    # 因此这里不再二次缩放，避免破坏单板块调整幅度约束。
    return np.clip(current + delta, 0.0, single_cap)


def _scale_total(weights: np.ndarray, maximum: float) -> np.ndarray:
    total = float(weights.sum())
    return weights * (maximum / total) if total > maximum and total > 0 else weights


def portfolio_step(
    current: np.ndarray,
    proposed: np.ndarray,
    next_open_to_close_return: np.ndarray,
    constraints: BanditConstraints = BanditConstraints(),
    cost_rate: float = 0.0005,
    *,
    first_day: bool = False,
    drawdown: float = 0.0,
) -> tuple[np.ndarray, float, dict[str, float]]:
    """执行 T+1 开盘到收盘的一步，返回新仓位、奖励和审计指标。"""
    returns = np.asarray(next_open_to_close_return, dtype=float)
    if returns.shape != np.asarray(current).shape or not np.isfinite(returns).all():
        raise ValueError("收益序列必须与仓位同形状且为有限值")
    target = project_target_weights(current, proposed, constraints, first_day=first_day, drawdown=drawdown)
    delta = target - np.asarray(current, dtype=float)
    turnover = float(np.abs(delta).sum())
    net_return = float(np.dot(target, returns) - cost_rate * turnover)
    return target, net_return, {"turnover": turnover, "gross_return": float(np.dot(target, returns)), "cost": cost_rate * turnover}
