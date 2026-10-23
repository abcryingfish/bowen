import sys
from pathlib import Path
import numpy as np
import torch
import pytest
sys.path.append(str(Path(__file__).resolve().parents[2]))
from models.rl_sector_allocator_v5.training import make_model,model_class,selection_key
from models.rl_sector_allocator_v5.environment import SectorEnv
from models.rl_sector_allocator_v5.test_environment import panel
from models.rl_sector_allocator_v5.config import Config


@pytest.mark.parametrize('algorithm',['ppo','lstm_ppo'])
def test_policy_save_load_and_continue(tmp_path,algorithm):
    torch.set_num_threads(1)
    p=panel([[10.,20.]]*10);env=SectorEnv(p,Config(initial_exposure=0))
    try:
        model=make_model(algorithm,env,123);model.learn(512)
        obs,_=env.reset(seed=5)
        before,_=model.predict(obs,deterministic=True)
        model.save(tmp_path/'policy.zip')
        loaded=model_class(algorithm).load(tmp_path/'policy.zip',env=env,device='cpu')
        after,_=loaded.predict(obs,deterministic=True)
        np.testing.assert_array_equal(before,after)
        assert loaded.policy.optimizer.state_dict()['state']
        loaded.learn(512,reset_num_timesteps=False)
        assert loaded.num_timesteps==1024
        for parameter in loaded.policy.parameters():assert torch.isfinite(parameter).all()
    finally:env.close()


def test_selection_checks_both_exposure_and_drawdown():
    good=dict(max_drawdown=.25,mean_exposure=.82,calmar=.5,total_return=.1)
    low_exposure=dict(max_drawdown=.1,mean_exposure=.5,calmar=10,total_return=1)
    high_drawdown=dict(max_drawdown=.35,mean_exposure=.9,calmar=10,total_return=1)
    assert selection_key(good)>selection_key(low_exposure)
    assert selection_key(good)>selection_key(high_drawdown)


def test_negative_calmar_does_not_reward_larger_drawdown():
    small=dict(max_drawdown=.1,mean_exposure=.85,calmar=-.5,total_return=-.05)
    large=dict(max_drawdown=.2,mean_exposure=.85,calmar=-.25,total_return=-.05)
    assert selection_key(small)>selection_key(large)
