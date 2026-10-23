"""顺序首轮训练：只访问训练和2022验证，冻结后由另一入口评估留出段。"""
import argparse
from dataclasses import asdict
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
from stable_baselines3.common.callbacks import BaseCallback
from stable_baselines3.common.logger import configure
from sb3_contrib import RecurrentPPO
from .config import Config
from .data import DEST,sha,write_json
from .environment import Panel,SectorEnv
from .evaluation import evaluate
from .policy import SectorEncoder

ROOT=Path('D:/database/sector_rl/training_v5')
SEEDS=(11,29,47)
ENVIRONMENT_VERSION='bt_daily_v5_minimal_risk_relative_deadband'
REWARD_VERSION='net_log_dd_turnover_mean_exposure_v2'


class TrainingProgress(BaseCallback):
    def __init__(self,folder):
        super().__init__();self.folder=folder

    def _on_step(self):
        if self.num_timesteps%512==0:
            info=self.locals['infos'][0]
            write_json(self.folder/'progress.json',dict(steps=self.num_timesteps,date=info['date'],
                nav=info['nav'],exposure=info['exposure'],drawdown=info['drawdown']))
        return True


def selection_key(metrics):
    violation=max(0,metrics['max_drawdown']-.30)+max(0,.80-metrics['mean_exposure'])
    # 全部亏损时Calmar会偏爱更大的回撤（负数除以更大分母更接近0），不能作主排序。
    return (violation<=1e-12,-violation,metrics['total_return'],-metrics['max_drawdown'])


def model_class(algorithm):
    if algorithm=='ppo':return PPO
    if algorithm=='lstm_ppo':return RecurrentPPO
    raise ValueError(algorithm)


def make_model(algorithm,env,seed):
    policy_kwargs=dict(features_extractor_class=SectorEncoder,
        features_extractor_kwargs=dict(n_sectors=env.panel.n,sector_width=env.panel.features.shape[-1]+6),
        net_arch=dict(pi=[64],vf=[64]),log_std_init=-1.5)
    if algorithm=='lstm_ppo':policy_kwargs.update(lstm_hidden_size=64,n_lstm_layers=1,shared_lstm=False,enable_critic_lstm=True)
    model=model_class(algorithm)('MlpPolicy' if algorithm=='ppo' else 'MlpLstmPolicy',env,
        learning_rate=3e-4,n_steps=512,batch_size=128,n_epochs=5,gamma=.99,gae_lambda=.95,
        clip_range=.2,ent_coef=.002,vf_coef=.5,max_grad_norm=.5,seed=seed,device='cpu',
        policy_kwargs=policy_kwargs,verbose=0)
    with torch.no_grad():
        model.policy.action_net.bias[-1]=0.  # 零动作保持真实底仓，不默认每天重新配置。
        model.policy.log_std[-1]=float(np.log(.3))
    return model


def metadata(folder,panel,algorithm,seed,config):
    folder.mkdir(parents=True,exist_ok=False)
    source=Path(__file__).parent
    for name in ('feature_schema.json','normalization.json','manifest.json','data_validation.json'):
        shutil.copy2(Path(panel.path)/name,folder/name)
    code=folder/'code';code.mkdir()
    for path in source.glob('*.py'):shutil.copy2(path,code/path.name)
    versions={name:importlib.metadata.version(name) for name in
        ('numpy','pandas','torch','gymnasium','backtrader','stable-baselines3','sb3-contrib','mlflow')}
    git=subprocess.run(['git','rev-parse','HEAD'],capture_output=True,text=True)
    status=subprocess.run(['git','status','--porcelain'],capture_output=True,text=True,encoding='utf-8')
    manifest=json.loads((folder/'manifest.json').read_text(encoding='utf-8'))
    config_data=dict(algorithm=algorithm,seed=seed,execution=asdict(config),
        train_start='2017-01-01',train_end='2021-12-31',validation_start='2022-01-01',validation_end='2022-12-31',
        episode_steps=252,total_steps=8192,checkpoints=[4096,8192],dataset=panel.path,data_sha256=manifest['data_sha256'],
        environment_version=ENVIRONMENT_VERSION,reward_version=REWARD_VERSION,dependencies=versions,
        selection_rule='feasible_then_violation_then_total_return_then_lower_drawdown',
        action_schema='bounded_residual_sector_adjustments_with_exposure_delta',
        initial_exposure_action_mean=0.,initial_exposure_action_std=.3,
        git_commit=git.stdout.strip(),git_dirty=bool(status.stdout.strip()),
        source_hashes={p.name:sha(p) for p in code.glob('*.py')},
        learning_rate=.0003,n_steps=512,batch_size=128,n_epochs=5,gamma=.99,gae_lambda=.95,
        clip_range=.2,ent_coef=.002,vf_coef=.5,max_grad_norm=.5,log_std_init=-1.5,
        hidden_dim=128,policy_hidden=64,lstm_hidden=64 if algorithm=='lstm_ppo' else None,
        historical_reconstruction=True,evaluation_eligible=False,point_in_time_membership=False,
        close_fill_assumption='idealized_same_close' if config.execution=='close' else 'previous_decision_next_open',
        feature_order_sha256=sha(folder/'feature_schema.json'),normalization_sha256=sha(folder/'normalization.json'),
        continuation_note='final.zip保存策略/优化器；续训从新episode重置环境。rng_state.pt另存随机数状态。')
    write_json(folder/'training_config.json',config_data)


