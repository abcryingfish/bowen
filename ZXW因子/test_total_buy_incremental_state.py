"""延续期不续期、未知分支和分段续算的逐值等价。"""
import importlib.util
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

spec = importlib.util.spec_from_file_location("total_buy_state_test", Path(__file__).with_name("次买入信号_独立全量.py"))
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


@pytest.mark.parametrize("split", [1, 4, 5, 6, 19, 87, 199])
def test_recursive_hold_continuation_preserves_unknowns_and_no_renewal(split):
    rng = np.random.default_rng(93)
    frame = pd.DataFrame(rng.choice([0., 1., np.nan], size=(200, 11)),
                         index=pd.bdate_range("2025-01-01", periods=200))
    expected = module._extend_binary_signal_hold(frame)
    state = {}
    before = module._extend_binary_signal_hold(frame.iloc[:split], final_states=state)
    original = {code: values[:] for code, values in state.items()}
    after = module._extend_binary_signal_hold(frame.iloc[split:], initial_states=state)
    pd.testing.assert_frame_equal(pd.concat([before, after]), expected, check_exact=True)
    assert original == state


def test_hold_daily_checkpoint_and_new_symbol_are_independent():
    raw = pd.DataFrame({"old": [1., 1., np.nan, 1., 1., 0., 1.]})
    result, state = [], {}
    for row in range(len(raw)):
        next_state = {}
        result.append(module._extend_binary_signal_hold(raw.iloc[row:row+1],
                      initial_states=state, final_states=next_state))
        state = next_state
    pd.testing.assert_frame_equal(pd.concat(result), module._extend_binary_signal_hold(raw))
    assert pd.concat(result)["old"].tolist() == [1., 1., 1., 1., 1., 0., 1.]
    added = module._extend_binary_signal_hold(pd.DataFrame({"new": [0.]}), initial_states=state)
    assert added.iloc[0, 0] == 0.


@pytest.mark.parametrize("state", [[], [-1], [5], [1.5], [True]])
def test_invalid_state_is_rejected(state):
    with pytest.raises(ValueError, match="状态损坏"):
        module._extend_binary_signal_hold(pd.DataFrame({"x": [1.]}), initial_states={"x": state})
