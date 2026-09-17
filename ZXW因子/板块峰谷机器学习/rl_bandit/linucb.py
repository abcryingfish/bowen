from __future__ import annotations

from dataclasses import dataclass
import numpy as np


@dataclass
class LinUCBPolicy:
    """每个离散调整动作一个LinUCB模型，输出动作对应的目标仓位变化。"""

    # 首次面对未观测动作时按正向调整开始探索，避免全体空仓的确定性平局。
    action_deltas: tuple[float, ...] = (0.05, 0.025, 0.0, -0.025, -0.05)
    alpha: float = 0.5
    l2: float = 1.0
    epsilon: float = 0.10
    seed: int | None = None

    def __post_init__(self) -> None:
        if not self.action_deltas or any(abs(x) > 0.10 for x in self.action_deltas):
            raise ValueError("action_deltas 必须非空且单次调整不超过10个百分点")
        self._a: dict[str, np.ndarray] = {}
        self._b: dict[str, np.ndarray] = {}
        if not 0.0 <= self.epsilon <= 1.0:
            raise ValueError("epsilon必须位于[0,1]")
        self._rng = np.random.default_rng(self.seed)

    def _ensure(self, code: str, dimension: int) -> None:
        if code not in self._a:
            self._a[code] = np.stack([np.eye(dimension) * self.l2 for _ in self.action_deltas])
            self._b[code] = np.zeros((len(self.action_deltas), dimension))

    def select(self, code: str, context: np.ndarray, current_weight: float, *, explore: bool = True) -> float:
        x = np.asarray(context, dtype=float).reshape(-1)
        if not np.isfinite(x).all():
            raise ValueError("LinUCB上下文不能包含NaN或无穷值")
        self._ensure(code, x.size)
        delta = self.select_delta(code, x, explore=explore)
        return float(np.clip(current_weight + delta, 0.0, 0.10))

    def select_delta(self, code: str, context: np.ndarray, *, explore: bool = True) -> float:
        x = np.asarray(context, dtype=float).reshape(-1)
        if not np.isfinite(x).all():
            raise ValueError("LinUCB上下文不能包含NaN或无穷值")
        self._ensure(code, x.size)
        if explore and self.epsilon > 0 and self._rng.random() < self.epsilon:
            return float(self.action_deltas[int(self._rng.integers(len(self.action_deltas)))])
        scores = []
        for i, delta in enumerate(self.action_deltas):
            theta = np.linalg.solve(self._a[code][i], self._b[code][i])
            uncertainty = float(np.sqrt(x @ np.linalg.solve(self._a[code][i], x)))
            scores.append(float(x @ theta + self.alpha * uncertainty))
        return float(self.action_deltas[int(np.argmax(scores))])

    def action_scores(self, code: str, context: np.ndarray) -> dict[float, float]:
        x = np.asarray(context, dtype=float).reshape(-1)
        if not np.isfinite(x).all():
            raise ValueError("LinUCB上下文不能包含NaN或无穷值")
        self._ensure(code, x.size)
        scores: dict[float, float] = {}
        for i, delta in enumerate(self.action_deltas):
            theta = np.linalg.solve(self._a[code][i], self._b[code][i])
            uncertainty = float(np.sqrt(x @ np.linalg.solve(self._a[code][i], x)))
            scores[float(delta)] = float(x @ theta + self.alpha * uncertainty)
        return scores

    def update(self, code: str, context: np.ndarray, action_delta: float, reward: float) -> None:
        x = np.asarray(context, dtype=float).reshape(-1)
        self._ensure(code, x.size)
        action_index = int(np.argmin(np.abs(np.asarray(self.action_deltas) - action_delta)))
        self._a[code][action_index] += np.outer(x, x)
        self._b[code][action_index] += float(reward) * x