def train_one(panel,algorithm,mode,seed):
    cfg=Config(execution=mode);folder=ROOT/algorithm/mode/f'seed_{seed}'
    if (folder/'complete.json').exists():
        print(f'[跳过已完成] {folder}',flush=True);return json.loads((folder/'complete.json').read_text(encoding='utf-8'))
    metadata(folder,panel,algorithm,seed,cfg)
    env=SectorEnv(panel,cfg,episode_days=252);started=time.perf_counter();rows=[]
    try:
        model=make_model(algorithm,env,seed)
        model.set_logger(configure(str(folder/'optimization'),['csv']))
        for steps in (4096,8192):
            model.learn(total_timesteps=4096,reset_num_timesteps=steps==4096,progress_bar=False,callback=TrainingProgress(folder))
            name=f'checkpoint_{steps}.zip';model.save(folder/name)
            result=evaluate(panel,cfg,'2022-01-01','2022-12-31',model,folder/f'validation_{steps}')
            row=dict(steps=steps,model=name,metrics=result);rows.append(row)
            torch.save(dict(torch=torch.get_rng_state(),numpy=np.random.get_state(),python=random.getstate()),folder/f'rng_{steps}.pt')
            print(dict(algorithm=algorithm,execution=mode,seed=seed,steps=steps,
                validation_return=result['total_return'],validation_dd=result['max_drawdown'],
                exposure=result['mean_exposure'],seconds=time.perf_counter()-started),flush=True)
        model.save(folder/'final.zip')
        torch.save(dict(torch=torch.get_rng_state(),numpy=np.random.get_state(),python=random.getstate()),folder/'rng_state.pt')
        best=max(rows,key=lambda x:selection_key(x['metrics']))
        shutil.copy2(folder/best['model'],folder/'selected.zip')
        # 验证完整区间重载回放，而非只比较一个输出动作。
        loaded=model_class(algorithm).load(folder/'selected.zip',device='cpu')
        replay=evaluate(panel,cfg,'2022-01-01','2022-12-31',loaded)
        for k,v in best['metrics'].items():
            if isinstance(v,(int,float)) and not isinstance(v,bool):
                np.testing.assert_allclose(replay[k],v,rtol=1e-9,atol=1e-9)
        done=dict(algorithm=algorithm,execution=mode,seed=seed,selected_steps=best['steps'],
            validation=best['metrics'],checkpoints=rows,reload_replay_passed=True,
            selected_sha256=sha(folder/'selected.zip'),final_sha256=sha(folder/'final.zip'),seconds=time.perf_counter()-started)
        write_json(folder/'complete.json',done);return done
    finally:env.close()


def train(algorithm):
    torch.set_num_threads(2);torch.set_num_interop_threads(1)
    panel=Panel(DEST);rows=[]
    for mode in ('close','next_open'):
        for seed in SEEDS:rows.append(train_one(panel,algorithm,mode,seed))
    write_json(ROOT/algorithm/'summary.json',rows)
    selected={mode:max([r for r in rows if r['execution']==mode],key=lambda r:selection_key(r['validation'])) for mode in ('close','next_open')}
    write_json(ROOT/algorithm/'frozen_selection.json',selected)
    print(f'[阶段完成] {algorithm}: 6次训练、12检查点；2022选择冻结',flush=True)


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--algorithm',choices=['ppo','lstm_ppo'],required=True)
    train(parser.parse_args().algorithm)
