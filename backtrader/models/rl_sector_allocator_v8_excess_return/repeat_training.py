"""固定2019–2022反复训练；2023选检查点。与上一轮模型和输出隔离。"""
import argparse
from contextlib import contextmanager
import importlib.metadata
import json
import random
import shutil
import subprocess
import sys
import time
from pathlib import Path
import numpy as np
import torch
from stable_baselines3.common.callbacks import BaseCallback
from stable_baselines3.common.logger import configure
from .data import DEST,sha,write_json
from .config import Config
from .environment import Panel,SectorEnv
from .feature_config import POSITION_NAMES,POSITION_SCALES,ACCOUNT_SCALES,SECTOR_WIDTH,load_profile
from .training import make_model,model_class,selection_key,ENVIRONMENT_VERSION,REWARD_VERSION,ACCEPT_EXPOSURE
from .evaluation import evaluate
from .checks import validate_replay

ROOT=Path('D:/database/sector_rl/training_v8_excess_2019_2022')
OUT=Path('D:/database/sector_rl/evaluation_v8_excess_2019_2022')
STEPS=(8192,32768,65536,131072)
PROFILES={'next_open':'pnl_cost_2x','close':'pnl_cost_4x'}


def read(path):return json.loads(Path(path).read_text(encoding='utf-8'))


@contextmanager
def validation_rng():
    # SB3.load会重新设置全局随机种子；检查点验收不得重置正在训练的探索随机流。
    state=(torch.get_rng_state(),np.random.get_state(),random.getstate())
    try:yield
    finally:
        torch.set_rng_state(state[0]);np.random.set_state(state[1]);random.setstate(state[2])


class RepeatedWindowEnv(SectorEnv):
    """一轮完整区间、两轮随机连续窗口；仅reset时切换，窗口内时间严格递增。"""
    def __init__(self,panel,config=None,start='2019-01-01',end='2022-12-31',window_days=252,record=False):
        super().__init__(panel,config,start,end,record=record)
        self.window_days=window_days;self.episode_number=0;self.episode_history=[]

    def reset(self,seed=None,options=None):
        if seed is not None:self.episode_number=0;self.episode_history=[]
        self.episode_days=None if self.episode_number%3==0 else self.window_days
        obs,info=super().reset(seed=seed,options=options)
        self.episode_history.append(dict(episode=self.episode_number,
            kind='full' if self.episode_days is None else 'random_window',
            start=str(self.panel.dates[self.start_index]),end=str(self.panel.dates[self.end_index]),
            decision_start=info['date'],initial_exposure=info['exposure']))
        self.episode_number+=1
        assert self.first<=self.start_index<self.end_index<=self.last
        return obs,info


class RepeatProgress(BaseCallback):
    def __init__(self,folder,env):super().__init__();self.folder=folder;self.source_env=env;self.started=time.monotonic()
    def _on_step(self):
        info=self.locals['infos'][0]
        if not '2019-01-01'<=info['date']<='2022-12-31':raise RuntimeError('训练日期越界')
        if self.num_timesteps%1024==0:
            write_json(self.folder/'progress.json',dict(steps=self.num_timesteps,date=info['date'],nav=info['nav'],
                exposure=info['exposure'],drawdown=info['drawdown'],episodes=self.source_env.episode_number,
                elapsed_seconds=time.monotonic()-self.started))
            write_json(self.folder/'episode_history.json',self.source_env.episode_history)
        return True


def mark_acceptance(metrics):
    metrics=dict(metrics);metrics['exposure_accepted']=metrics['mean_exposure']>=ACCEPT_EXPOSURE
    metrics['risk_exposure_accepted']=metrics['exposure_accepted'] and metrics['drawdown_accepted']
    metrics['acceptance_exposure_target']=ACCEPT_EXPOSURE
    return metrics


