import sys
from pathlib import Path
sys.path.append(str(Path(__file__).resolve().parents[2]))
import numpy as np
import torch
import pytest
from models.rl_sector_allocator_v7_repeat_learning.training import make_model,model_class
from models.rl_sector_allocator_v7_repeat_learning.environment import SectorEnv
from models.rl_sector_allocator_v7_repeat_learning.test_environment import panel
from models.rl_sector_allocator_v7_repeat_learning.config import Config


@pytest.mark.parametrize('algorithm',['ppo','lstm_ppo'])
def test_training_reload_and_continue_preserves_input_weights(tmp_path,algorithm):
    torch.set_num_threads(1)
    env=SectorEnv(panel(),Config(initial_exposure=0))
    try:
        model=make_model(algorithm,env,123,'pnl_cost_2x');model.learn(512)
        obs,_=env.reset(seed=5);before,_=model.predict(obs,deterministic=True)
        model.save(tmp_path/'policy.zip')
        loaded=model_class(algorithm).load(tmp_path/'policy.zip',env=env,device='cpu')
        after,_=loaded.predict(obs,deterministic=True);np.testing.assert_array_equal(before,after)
        assert loaded.policy.optimizer.state_dict()['state']
        loaded.learn(512,reset_num_timesteps=False)
        assert loaded.num_timesteps==1024
        for p in loaded.policy.parameters():assert torch.isfinite(p).all()
        np.testing.assert_array_equal(loaded.policy.features_extractor.sector_weights.numpy(),model.policy.features_extractor.sector_weights.numpy())
    finally:env.close()
