"""逐阶段执行：核验→普通约束模型→反事实奖励模型→多种子→后期冻结复核。"""
import argparse
from dataclasses import replace
from datetime import datetime
import importlib.metadata
import json
from pathlib import Path
import random
import shutil
import sys
import time
import subprocess
import numpy as np
import pandas as pd
import torch
import mlflow
from stable_baselines3.common.callbacks import BaseCallback,CallbackList
from stable_baselines3.common.logger import configure
from .environment import Panel,SectorEnv
from .config import Config
from .training import make_model,model_class,selection_key,ENVIRONMENT_VERSION,REWARD_VERSION
from .feature_config import POSITION_NAMES,POSITION_SCALES,ACCOUNT_SCALES,SECTOR_WIDTH,load_profile
from .data import DEST,EVAL_DEST,write_json,sha
from .evaluation import evaluate
from .checks import validate_replay
from .counterfactual import CounterfactualCallback,compare_event
from .archive_helpers import TRACKING,numeric,verify
from .mlflow_model import SectorPolicyModel

ROOT=Path('D:/database/sector_rl/research_v11_execution_repair')
EXPERIMENT='881板块RL_v10_20板块周期仓位与调仓价值'
SEEDS=(11,29,47)
STEPS=(8192,16384)

def read(p):return json.loads(Path(p).read_text(encoding='utf-8'))

class WindowEnv(SectorEnv):
    def __init__(self,panel,cfg):
        super().__init__(panel,cfg,'2019-01-01','2022-12-31',record=True)
        self.episode_number=0;self.history=[]
    def reset(self,seed=None,options=None):
        self.episode_days=None if self.episode_number%3==0 else 252
        obs,info=super().reset(seed=seed,options=options)
        self.history.append(dict(start=str(self.panel.dates[self.start_index]),end=str(self.panel.dates[self.end_index])))
        self.episode_number+=1
        return obs,info

class Progress(BaseCallback):
    def __init__(self,folder,env,rid):super().__init__();self.folder=folder;self.source=env;self.rid=rid
    def _on_step(self):
        info=self.locals['infos'][0]
        assert '2019-01-01'<=info['date']<='2022-12-31'
        if self.num_timesteps%512==0:
            record=dict(steps=self.num_timesteps,date=info['date'],nav=info['nav'],exposure=info['exposure'],episodes=self.source.episode_number)
            write_json(self.folder/'progress.json',record)
            client=mlflow.MlflowClient();client.log_metric(self.rid,'training_steps',self.num_timesteps,step=self.num_timesteps)
            print(dict(folder=self.folder.name,**record),flush=True)
        return True

def behavior_audit(folder,panel,cfg):
    result=validate_replay(folder,panel,cfg)
    orders=pd.read_parquet(Path(folder)/'orders.parquet');positions=pd.read_parquet(Path(folder)/'positions.parquet')
    quantity={};entries={};previous={};ordinary=0;risk=0
    max_count=max(np.count_nonzero(np.asarray(q)>1e-10) for q in positions.quantities)
    assert max_count<=cfg.max_positions
    for o in orders.to_dict('records'):
        code=o['code'];gi=int(np.searchsorted(panel.dates,o['date']));side=1 if o['side']=='buy' else -1
        isrisk=o['risk_size']>1e-9;risk+=isrisk
        if o['phase']=='policy' and not isrisk:
            ordinary+=1
            if code in previous:
                last,sign=previous[code]
                assert gi-last>=(cfg.reverse_cooldown if side!=sign else cfg.same_direction_cooldown)
        if quantity.get(code,0)<=1e-8:entries[code]=pd.Timestamp(o['date'])
        quantity[code]=quantity.get(code,0)+side*o['size']
        if quantity[code]<=1e-8 and not isrisk:
            assert pd.Timestamp(o['date'])>=entries[code]+pd.DateOffset(months=cfg.minimum_hold_months)
        previous[code]=(gi,side)
    result.update(max_positions=max_count,ordinary_orders=ordinary,risk_orders=int(risk),cooldown_and_month_passed=True)
    write_json(Path(folder)/'audit.json',result)
    return result

