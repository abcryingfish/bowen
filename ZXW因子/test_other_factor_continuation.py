import sys
from pathlib import Path
import numpy as np
import pandas as pd
import pytest

sys.path.append(str(Path(__file__).resolve().parent))
from RSI import build_rsi_factor_bundle
from OBV因子 import build_obv_factor_bundle
from KDJ因子 import build_kdj_factor_bundle
from 动态波动率通道 import build_dynamic_volatility_channel_factor_bundle
from 洪抄底 import build_bottom_fishing_factor_bundle


def data():
    rng=np.random.default_rng(138)
    ix=pd.bdate_range("2020-01-01",periods=1700)
    close=pd.DataFrame(np.exp(rng.normal(0,.012,(len(ix),2)).cumsum(axis=0))*30,index=ix,columns=["A","B"])
    return dict(C=close,O=close*.995,H=close*1.02,L=close*.98,
        V=pd.DataFrame(rng.uniform(1000,3000,close.shape),index=ix,columns=close.columns))


@pytest.mark.parametrize("bundle",["rsi","obv","kdj","atr","hong"])
def test_last_three_values_equal_full(bundle):
    inputs=data()
    builder,keys={"rsi":(build_rsi_factor_bundle,["C"]),
        "obv":(build_obv_factor_bundle,["C","V"]),
        "kdj":(build_kdj_factor_bundle,["O","H","L","C"]),
        "atr":(build_dynamic_volatility_channel_factor_bundle,["H","L","C"]),
        "hong":(build_bottom_fishing_factor_bundle,["O","H","L","C"])}[bundle]
    frames={k:inputs[k] for k in keys}
    full=builder(**frames)["factor_dfs"]
    states={}
    kw={"state_final":states} if bundle=="obv" else {"final_states":states}
    builder(**{k:v.iloc[:-3] for k,v in frames.items()},**kw)
    for day in inputs["C"].index[-3:]:
        from 因子热缓存管理 import freeze_factor_payload
        states={code:freeze_factor_payload(value) for code,value in states.items()}
        next_states={}
        if bundle in {"rsi","hong"}:
            tail={k:v.loc[[day]] for k,v in frames.items()}
        else:
            start=min(pd.Timestamp(x["read_start"]) for x in states.values())
            tail={k:v.loc[start:day] for k,v in frames.items()}
        kw=({"initial_obv":{c:s["initial_obv"] for c,s in states.items()},"state_final":next_states}
            if bundle=="obv" else {"initial_states":states,"final_states":next_states})
        part=builder(**tail,**kw)["factor_dfs"]
        for name in full:
            np.testing.assert_array_equal(part[name].loc[day].to_numpy(np.float32),
                full[name].loc[day].to_numpy(np.float32),err_msg=f"{bundle}/{name}/{day}")
        states=next_states