def protocol():
    return dict(version='v8_excess_2019_2022_exposure70_v1',train=['2019-01-01','2022-12-31'],validation=['2023-01-01','2023-12-31'],
        checkpoints=list(STEPS),algorithm='lstm_ppo',seed=11,profiles=PROFILES,
        episode_schedule='one full training interval, then two random continuous 252-transition windows; repeat',
        initialization='new model, not warm-started; account and LSTM memory reset each episode',
        frozen_scaler='same historical 2017-2021 scaler as v6; no validation/post-2022 fit',
        selection='2023 only: exposure>=70% and maxDD<=30%, otherwise smallest violation, then net excess return versus BT initial equal hold',
        review=['2024-2025','2026-01_to_2026-08','2024-01_to_2026-08_continuous'],
        limitations='Single seed screening; later years previously seen; probabilities historically reconstructed; not blind OOS',
        acceptance_mean_exposure=.70,reward_exposure_target=.80,execution_version='v8_equal_weight_excess',benchmark='BT same initial allocation then hold, same costs',
        reward_version=REWARD_VERSION,production_promoted=False)


def train(mode):
    torch.set_num_threads(2);torch.set_num_interop_threads(1)
    cfg=Config(execution=mode);profile=PROFILES[mode];seed=11
    folder=ROOT/mode/f'seed_{seed}'
    if (folder/'complete.json').exists():raise ValueError('该训练已完成，请使用新实验目录，禁止覆盖')
    folder.mkdir(parents=True,exist_ok=False)
    panel=Panel(DEST);src=Path(__file__).parent;code=folder/'code';code.mkdir()
    for path in src.glob('*.py'):shutil.copy2(path,code/path.name)
    schema=read(DEST/'feature_schema.json');schema.update(position_features=POSITION_NAMES,
        account_features=['nav_return','cash_ratio','exposure','drawdown','max_drawdown','daily_return','return_5d','return_20d','portfolio_volatility','turnover_20d','concentration','realized_pnl','unrealized_pnl','days_since_peak','mean_exposure','observation_days','active_return','active_drawdown'],
        observation_width=panel.n*SECTOR_WIDTH+23,version=ENVIRONMENT_VERSION)
    write_json(folder/'feature_schema.json',schema)
    norm=read(DEST/'normalization.json')
    norm.update(position_scales=POSITION_SCALES.tolist(),account_scales=ACCOUNT_SCALES.tolist(),input_weights=load_profile(profile),
        input_weights_profile=profile,scale_origin='Historical v6 scaler frozen at 2021; fixed position/account scales unchanged',
        applying_weights='Fixed encoder buffers, identical training/inference')
    write_json(folder/'normalization.json',norm)
    meta=dict(algorithm='lstm_ppo',execution=cfg.to_dict(),profile=profile,input_weights=load_profile(profile),seed=seed,
        train_start='2019-01-01',train_end='2022-12-31',validation_start='2023-01-01',validation_end='2023-12-31',
        dataset=str(DEST),dataset_sha256=sha(DEST/'panel.npz'),environment_version=ENVIRONMENT_VERSION,reward_version=REWARD_VERSION,
        total_steps=STEPS[-1],checkpoints=list(STEPS),episode_schedule=protocol()['episode_schedule'],
        initialization='from_scratch',learning_rate=.0003,n_steps=512,batch_size=128,n_epochs=5,gamma=.99,gae_lambda=.95,
        clip_range=.2,ent_coef=.002,vf_coef=.5,max_grad_norm=.5,log_std_init=-1.5,
        feature_schema_sha256=sha(folder/'feature_schema.json'),normalization_sha256=sha(folder/'normalization.json'),
        source_hashes={p.name:sha(p) for p in code.glob('*.py')},
        git_commit=subprocess.run(['git','rev-parse','HEAD'],capture_output=True,text=True).stdout.strip(),
        source_snapshot_authoritative=True,python_runtime=sys.executable,
        dependencies={n:importlib.metadata.version(n) for n in ('torch','numpy','pandas','gymnasium','backtrader','stable-baselines3','sb3-contrib')},
        selection_rule=protocol()['selection'],historical_reconstruction=True,evaluation_eligible=False,later_periods_previously_seen=True)
    write_json(folder/'training_config.json',meta)
    env=RepeatedWindowEnv(panel,cfg);rows=[];started=time.monotonic()
    try:
        model=make_model('lstm_ppo',env,seed,profile)
        with torch.no_grad():model.policy.action_net.bias[-1]=0.;model.policy.log_std[-1]=float(np.log(.3))
        model.set_logger(configure(str(folder/'optimization'),['csv']))
        callback=RepeatProgress(folder,env);previous=0
        for steps in STEPS:
            print(dict(mode=mode,training_to=steps,profile=profile),flush=True)
            model.learn(steps-previous,reset_num_timesteps=previous==0,callback=callback)
            assert model.num_timesteps==steps
            for p in model.policy.parameters():assert torch.isfinite(p).all()
            model.save(folder/f'checkpoint_{steps}.zip')
            torch.save(dict(torch=torch.get_rng_state(),numpy=np.random.get_state(),python=random.getstate(),
                env_rng=env.np_random.bit_generator.state,episode_number=env.episode_number),folder/f'rng_{steps}.pt')
            dest=folder/f'validation_{steps}'
            with validation_rng():
                metrics=mark_acceptance(evaluate(panel,cfg,'2023-01-01','2023-12-31',model,dest))
                write_json(dest/'metrics.json',metrics)
                audit=validate_replay(dest,panel,cfg);write_json(dest/'audit.json',audit)
                loaded=model_class('lstm_ppo').load(folder/f'checkpoint_{steps}.zip',device='cpu')
                replay=mark_acceptance(evaluate(panel,cfg,'2023-01-01','2023-12-31',loaded))
                for key,value in metrics.items():
                    if isinstance(value,(int,float)) and not isinstance(value,bool):np.testing.assert_allclose(replay[key],value,rtol=1e-9,atol=1e-9)
            row=dict(steps=steps,metrics=metrics,reload_replay_passed=True,sha256=sha(folder/f'checkpoint_{steps}.zip'))
            rows.append(row);write_json(folder/'checkpoints.json',rows)
            write_json(folder/'episode_history.json',env.episode_history)
            print(dict(mode=mode,steps=steps,return_=metrics['total_return'],dd=metrics['max_drawdown'],
                exposure=metrics['mean_exposure'],accepted=metrics['risk_exposure_accepted'],
                episodes=env.episode_number,elapsed=round(time.monotonic()-started,1)),flush=True)
            previous=steps
        best=max(rows,key=lambda r:selection_key(r['metrics']))
        shutil.copy2(folder/f"checkpoint_{best['steps']}.zip",folder/'selected.zip')
        shutil.copy2(folder/f"checkpoint_{STEPS[-1]}.zip",folder/'final.zip')
        shutil.copy2(folder/f"rng_{STEPS[-1]}.pt",folder/'rng_state.pt')
        done=dict(algorithm='lstm_ppo',mode=mode,profile=profile,seed=seed,selected_steps=best['steps'],
            validation=best['metrics'],checkpoints=rows,selected_sha256=sha(folder/'selected.zip'),final_sha256=sha(folder/'final.zip'),
            reload_replay_passed=True,seconds=time.monotonic()-started,folder=str(folder))
        write_json(folder/'complete.json',done)
    finally:env.close()


def series():
    ROOT.mkdir(exist_ok=True);p=ROOT/'protocol.json'
    if p.exists():assert read(p)==protocol()
    else:write_json(p,protocol())
    rows=[]
    for mode in ('next_open','close'):
        folder=ROOT/mode/'seed_11';done=folder/'complete.json'
        if not done.exists():
            command=[sys.executable,'-u','-X','faulthandler','-c',
                "import sys,runpy;sys.path.append('backtrader');runpy.run_module('models.rl_sector_allocator_v8_excess_return.repeat_training',run_name='__main__')",'--mode',mode]
            result=subprocess.run(command)
            if result.returncode:raise RuntimeError(f'{mode}失败，停止后续训练: {result.returncode}')
        row=read(done);assert row['reload_replay_passed'];rows.append(row)
    write_json(ROOT/'summary.json',rows)
    print('Both execution modes trained and all checkpoints replay verified.',flush=True)


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--mode',choices=['next_open','close']);args=parser.parse_args()
    train(args.mode) if args.mode else series()
