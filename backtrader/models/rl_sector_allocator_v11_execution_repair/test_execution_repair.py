import json
import sys
from pathlib import Path
import numpy as np
import pytest
sys.path.append(str(Path(__file__).resolve().parents[2]))
from models.rl_sector_allocator_v11_execution_repair.config import Config
from models.rl_sector_allocator_v11_execution_repair.execution import plan_orders
from models.rl_sector_allocator_v10_position_control.execution import plan_orders as original

def inputs():
    root=Path(__file__).with_name('test_fixtures')
    with np.load(root/'inputs.npz') as z:data={k:z[k].copy() for k in z.files}
    cfg=Config(**json.loads((root/'config.json').read_text(encoding='utf-8')))
    args=[data[k] for k in ('qty','prices','previous_close','valid','target','cash')]
    return args,cfg,tuple(data[k] for k in ('buy','sell','mature'))

def test_original_oscillation_and_repaired_account():
    args,cfg,permissions=inputs()
    with pytest.raises(RuntimeError,match='费用未闭合'):original(*args,cfg,permissions)
    sizes,info=plan_orders(*args,cfg,permissions)
    np.testing.assert_array_equal(sizes,plan_orders(*args,cfg,permissions)[0])
    assert info['budget_cycle_suppressed']==[24]
    qty,prices,_,_,_,cash=args
    fill=prices*(1+np.sign(sizes)*cfg.slippage)
    cash=cash-np.dot(sizes,fill)-np.dot(abs(sizes),fill)*cfg.commission
    holdings=(qty+sizes)*prices;nav=cash+holdings.sum()
    assert cash>=0 and (qty+sizes).min()>=-1e-8
    assert (holdings/nav).max()<=cfg.max_weight+1e-8
    assert holdings.sum()/nav<=cfg.max_exposure+1e-8
    assert info['expected_turnover']<=cfg.turnover_limit
    assert abs(info['policy_reference_by_sector'][24])<1e-10
    assert info['risk_reference_total']>0 and not info['risk_unresolved']

def test_original_convergent_path_exactly_preserved():
    args,cfg,permissions=inputs()
    args[4]=args[0]*args[1]/(args[5]+np.dot(args[0],args[1]))
    args[4]=np.minimum(args[4],cfg.max_weight)
    a,old=original(*args,cfg,permissions);b,new=plan_orders(*args,cfg,permissions)
    np.testing.assert_array_equal(a,b)
    assert new.pop('budget_cycle_suppressed')==[]
    assert new==old
