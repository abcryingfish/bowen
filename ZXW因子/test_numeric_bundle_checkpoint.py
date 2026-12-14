"""原公式全历史与有界数值检查点在真实K线轴上逐值对齐。"""
import sys
from pathlib import Path
import numpy as np
import pandas as pd
import pytest

sys.path.append(str(Path(__file__).parent))
from 因子热缓存管理 import compute_numerical_checkpoint
from 布林带策略 import build_boll_strategy_factor_bundle
from 均线因子 import build_moving_average_factor_bundle
from 放量下跌因子 import build_volume_drop_factor_bundle
from 低波因子 import build_low_volatility_factor_bundle
from 板块动量策略常用因子 import build_momentum_factor_bundle

CASES = {
    "boll_strategy": (build_boll_strategy_factor_bundle, ["C"]),
    "moving_average": (build_moving_average_factor_bundle, ["C"]),
    "volume_drop": (build_volume_drop_factor_bundle, ["C","V"]),
    "low_volatility": (build_low_volatility_factor_bundle, ["C","H","L"]),
    "momentum_common": (build_momentum_factor_bundle, ["C"]),
}

@pytest.mark.parametrize("owner", list(CASES))
def test_three_day_numeric_continuation(owner):
    rng = np.random.default_rng(107)
    index = pd.bdate_range("2018-01-01",periods=1600)
    columns = ["881001.THS","881002.THS"]
    close = pd.DataFrame(20*np.exp(np.cumsum(rng.normal(0,.02,(len(index),2)),axis=0)),index=index,columns=columns)
    volume = pd.DataFrame(rng.integers(1000,100000,close.shape).astype(float),index=index,columns=columns)
    all_inputs = dict(C=close,H=close*1.02,L=close*.98,V=volume)
    builder,fields = CASES[owner]
    inputs = {key:all_inputs[key] for key in fields}
    expected = builder(**inputs)["factor_dfs"]
    _,state = compute_numerical_checkpoint(builder,{key:v.iloc[:-3] for key,v in inputs.items()},owner=owner)
    for end in range(len(index)-3,len(index)):
        start = min(pd.Timestamp(s["read_start"]) for s in state.values())
        tail = {key:v.loc[start:index[end]] for key,v in inputs.items()}
        assert len(tail["C"]) <= 418
        actual,state = compute_numerical_checkpoint(builder,tail,initial_states=state,owner=owner)
        for key,frame in actual["factor_dfs"].items():
            np.testing.assert_array_equal(frame.iloc[-1].to_numpy(np.float32),
                expected[key].loc[index[end]].to_numpy(np.float32),err_msg=f"{owner}/{key}/{index[end]}")
    same,unchanged = compute_numerical_checkpoint(builder,tail,initial_states=state,owner=owner)
    assert unchanged == state
    changed = {key:v.copy() for key,v in tail.items()}
    changed["C"].iloc[-1,0] += .1
    with pytest.raises(ValueError,match="输入发生修订"):
        compute_numerical_checkpoint(builder,changed,initial_states=state,owner=owner)
