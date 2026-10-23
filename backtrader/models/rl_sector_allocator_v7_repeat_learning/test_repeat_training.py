import sys
from pathlib import Path
sys.path.append(str(Path(__file__).resolve().parents[2]))
import numpy as np
import random
import torch
from models.rl_sector_allocator_v7_repeat_learning.repeat_training import RepeatedWindowEnv,validation_rng
from models.rl_sector_allocator_v7_repeat_learning.training import make_model,model_class
from models.rl_sector_allocator_v7_repeat_learning.test_environment import panel
from models.rl_sector_allocator_v7_repeat_learning.config import Config


def test_repeat_windows_reset_account_stay_chronological_and_reproduce():
    p=panel(65);cfg=Config(initial_exposure=0)
    histories=[]
    for _ in range(2):
        env=RepeatedWindowEnv(p,cfg,start=str(p.dates[0]),end=str(p.dates[-1]),window_days=16,record=True)
        try:
            for n in range(4):
                obs,info=env.reset(seed=11 if n==0 else None)
                assert info['nav']==cfg.initial_cash and info['exposure']==0
                assert not np.any(env.positions[0]['quantities'])
                before=info['date']
                _,_,_,_,after=env.step(np.zeros(p.n+1))
                assert after['date']>before
            h=env.episode_history
            assert [x['kind'] for x in h]==['full','random_window','random_window','full']
            assert h[0]['start']==h[3]['start']==p.dates[0]
            assert h[0]['end']==h[3]['end']==p.dates[-1]
            histories.append(h)
        finally:env.close()
    assert histories[0]==histories[1]


def test_checkpoint_load_does_not_reset_training_random_stream(tmp_path):
    torch.set_num_threads(1)
    p=panel(65);env=RepeatedWindowEnv(p,Config(initial_exposure=0),start=str(p.dates[0]),end=str(p.dates[-1]))
    try:
        model=make_model('lstm_ppo',env,11,'pnl_cost_2x');model.save(tmp_path/'checkpoint.zip')
        torch.manual_seed(937);np.random.seed(937);random.seed(937)
        before=torch.get_rng_state().clone();np_before=np.random.get_state();py_before=random.getstate()
        with validation_rng():
            loaded=model_class('lstm_ppo').load(tmp_path/'checkpoint.zip',device='cpu')
            assert not torch.equal(before,torch.get_rng_state())
        assert torch.equal(before,torch.get_rng_state())
        np.testing.assert_array_equal(np_before[1],np.random.get_state()[1])
        assert np_before[2:]==np.random.get_state()[2:] and py_before==random.getstate()
    finally:env.close()
