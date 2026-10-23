"""可复用推理包：冻结schema/尺度/组权重/模型与执行版本一起加载。"""
import json
from pathlib import Path
import numpy as np
import torch
from .config import Config
from .data import sha,write_json
from .training import model_class,ENVIRONMENT_VERSION
from .feature_config import SECTOR_WIDTH,POSITION_NAMES,normalize_positions,ACCOUNT_SCALES,weight_vectors
from .constraints import constrained_weights


class PolicyBundle:
    def __init__(self,folder):
        self.folder=Path(folder)
        read=lambda name:json.loads((self.folder/name).read_text(encoding='utf-8'))
        self.metadata=read('training_config.json');self.complete=read('complete.json')
        self.schema=read('feature_schema.json');self.normalization=read('normalization.json')
        assert self.metadata['environment_version']==ENVIRONMENT_VERSION
        for file,key in [('feature_schema.json','feature_schema_sha256'),('normalization.json','normalization_sha256')]:
            if sha(self.folder/file)!=self.metadata[key]:raise ValueError('模型输入配置已变化: '+file)
        if sha(self.folder/'selected.zip')!=self.complete['selected_sha256']:raise ValueError('模型hash不匹配')
        for file in ('environment.py','execution.py','config.py','policy.py','cost_state.py','feature_config.py','constraints.py'):
            if sha(Path(__file__).with_name(file))!=self.metadata['source_hashes'][file]:raise ValueError('执行版本不匹配: '+file)
        self.config=Config(**self.metadata['execution']);self.codes=self.schema['codes'];self.n=len(self.codes)
        torch.set_num_threads(2)
        self.policy=model_class(self.metadata['algorithm']).load(self.folder/'selected.zip',device='cpu')
        if self.policy.observation_space.shape!=(self.n*SECTOR_WIDTH+25,):raise ValueError('模型输入维度不符')
        sector,extra=weight_vectors(self.metadata['input_weights'])
        np.testing.assert_allclose(self.policy.policy.features_extractor.sector_weights.cpu().numpy(),sector,rtol=0,atol=0)
        np.testing.assert_allclose(self.policy.policy.features_extractor.extra_weights.cpu().numpy(),extra,rtol=0,atol=0)

    def observation(self,sector_frame,position_frame,market,account):
        for frame,names in [(sector_frame,self.schema['sector_features']),(position_frame,POSITION_NAMES)]:
            if list(frame.index)!=self.codes or list(frame.columns)!=names:raise ValueError('板块或字段顺序错误')
        if list(market)!=self.schema['market_features'] or list(account)!=self.schema['account_features']:
            raise ValueError('账户/市场字段顺序错误')
        position=position_frame.to_numpy(float);raw=sector_frame.to_numpy(float)
        if not np.isfinite(position).all() or not np.isin(position[:,-1],[0,1]).all():raise ValueError('持仓状态非法')
        valid=position[:,-1]>0
        if not np.isfinite(raw[valid]).all():raise ValueError('有效板块缺少市场特征')
        weights=position[:,0]
        if np.any(weights<0) or weights.sum()>1+1e-6 or not np.isclose(weights.sum(),account['exposure'],atol=1e-6):raise ValueError('仓位与账户敞口不符')
        if not np.isclose(account['cash_ratio']+account['exposure'],1,atol=1e-6):raise ValueError('现金和敞口不闭合')
        norm=self.normalization
        sector=np.nan_to_num(np.clip((raw-norm['sector_mean'])/np.array(norm['sector_std']),-8,8),nan=0.)
        market_raw=np.array(list(market.values()),float);account_raw=np.array(list(account.values()),float)
        if not np.isfinite(market_raw).all() or not np.isfinite(account_raw).all():raise ValueError('账户或市场非有限')
        market_scaled=np.clip((market_raw-norm['market_mean'])/np.array(norm['market_std']),-8,8)
        return np.concatenate([np.column_stack([sector,normalize_positions(position)]).ravel(),market_scaled,
            np.clip(account_raw/ACCOUNT_SCALES,-8,8)]).astype('float32')

    def predict(self,obs,state=None,episode_start=None,deterministic=True):
        obs=np.asarray(obs,dtype=np.float32)
        if obs.shape!=(self.n*SECTOR_WIDTH+25,) or not np.isfinite(obs).all():raise ValueError('输入非法')
        if self.metadata['algorithm']=='lstm_ppo' and state is None and (episode_start is None or not np.asarray(episode_start).all()):
            raise ValueError('LSTM首次推理须显式episode_start，连续推理必须传记忆')
        return self.policy.predict(obs,state=state,episode_start=episode_start,deterministic=deterministic)

    def suggest(self,obs,date,state=None,episode_start=True,save_to=None):
        obs=np.asarray(obs,np.float32)
        action,new_state=self.predict(obs,state,np.array([episode_start]))
        model_action=np.asarray(action).copy()
        if self.config.action_mode=='discrete':action=np.asarray(action)-1
        sectors=obs[:self.n*SECTOR_WIDTH].reshape(self.n,SECTOR_WIDTH)
        current=sectors[:,35].astype(float)*.10
        buy=sectors[:,-4]<=0;sell=sectors[:,-3]<=0;mature=sectors[:,-2]<=0
        target=constrained_weights(action,sectors[:,-1]>.5,self.config,current,buy,sell,mature)
        if obs[-1]>.5:
            target=np.minimum(current,self.config.max_weight)
            target*=min(1.,self.config.risk_exposure/max(target.sum(),1e-12))
        requested=float(np.abs(target-current).sum())
        account=dict(target_total_exposure=float(target.sum()),cash_weight=float(1-target.sum()),
            requested_turnover=requested,estimated_turnover=min(requested,self.config.turnover_limit),
            risk_level=float(np.clip(max(target.sum()/self.config.max_exposure,target.max()/self.config.max_weight,
                float(obs[-len(ACCOUNT_SCALES)+3])*ACCOUNT_SCALES[3]/self.config.drawdown_target),0,1)),
            rebalance_required=requested>1e-6,
            note='目标不等于实际成交；风险值为约束使用率，非亏损概率。')
        result=dict(date=str(date),model_sha256=self.complete['selected_sha256'],profile=self.metadata['profile'],
            input_weights=self.metadata['input_weights'],train_end=self.metadata['train_end'],environment_version=ENVIRONMENT_VERSION,
            feature_schema_sha256=self.metadata['feature_schema_sha256'],normalization_sha256=self.metadata['normalization_sha256'],
            mlflow_run_id=json.loads((self.folder/'mlflow.json').read_text())['run_id'] if (self.folder/'mlflow.json').exists() else None,
            sectors=[dict(sector=code,current_weight=float(current[i]),target_weight=float(target[i]),
                delta_weight=float(target[i]-current[i]),signal='buy' if target[i]>current[i]+1e-8 else 'sell' if target[i]<current[i]-1e-8 else 'hold',confidence=None)
                for i,code in enumerate(self.codes)],
            account=account)
        if save_to:
            path=Path(save_to);path.mkdir(parents=True,exist_ok=False)
            arrays=dict(observation=obs,action=model_action,projected_direction=action,episode_start=np.array([episode_start]))
            if state is not None:arrays.update(input_hidden=state[0],input_cell=state[1])
            if new_state is not None:arrays.update(output_hidden=new_state[0],output_cell=new_state[1])
            np.savez_compressed(path/'inference.npz',**arrays)
            write_json(path/'result.json',result)
            for name in ('feature_schema.json','normalization.json','training_config.json'):
                __import__('shutil').copy2(self.folder/name,path/name)
        return result,new_state
