"""成本状态及输入权重实验；固定训练预算，按2022选择，后期仅复核。"""
import argparse
import importlib.metadata
import json
from pathlib import Path
import random
import shutil
import subprocess
import time
import numpy as np
import torch
from stable_baselines3 import PPO
from sb3_contrib import RecurrentPPO
from stable_baselines3.common.callbacks import BaseCallback
from stable_baselines3.common.logger import configure
from .config import Config
from .data import DEST,sha,write_json
from .environment import Panel,SectorEnv
from .policy import SectorEncoder
from .feature_config import load_profile,weight_vectors,SECTOR_WIDTH,POSITION_NAMES,POSITION_SCALES,ACCOUNT_SCALES
from .evaluation import evaluate
from .checks import validate_replay

ROOT=Path('D:/database/sector_rl/training_v6_cost_state')
ENVIRONMENT_VERSION='bt_v6_cost_state_fixed_group_weights_v1'
REWARD_VERSION='net_log_dd_turnover_mean_exposure_v2'
PROFILES=('balanced','pnl_cost_2x','pnl_cost_4x')


def model_class(algorithm):
    if algorithm=='ppo':return PPO
    if algorithm=='lstm_ppo':return RecurrentPPO
    raise ValueError(algorithm)


def selection_key(metrics):
    violation=max(0,metrics['max_drawdown']-.30)+max(0,.80-metrics['mean_exposure'])
    return (violation<=1e-12,-violation,metrics['total_return'],-metrics['max_drawdown'])


def make_model(algorithm,env,seed,profile='balanced'):
    weights=load_profile(profile);sector,extra=weight_vectors(weights)
    kwargs=dict(features_extractor_class=SectorEncoder,
        features_extractor_kwargs=dict(n_sectors=env.panel.n,sector_width=SECTOR_WIDTH,sector_weights=sector,extra_weights=extra),
        net_arch=dict(pi=[64],vf=[64]),log_std_init=-1.5)
    if algorithm=='lstm_ppo':kwargs.update(lstm_hidden_size=64,n_lstm_layers=1,shared_lstm=False,enable_critic_lstm=True)
    return model_class(algorithm)('MlpPolicy' if algorithm=='ppo' else 'MlpLstmPolicy',env,
        learning_rate=3e-4,n_steps=512,batch_size=128,n_epochs=5,gamma=.99,gae_lambda=.95,
        clip_range=.2,ent_coef=.002,vf_coef=.5,max_grad_norm=.5,seed=seed,device='cpu',policy_kwargs=kwargs,verbose=0)


class Progress(BaseCallback):
    def __init__(self,folder):super().__init__();self.folder=folder
    def _on_step(self):
        if self.num_timesteps%512==0:
            info=self.locals['infos'][0]
            write_json(self.folder/'progress.json',dict(steps=self.num_timesteps,date=info['date'],
                nav=info['nav'],exposure=info['exposure'],drawdown=info['drawdown']))
        return True


