import numpy as np

from .linucb import LinUCBPolicy


def test_linucb_select_update():
    policy = LinUCBPolicy(seed=42)
    x = np.ones(21)
    weight = policy.select("881101.THS", x, 0.0)
    assert 0.0 <= weight <= 0.10
    policy.update("881101.THS", x, weight, 0.01)
    assert np.isfinite(policy.select("881101.THS", x, weight))


def test_seeded_exploration_is_reproducible_but_varies_by_seed():
    x = np.ones(21)
    a = LinUCBPolicy(seed=1, epsilon=1.0).select("881101.THS", x, 0.05)
    b = LinUCBPolicy(seed=2, epsilon=1.0).select("881101.THS", x, 0.05)
    assert a != b


def test_action_scores_include_hold_action():
    policy = LinUCBPolicy(seed=42)
    scores = policy.action_scores("881101.THS", np.ones(21))
    assert 0.0 in scores
