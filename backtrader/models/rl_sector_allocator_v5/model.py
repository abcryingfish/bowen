"""整包校验、无隐式账户状态的推理，以及独立目录续训。"""
from dataclasses import replace
import json
from pathlib import Path
import random
import shutil
import numpy as np
import pandas as pd
import torch
from .config import Config
from .data import sha,write_json
from .environment import Panel,SectorEnv,action_weights
from .training import ENVIRONMENT_VERSION,REWARD_VERSION,model_class


def read(path):return json.loads(Path(path).read_text(encoding='utf-8'))


class PolicyBundle:
    def __init__(self,folder,overrides=None):
        self.folder=Path(folder)
        self.metadata=read(self.folder/'training_config.json');self.complete=read(self.folder/'complete.json')
        m=self.metadata
        if m['environment_version']!=ENVIRONMENT_VERSION or m['reward_version']!=REWARD_VERSION:
            raise ValueError('环境/奖励版本不匹配，旧模型不能直接套用当前执行语义')
        for name,key in [('feature_schema.json','feature_order_sha256'),('normalization.json','normalization_sha256')]:
            if sha(self.folder/name)!=m[key]:raise ValueError(f'{name}与训练时哈希不符')
        for name in ('selected','final'):
            if sha(self.folder/f'{name}.zip')!=self.complete[f'{name}_sha256']:raise ValueError(f'{name}模型哈希不符')
        # 仅关键数值执行语义必须完全一致；新报告/接口不会使模型失效。
        for name in ('environment.py','execution.py','policy.py','config.py'):
            if sha(Path(__file__).parent/name)!=m['source_hashes'][name]:raise ValueError(f'执行源码变化: {name}，需新版本验收')
        self.schema=read(self.folder/'feature_schema.json');self.normalization=read(self.folder/'normalization.json')
        self.codes=list(self.schema['codes']);self.n=len(self.codes)
        if self.n!=90 or len(set(self.codes))!=self.n or not all(c.startswith('881') for c in self.codes):raise ValueError('板块映射非法')
        self.config=replace(Config(**m['execution']),**(overrides or {}))
        self.config_changes={k:dict(trained=m['execution'][k],inference=v) for k,v in self.config.to_dict().items() if v!=m['execution'][k]}
        torch.set_num_threads(2)
        self.policy=model_class(m['algorithm']).load(self.folder/'selected.zip',device='cpu')
        if self.policy.observation_space.shape!=(3711,) or self.policy.action_space.shape!=(91,):raise ValueError('模型空间不匹配')

    def load_panel(self,dataset=None):
        path=Path(dataset or self.metadata['dataset']);manifest=read(path/'manifest.json')
        for name,key in [('feature_schema.json','feature_order_sha256'),('normalization.json','normalization_sha256')]:
            if sha(path/name)!=self.metadata[key]:raise ValueError(f'新数据的{name}与模型不兼容，禁止重新拟合标准化')
        if not read(path/'data_validation.json')['passed'] or sha(path/'panel.npz')!=manifest['data_sha256']:
            raise ValueError('数据未验收或哈希不符')
        panel=Panel(path)
        if list(panel.codes)!=self.codes:raise ValueError('数组板块顺序与schema不符')
        if Path(self.metadata['dataset']).resolve()==path.resolve() and manifest['data_sha256']!=self.metadata['data_sha256']:
            raise ValueError('冻结训练快照被改写')
        return panel

    @staticmethod
    def check_dates(panel,start,end):
        start=pd.Timestamp(start);end=pd.Timestamp(end)
        if pd.isna(start) or pd.isna(end) or start.tzinfo is not None or end.tzinfo is not None:raise ValueError('日期非法')
        start=start.normalize().strftime('%Y-%m-%d');end=end.normalize().strftime('%Y-%m-%d')
        if start>=end:raise ValueError('开始日期须早于结束日期')
        if start<panel.dates[0] or end>panel.dates[-1]:
            raise ValueError(f'请求区间超出快照{panel.dates[0]}至{panel.dates[-1]}，不能静默缩短回测')
        return start,end

    def observation(self,sector_frame,position_frame,market,account):
        """市场原始特征在此标准化；持仓/账户值采用schema已定义的相对单位。"""
        for frame,names in [(sector_frame,self.schema['sector_features']),(position_frame,self.schema['position_features'])]:
            if list(frame.index)!=self.codes or list(frame.columns)!=names:raise ValueError('特征或板块顺序错误')
        if list(market)!=self.schema['market_features'] or list(account)!=self.schema['account_features']:
            raise ValueError('市场/账户字段顺序错误')
        sector=sector_frame.to_numpy(float);dynamic=position_frame.to_numpy(float)
        if not np.isfinite(dynamic).all() or not np.isin(dynamic[:,-1],[0,1]).all():raise ValueError('持仓/有效性标记非法')
        valid=dynamic[:,-1].astype(bool)
        if not np.isfinite(sector[valid]).all():raise ValueError('有效板块缺少市场特征')
        weights=dynamic[:,0]
        if (weights<0).any() or weights.sum()>1+1e-6:raise ValueError('实际仓位非法')
        if not np.isclose(weights.sum(),account['exposure'],atol=1e-6) or not np.isclose(account['cash_ratio']+weights.sum(),1,atol=1e-6):
            raise ValueError('板块仓位与账户现金/敞口不一致')
        norm=self.normalization
        normalized=np.clip((sector-np.array(norm['sector_mean']))/np.array(norm['sector_std']),-norm['clip'],norm['clip'])
        normalized=np.nan_to_num(normalized,nan=0.,posinf=0.,neginf=0.)
        market_array=np.array(list(market.values()),float);account_array=np.array(list(account.values()),float)
        if not np.isfinite(market_array).all() or not np.isfinite(account_array).all():raise ValueError('账户/市场特征非有限')
        market_array=np.clip((market_array-np.array(norm['market_mean']))/np.array(norm['market_std']),-norm['clip'],norm['clip'])
        return np.clip(np.concatenate([np.column_stack([normalized,dynamic]).ravel(),market_array,account_array]),-100,100).astype('float32')

    def predict(self,observation,state=None,episode_start=None,deterministic=True):
        obs=np.asarray(observation,np.float32)
        if obs.shape!=(3711,) or not np.isfinite(obs).all() or (abs(obs)>100).any():raise ValueError('非法观测')
        if state is None and episode_start is not None and not np.asarray(episode_start).all() and self.metadata['algorithm']=='lstm_ppo':
            raise ValueError('LSTM连续推理必须传入上一记忆状态，或显式重置账户')
        return self.policy.predict(obs,state=state,episode_start=episode_start,deterministic=deterministic)

    def suggest(self,observation,date,state=None,episode_start=True,save_to=None):
        """只提议目标权重；真实成交/涨跌限制仍由BT执行。confidence不伪造概率。"""
        obs=np.asarray(observation,np.float32)
        action,new_state=self.predict(obs,state=state,episode_start=np.array([episode_start]))
        sectors=obs[:self.n*41].reshape(self.n,41);current=sectors[:,35].astype(float);valid=sectors[:,-1]>0.5
        target=action_weights(action,valid,self.config,current);delta=target-current
        rows=[dict(date=str(date),sector=code,current_weight=float(current[i]),target_weight=float(target[i]),
            delta_weight=float(delta[i]),signal='buy' if delta[i]>1e-8 else 'sell' if delta[i]<-1e-8 else 'hold',confidence=None)
            for i,code in enumerate(self.codes)]
        requested=float(abs(delta).sum());exposure=float(target.sum())
        account=dict(target_total_exposure=exposure,cash_weight=1-exposure,
            requested_turnover=requested,estimated_turnover=min(requested,self.config.turnover_limit),
            risk_level=float(np.clip(max(exposure/self.config.max_exposure,target.max()/self.config.max_weight,obs[-13]/self.config.drawdown_target),0,1)),
            rebalance_required=requested>1e-6,
            note='风险值为约束使用率，非亏损概率；换手为目标差估算，实际成交受价格/费用/过滤影响。')
        result=dict(date=str(date),sectors=rows,account=account,model_sha256=self.complete['selected_sha256'],
            environment_version=ENVIRONMENT_VERSION,feature_schema_sha256=self.metadata['feature_order_sha256'],
            normalization_sha256=self.metadata['normalization_sha256'],train_end=self.metadata['train_end'],
            config_changes=self.config_changes,mlflow=read(self.folder/'mlflow.json') if (self.folder/'mlflow.json').exists() else None)
        if save_to:
            folder=Path(save_to);folder.mkdir(parents=True,exist_ok=False)
            for name in ('feature_schema.json','normalization.json','training_config.json'):shutil.copy2(self.folder/name,folder/name)
            arrays=dict(observation=obs,action=action,episode_start=np.array([episode_start]))
            if state is not None:arrays.update(input_hidden=state[0],input_cell=state[1])
            if new_state is not None:arrays.update(output_hidden=new_state[0],output_cell=new_state[1])
            np.savez_compressed(folder/'inference.npz',**arrays);write_json(folder/'suggestion.json',result)
        return result,new_state