def train_one(algorithm,mode,profile,seed):
    torch.set_num_threads(2);torch.set_num_interop_threads(1)
    cfg=Config(execution=mode);panel=Panel(DEST)
    folder=ROOT/algorithm/mode/profile/f'seed_{seed}'
    if (folder/'complete.json').exists():
        saved=json.loads((folder/'training_config.json').read_text(encoding='utf-8'))
        if saved['input_weights']!=load_profile(profile):
            raise ValueError('同名profile权重已修改，不能把旧模型当成新结果；请在新研究目录训练')
        print('Already complete: '+str(folder),flush=True);return
    folder.mkdir(parents=True,exist_ok=False)
    src=Path(__file__).parent;code=folder/'code';code.mkdir()
    for path in src.glob('*.py'):shutil.copy2(path,code/path.name)
    schema=json.loads((DEST/'feature_schema.json').read_text(encoding='utf-8'))
    schema['position_features']=POSITION_NAMES
    schema['observation_width']=panel.n*SECTOR_WIDTH+21
    schema['version']=ENVIRONMENT_VERSION
    write_json(folder/'feature_schema.json',schema)
    norm=json.loads((DEST/'normalization.json').read_text(encoding='utf-8'))
    norm.update(position_scales=POSITION_SCALES.tolist(),account_scales=ACCOUNT_SCALES.tolist(),
        input_weights=load_profile(profile),input_weights_profile=profile,
        scale_origin='Fixed economic units chosen before training; no validation/test fitting.',
        applying_weights='Fixed buffers in encoder, after clipping standardized inputs; train and inference identical.')
    write_json(folder/'normalization.json',norm)
    versions={name:importlib.metadata.version(name) for name in ('torch','numpy','pandas','gymnasium','backtrader','stable-baselines3','sb3-contrib')}
    git=subprocess.run(['git','rev-parse','HEAD'],capture_output=True,text=True)
    metadata=dict(algorithm=algorithm,execution=cfg.to_dict(),profile=profile,input_weights=load_profile(profile),seed=seed,
        train_start='2017-01-01',train_end='2021-12-31',validation_start='2022-01-01',validation_end='2022-12-31',
        dataset=str(DEST),dataset_sha256=sha(DEST/'panel.npz'),environment_version=ENVIRONMENT_VERSION,reward_version=REWARD_VERSION,
        total_steps=8192,checkpoints=[4096,8192],episode_steps=252,
        learning_rate=.0003,n_steps=512,batch_size=128,n_epochs=5,gamma=.99,gae_lambda=.95,
        clip_range=.2,ent_coef=.002,vf_coef=.5,max_grad_norm=.5,log_std_init=-1.5,
        feature_schema_sha256=sha(folder/'feature_schema.json'),normalization_sha256=sha(folder/'normalization.json'),
        source_hashes={p.name:sha(p) for p in code.glob('*.py')},git_commit=git.stdout.strip(),source_snapshot_authoritative=True,
        dependencies=versions,python_runtime=__import__('sys').executable,
        selection_rule='2022 only: feasible exposure>=80% and maxDD<=30%, otherwise smallest violation, then net return.',
        historical_reconstruction=True,evaluation_eligible=False,later_periods_previously_seen=True)
    write_json(folder/'training_config.json',metadata)
    env=SectorEnv(panel,cfg,episode_days=252);started=time.perf_counter();rows=[]
    try:
        model=make_model(algorithm,env,seed,profile)
        with torch.no_grad():
            model.policy.action_net.bias[-1]=0.
            model.policy.log_std[-1]=float(np.log(.3))
        model.set_logger(configure(str(folder/'optimization'),['csv']))
        for steps in (4096,8192):
            model.learn(4096,reset_num_timesteps=steps==4096,callback=Progress(folder))
            for parameter in model.policy.parameters():assert torch.isfinite(parameter).all()
            model.save(folder/f'checkpoint_{steps}.zip')
            result=evaluate(panel,cfg,'2022-01-01','2022-12-31',model,folder/f'validation_{steps}')
            audit=validate_replay(folder/f'validation_{steps}',panel,cfg)
            write_json(folder/f'validation_{steps}'/'audit.json',audit)
            rows.append(dict(steps=steps,model=f'checkpoint_{steps}.zip',metrics=result))
            print(dict(algorithm=algorithm,mode=mode,profile=profile,seed=seed,steps=steps,
                return_=result['total_return'],dd=result['max_drawdown'],exposure=result['mean_exposure'],
                elapsed=round(time.perf_counter()-started,1)),flush=True)
        best=max(rows,key=lambda r:selection_key(r['metrics']))
        model.save(folder/'final.zip');shutil.copy2(folder/best['model'],folder/'selected.zip')
        torch.save(dict(torch=torch.get_rng_state(),numpy=np.random.get_state(),python=random.getstate()),folder/'rng_state.pt')
        loaded=model_class(algorithm).load(folder/'selected.zip',device='cpu')
        replay=evaluate(panel,cfg,'2022-01-01','2022-12-31',loaded)
        for key,value in best['metrics'].items():
            if isinstance(value,(int,float)) and not isinstance(value,bool):np.testing.assert_allclose(replay[key],value,atol=1e-9,rtol=1e-9)
        done=dict(algorithm=algorithm,mode=mode,profile=profile,seed=seed,selected_steps=best['steps'],
            validation=best['metrics'],checkpoints=rows,selected_sha256=sha(folder/'selected.zip'),final_sha256=sha(folder/'final.zip'),
            reload_replay_passed=True,seconds=time.perf_counter()-started,folder=str(folder))
        write_json(folder/'complete.json',done)
    finally:env.close()


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--algorithm',choices=['ppo','lstm_ppo'],required=True)
    parser.add_argument('--mode',choices=['close','next_open'],required=True);parser.add_argument('--profile',choices=PROFILES,required=True)
    parser.add_argument('--seed',type=int,required=True);args=parser.parse_args()
    train_one(args.algorithm,args.mode,args.profile,args.seed)