def save_schema(folder,panel,cfg,algorithm,seed,cf):
    source=Path(__file__).parent
    code=folder/'code';code.mkdir()
    for p in source.glob('*.py'):shutil.copy2(p,code/p.name)
    schema=read(DEST/'feature_schema.json')
    schema['account_features']+=['active_return','active_drawdown','available_slot_ratio','risk_mode']
    schema.update(position_features=POSITION_NAMES,observation_width=panel.n*SECTOR_WIDTH+25,version=ENVIRONMENT_VERSION)
    write_json(folder/'feature_schema.json',schema)
    norm=read(DEST/'normalization.json');norm.update(position_scales=POSITION_SCALES.tolist(),account_scales=ACCOUNT_SCALES.tolist(),input_weights=load_profile('balanced'))
    write_json(folder/'normalization.json',norm)
    meta=dict(algorithm=algorithm,execution=cfg.to_dict(),profile='balanced',input_weights=load_profile('balanced'),seed=seed,
        train_start='2019-01-01',train_end='2022-12-31',validation_start='2023-01-01',validation_end='2023-12-31',
        dataset=str(DEST),dataset_sha256=sha(DEST/'panel.npz'),environment_version=ENVIRONMENT_VERSION,reward_version=REWARD_VERSION,
        gamma=.995,counterfactual=cf,total_steps=STEPS[-1],checkpoints=STEPS,
        optimizer=dict(learning_rate=.00003,target_kl=.025,n_steps=512,batch_size=128,n_epochs=5,gae_lambda=.95,clip_range=.2,ent_coef=.0002,vf_coef=.5,max_grad_norm=.5),
        feature_schema_sha256=sha(folder/'feature_schema.json'),normalization_sha256=sha(folder/'normalization.json'),
        source_hashes={p.name:sha(p) for p in code.glob('*.py')},source_snapshot_authoritative=True,
        git_commit=subprocess.run(['git','rev-parse','HEAD'],capture_output=True,text=True).stdout.strip(),
        dependencies={n:importlib.metadata.version(n) for n in ('torch','numpy','pandas','gymnasium','backtrader','stable-baselines3','sb3-contrib')},
        historical_reconstruction=True,later_periods_previously_seen=True,production_promoted=False,
        selection='2023 exposure>=70%, DD<=30%, then excess vs same initial20 hold; no later-period selection')
    write_json(folder/'training_config.json',meta)
    return meta

