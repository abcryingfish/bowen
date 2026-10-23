import numpy as np
from models.rl_sector_allocator_v5.adjustment_delay_review import paired_paths,execution_cost,feasibility


def test_delayed_buy_cheaper_but_same_terminal_date_and_quantity():
    now,later=paired_paths(np.array([1.]),1000.,np.array([1.]),np.array([100.]),
        np.array([[100.],[90.],[110.]]),np.array([90.]),1)
    assert len(now)==len(later)
    np.testing.assert_allclose(later[-1]-now[-1],10*1.005*1.0003)
    assert np.isclose(later[-1],1000-90*1.005*1.0003+2*110)


def test_delayed_sell_higher_price_captures_gain_and_cost():
    now,later=paired_paths(np.array([2.]),1000.,np.array([-1.]),np.array([100.]),
        np.array([[100.],[110.],[90.]]),np.array([110.]),1)
    np.testing.assert_allclose(later[-1]-now[-1],10*.995*.9997)


def test_flat_prices_delay_has_no_terminal_cost_advantage():
    np.testing.assert_allclose(execution_cost([1.,-1.],[100.,100.]),[100.53015,-99.47015])
    now,later=paired_paths(np.array([2.]),1000.,np.array([-1.]),np.array([100.]),
        np.array([[100.],[100.],[100.]]),np.array([100.]),1)
    assert np.isclose(now[-1],later[-1])


def test_rejects_delayed_unfunded_or_direction_blocked_buy():
    ok,reason=feasibility(np.array([0.]),10.,np.array([1.]),np.array([110.]),np.array([100.]),np.array([True]))
    assert not ok and 'cash_shortfall' in reason and 'up_limit_buy' in reason
