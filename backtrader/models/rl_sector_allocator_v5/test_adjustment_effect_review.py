import numpy as np
from models.rl_sector_allocator_v5.adjustment_effect_review import delta_value, max_drawdown, block_interval


def test_buy_flat_market_loses_exactly_actual_cost():
    # Buying 10 units at a 0.5% adverse fill, then marking at unchanged reference.
    price = 100 * 1.005
    fee = 10 * price * .0003
    assert np.isclose(delta_value(10, 100, price, fee, 100), -5.3015)
    assert np.isclose(delta_value(10, 100, price, fee, 110), 94.6985)


def test_sell_avoids_decline_but_cost_and_missed_rebound_count():
    price = 100 * .995
    fee = 10 * price * .0003
    assert np.isclose(delta_value(-10, 100, price, fee, 90), 94.7015)
    assert np.isclose(delta_value(-10, 100, price, fee, 110), -105.2985)
    assert np.isclose(delta_value(-10, 100, price, fee, 100), -5.2985)


def test_drawdown_reduction_does_not_imply_terminal_profit():
    hold = [1000, 1000, 800, 1200]
    sell = [1000, 994.7015, 994.7015, 994.7015]
    assert max_drawdown(hold) > max_drawdown(sell)
    assert sell[-1] < hold[-1]


def test_cluster_bootstrap_preserves_constant_weighted_effect():
    weights = np.arange(1., 104.)
    low, high = block_interval(weights*.02, weights, 20)
    np.testing.assert_allclose([low, high], [.02, .02], atol=1e-12)
    assert block_interval(np.zeros(40), np.zeros(40), 20) == (None, None)
