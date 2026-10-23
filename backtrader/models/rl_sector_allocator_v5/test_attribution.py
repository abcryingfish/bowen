from models.rl_sector_allocator_v5.attribution import adjustment_behavior,versus_hold
from models.rl_sector_allocator_v5.test_environment import panel


def test_add_and_reduce_use_decision_state():
    p=panel([10,9,11]);code=str(p.codes[0])
    positions=[dict(date=str(p.dates[i]),quantities=[2.],cost=[10.]) for i in (1,2)]
    orders=[dict(decision_date=str(p.dates[i]),code=code,side=side,value=100,commission=.03)
        for i,side in [(1,'buy'),(2,'sell')]]
    result=adjustment_behavior(p,orders,positions)['categories']
    assert result['add_while_down']['count']==1
    assert result['add_while_underwater']['count']==1
    assert result['reduce_while_profitable']['count']==1
    assert result['new_position']['count']==0