def continue_training(folder,output,steps=512,seed=71,log_mlflow=True):
    """从final优化器状态继续；新episode/独立目录，原模型与冻结评估不变。"""
    bundle=PolicyBundle(folder);panel=bundle.load_panel();out=Path(output)
    if not isinstance(steps,int) or steps<=0 or steps%bundle.metadata['n_steps']:
        raise ValueError('续训步数须为正且是n_steps的整数倍')
    out.mkdir(parents=True,exist_ok=False)
    for name in ('feature_schema.json','normalization.json','manifest.json','data_validation.json'):
        shutil.copy2(bundle.folder/name,out/name)
    shutil.copytree(Path(__file__).parent,out/'code',ignore=shutil.ignore_patterns('__pycache__'))
    cfg=dict(bundle.metadata);cfg.update(seed=seed,
        continuation_parent=str(bundle.folder),continuation_parent_sha256=bundle.complete['final_sha256'],
        continuation_steps=steps,continuation_new_episode=True,
        source_hashes={p.name:sha(p) for p in (out/'code').glob('*.py')})
    env=SectorEnv(panel,bundle.config,cfg['train_start'],cfg['train_end'],episode_days=cfg['episode_steps'])
    try:
        model=model_class(cfg['algorithm']).load(bundle.folder/'final.zip',env=env,device='cpu')
        prior_steps=model.num_timesteps;model.set_random_seed(seed)
        from stable_baselines3.common.logger import configure
        model.set_logger(configure(str(out/'optimization'),['csv']))
        model.learn(steps,reset_num_timesteps=False)
        if model.num_timesteps!=prior_steps+steps:raise RuntimeError('续训预算不一致')
        cfg.update(total_steps=model.num_timesteps,checkpoints=[model.num_timesteps],
            selection_rule='single_continuation_candidate_not_compared_to_frozen_parent')
        write_json(out/'training_config.json',cfg)
        model.save(out/'final.zip');shutil.copy2(out/'final.zip',out/'selected.zip')
        torch.save(dict(torch=torch.get_rng_state(),numpy=np.random.get_state(),python=random.getstate()),out/'rng_state.pt')
        from .evaluation import evaluate
        from .checks import validate_replay
        result=evaluate(panel,bundle.config,cfg['validation_start'],cfg['validation_end'],model,out/'validation')
        validate_replay(out/'validation',panel,bundle.config)
        done=dict(algorithm=cfg['algorithm'],execution=cfg['execution']['execution'],seed=seed,
            selected_steps=model.num_timesteps,validation=result,final_sha256=sha(out/'final.zip'),selected_sha256=sha(out/'selected.zip'),
            selection_note='本次续训仅一个候选；不代表优于父模型，不改变已冻结研究选择')
        write_json(out/'complete.json',done)
        replay=evaluate(panel,bundle.config,cfg['validation_start'],cfg['validation_end'],PolicyBundle(out))
        for key,value in result.items():
            if isinstance(value,(int,float)):np.testing.assert_allclose(replay[key],value,rtol=1e-9,atol=1e-9)
        done['reload_replay_passed']=True;write_json(out/'complete.json',done)
        if log_mlflow:
            from .archive import archive_continuation
            archive_continuation(out)
        return done
    finally:env.close()
