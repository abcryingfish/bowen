import numpy as np

from .portfolio import portfolio_step, project_target_weights


def test_constraints_and_full_adjustment():
    current = np.zeros(90)
    proposed = np.ones(90) * 0.05
    target = project_target_weights(current, proposed, first_day=True)
    assert np.isclose(target.sum(), 0.90)
    assert target.max() <= 0.05 + 1e-12


def test_turnover_and_return():
    current = np.ones(90) * 0.01
    proposed = np.zeros(90)
    target, reward, audit = portfolio_step(current, proposed, np.zeros(90))
    # 日常清仓受20%总换手限制。
    assert np.isclose(target.sum(), 0.70)
    assert audit["turnover"] <= 0.20 + 1e-12
    assert reward < 0


def test_single_position_delta_cap():
    current = np.zeros(90)
    proposed = np.zeros(90)
    proposed[0] = 0.10
    target = project_target_weights(current, proposed, first_day=True)
    assert np.isclose(target[0], 0.05)


def test_drawdown_elastic_cap_preserves_existing_weight():
    current = np.zeros(90)
    current[0] = 0.10
    proposed = current.copy()
    proposed[0] = 0.12
    target = project_target_weights(current, proposed, drawdown=0.06)
    assert np.isclose(target[0], 0.12)