def train(algorithm,mode,seed,cf):
    key=f'{algorithm}_{mode}_seed{seed}_cf{int(cf)}';folder=ROOT/'training'/key
    if (folder/'complete.json').exists() and read(folder/'complete.json').get('load_verified'):return read(folder/'complete.json')
    if folder.exists():
        archived=folder.with_name(key+'_interrupted_'+datetime.now().strftime('%Y%m%d%H%M%S'))
        intended=(ROOT/'training').resolve()
        if folder.resolve().parent!=intended or archived.resolve().parent!=intended:raise ValueError('中断目录归档路径越界')
        previous_run=folder/'mlflow.json'
        if previous_run.exists():
            client=mlflow.MlflowClient(tracking_uri=TRACKING);old_id=read(previous_run)['run_id']
            client.set_tag(old_id,'interrupted_reason','incomplete verified bundle; archived and restarted from original seed')
            if client.get_run(old_id).info.status=='RUNNING':client.set_terminated(old_id,status='KILLED')
        folder.rename(archived)
    folder.mkdir(parents=True,exist_ok=False)
    cfg=Config(execution=mode,action_mode='discrete',counterfactual_weight=.1 if cf else 0.,counterfactual_tolerance=.00001)
    panel=Panel(DEST);meta=save_schema(folder,panel,cfg,algorithm,seed,cf)
    mlflow.set_tracking_uri(TRACKING);mlflow.set_experiment(EXPERIMENT)
    parent=read(ROOT/'mlflow.json')
    with mlflow.start_run(run_name=key,tags={'mlflow.parentRunId':parent['run_id'],'phase':'training','production_promoted':'false'}) as run:
        rid=run.info.run_id;write_json(folder/'mlflow.json',dict(run_id=rid,experiment_id=run.info.experiment_id))
        mlflow.log_params(dict(algorithm=algorithm,mode=mode,seed=seed,cf_weight=cfg.counterfactual_weight,gamma=.995,steps=STEPS[-1],train='2019-2022',validation='2023',**cfg.to_dict()))
        mlflow.log_params({'optimizer_'+k:v for k,v in meta['optimizer'].items()})
        env=WindowEnv(panel,cfg);rows=[];started=time.monotonic()
        try:
            model=make_model(algorithm,env,seed,'balanced',gamma=.995)
            if hasattr(model.policy,'log_std'):
                with torch.no_grad():model.policy.action_net.bias[-1]=0.;model.policy.log_std[-1]=np.log(.3)
            model.set_logger(configure(str(folder/'optimization'),['csv']))
            cfc=CounterfactualCallback(env,seed);callback=CallbackList([cfc,Progress(folder,env,rid)])
            previous=0
            for steps in STEPS:
                model.learn(steps-previous,reset_num_timesteps=previous==0,callback=callback)
                model.save(folder/f'checkpoint_{steps}.zip')
                write_json(folder/'counterfactual_training.json',cfc.records);write_json(folder/'episodes.json',env.history)
                rng=(torch.get_rng_state(),np.random.get_state(),random.getstate())
                try:
                    path=folder/f'validation_{steps}'
                    m=evaluate(panel,cfg,'2023-01-01','2023-12-31',model,path)
                    m['exposure_accepted']=m['mean_exposure']>=.7;m['risk_exposure_accepted']=m['exposure_accepted'] and m['drawdown_accepted']
                    audit=behavior_audit(path,panel,cfg)
                    loaded=model_class(algorithm).load(folder/f'checkpoint_{steps}.zip',device='cpu')
                    check=evaluate(panel,cfg,'2023-01-01','2023-12-31',loaded)
                    for metric in ('total_return','max_drawdown','mean_exposure','excess_total_return'):
                        np.testing.assert_allclose(m[metric],check[metric],atol=1e-10,rtol=1e-10)
                finally:torch.set_rng_state(rng[0]);np.random.set_state(rng[1]);random.setstate(rng[2])
                rows.append(dict(steps=steps,metrics=m,audit=audit));write_json(folder/'checkpoints.json',rows)
                mlflow.log_metrics(numeric(m,'validation_'),step=steps)
                mlflow.log_artifacts(str(path),f'validation/{steps}')
                print(dict(key=key,steps=steps,validation_return=m['total_return'],exposure=m['mean_exposure'],excess=m['excess_total_return']),flush=True)
                previous=steps
            best=max(rows,key=lambda r:selection_key(r['metrics']))
            shutil.copy2(folder/f"checkpoint_{best['steps']}.zip",folder/'selected.zip')
            shutil.copy2(folder/f'checkpoint_{STEPS[-1]}.zip',folder/'final.zip')
            torch.save(dict(torch=torch.get_rng_state(),numpy=np.random.get_state(),python=random.getstate()),folder/'rng_state.pt')
            done=dict(key=key,algorithm=algorithm,mode=mode,seed=seed,cf=cf,folder=str(folder),selected_steps=best['steps'],
                validation=best['metrics'],selected_sha256=sha(folder/'selected.zip'),final_sha256=sha(folder/'final.zip'),
                seconds=time.monotonic()-started,counterfactual_events=len(cfc.records),run_id=rid)
            write_json(folder/'complete.json',done)
            from .model import PolicyBundle
            bundle=PolicyBundle(folder)
            mlflow.log_artifacts(str(folder),'training_bundle')
            # 模型包可独立加载；显式记忆输入输出适用于PPO和LSTM。
            from mlflow.models import ModelSignature
            from mlflow.types import Schema,TensorSpec
            import tempfile
            width=panel.n*SECTOR_WIDTH+25
            signature=ModelSignature(inputs=Schema([TensorSpec(np.dtype('float32'),(-1,width),'observation'),TensorSpec(np.dtype('float32'),(-1,1,64),'hidden'),TensorSpec(np.dtype('float32'),(-1,1,64),'cell'),TensorSpec(np.dtype('bool'),(-1,),'episode_start')]),outputs=Schema([TensorSpec(np.dtype('float32'),(-1,panel.n+1),'action'),TensorSpec(np.dtype('float32'),(-1,1,64),'hidden'),TensorSpec(np.dtype('float32'),(-1,1,64),'cell')]))
            with tempfile.TemporaryDirectory(prefix='rl_v9_') as tmp:
                modules=Path(tmp)/'models';modules.mkdir();(modules/'__init__.py').write_text('')
                shutil.copytree(Path(__file__).parent,modules/Path(__file__).parent.name,ignore=shutil.ignore_patterns('__pycache__','test_*.py'))
                logged=mlflow.pyfunc.log_model(name='position_policy',python_model=SectorPolicyModel(),artifacts={'bundle':str(folder)},code_paths=[str(modules)],signature=signature,
                    pip_requirements=['mlflow','numpy','pandas','torch','gymnasium','stable-baselines3','sb3-contrib','backtrader','pyarrow'])
            verify(mlflow.pyfunc.load_model(logged.model_uri),folder,width)
            done.update(model_uri=logged.model_uri,load_verified=True);write_json(folder/'complete.json',done)
            mlflow.log_dict(done,'completion.json')
            return done
        finally:env.close()

