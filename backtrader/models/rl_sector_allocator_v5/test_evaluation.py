import sys
from pathlib import Path
import numpy as np
import pytest
sys.path.append(str(Path(__file__).resolve().parents[2]))
from models.rl_sector_allocator_v5.evaluation import metrics
from models.rl_sector_allocator_v5.environment import action_weights
from models.rl_sector_allocator_v5.config import Config


def test_zero_action_preserves_current_weights():
    w=np.array([.1,.05,0,.1])
    np.testing.assert_allclose(action_weights(np.zeros(5),np.ones(4,bool),Config(),w),w,atol=1e-8)


def test_metrics_drawdown_net_cost_and_cash():
    ledger=[dict(date=d,nav=n,turnover=t) for d,n,t in zip(
        ['2022-01-03','2022-01-04','2022-02-01'],[100,110,99],[0,.1,.1])]
    positions=[dict(weights=[.1,.1]) for _ in ledger]
    orders=[dict(commission=.2,price=10.05,reference_price=10,size=2,value=20.1)]
    m=metrics(ledger,positions,orders,100)
    assert m['total_return']==pytest.approx(-.01)
    assert m['max_drawdown']==pytest.approx(.1)
    assert m['total_cost_to_initial']==pytest.approx(.003)
    assert m['monthly_win_rate']==.5 and m['invested_hhi']==pytest.approx(.5)