def initialize():
    ROOT.mkdir(exist_ok=True);mlflow.set_tracking_uri(TRACKING);mlflow.set_experiment(EXPERIMENT)
    protocol=dict(train='2019-2022',validation='2023',steps=STEPS,seeds=SEEDS,
        sequence='repaired minimum opening; categorical reduce/hold/add: next_open PPO/LSTM seed11 noCF then CF, winner seeds29/47 both rewards, close winner seed11 both rewards',
        selection='aggregate three seeds on 2023; no validation-end retraining on post2023',
        post_review='2024-2025,2026-01..08,2024..2026-08 continuous; all seeds published, not blind',
        cf='one matured event per512 rollout, 20-day frozen policy branches; return penalty to original action; no cross-boundary data',
        config=Config(action_mode='discrete',counterfactual_tolerance=.00001).to_dict())
    path=ROOT/'protocol.json'
    if path.exists():assert read(path)==json.loads(json.dumps(protocol))
    else:write_json(path,protocol)
    if not (ROOT/'mlflow.json').exists():
        with mlflow.start_run(run_name='20板块周期仓位_分阶段训练与冻结验收') as run:
            write_json(ROOT/'mlflow.json',dict(run_id=run.info.run_id,experiment_id=run.info.experiment_id))
            mlflow.log_dict(protocol,'protocol.json')

def main():
    torch.set_num_threads(2);torch.set_num_interop_threads(1)
    parser=argparse.ArgumentParser();parser.add_argument('--train',nargs=4);args=parser.parse_args()
    if args.train:
        a,m,s,c=args.train;train(a,m,int(s),bool(int(c)));return
    initialize();rows=[]
    def launch(a,m,s,c):
        command=[sys.executable,'-u','-c',"import sys,runpy;sys.path.append('backtrader');runpy.run_module('models.rl_sector_allocator_v11_execution_repair.research',run_name='__main__')",'--train',a,m,str(s),str(int(c))]
        subprocess.run(command,check=True)
        row=read(ROOT/'training'/f'{a}_{m}_seed{s}_cf{int(c)}'/'complete.json');assert row['load_verified'];rows.append(row)
        write_json(ROOT/'training_summary.json',rows)
    for cf in (False,True):
        for algorithm in ('ppo','lstm_ppo'):launch(algorithm,'next_open',11,cf)
    scores={a:(sum(selection_key(r['validation'])[0] for r in rows if r['algorithm']==a),np.mean([selection_key(r['validation'])[1] for r in rows if r['algorithm']==a]),np.mean([r['validation']['excess_total_return'] for r in rows if r['algorithm']==a])) for a in ('ppo','lstm_ppo')}
    winner=max(scores,key=scores.get);write_json(ROOT/'algorithm_selection_2023.json',dict(algorithm=winner,scores=scores))
    for mode,seeds in [('next_open',(29,47)),('close',(11,))]:
        for seed in seeds:
            for cf in (False,True):launch(winner,mode,seed,cf)
    write_json(ROOT/'training_complete.json',dict(models=len(rows),algorithm=winner))
    from .review import run
    run()

if __name__=='__main__':main()
