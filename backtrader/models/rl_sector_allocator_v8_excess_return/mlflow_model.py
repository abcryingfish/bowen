"""显式传递LSTM状态的MLflow模型；批次中的账户互不共享记忆。"""
import hashlib
import json
from pathlib import Path
import mlflow.pyfunc
import numpy as np
import torch
from stable_baselines3 import PPO
from sb3_contrib import RecurrentPPO


def digest(path):return hashlib.sha256(Path(path).read_bytes()).hexdigest()


class SectorPolicyModel(mlflow.pyfunc.PythonModel):
    def load_context(self,context):
        folder=Path(context.artifacts['bundle'])
        self.config=json.loads((folder/'training_config.json').read_text(encoding='utf-8'))
        done=json.loads((folder/'complete.json').read_text(encoding='utf-8'))
        if digest(folder/'selected.zip')!=done['selected_sha256']:raise ValueError('模型哈希不符')
        for name,key in [('feature_schema.json','feature_schema_sha256'),('normalization.json','normalization_sha256')]:
            if digest(folder/name)!=self.config[key]:raise ValueError(f'{name}与训练记录不符')
        if self.config['environment_version']!='bt_v8_equal_weight_excess_v1':raise ValueError('非v8等权超额收益执行语义')
        source=folder/('training_source' if (folder/'training_source').is_dir() else 'code')
        for name in ('environment.py','execution.py','config.py','policy.py','cost_state.py','feature_config.py'):
            expected=self.config['source_hashes'][name]
            if digest(source/name)!=expected or digest(Path(__file__).with_name(name))!=expected:
                raise ValueError('模型包执行源码与训练版本不一致: '+name)
        self.recurrent=self.config['algorithm']=='lstm_ppo'
        torch.set_num_threads(2)
        self.policy=(RecurrentPPO if self.recurrent else PPO).load(folder/'selected.zip',device='cpu')
        from .feature_config import weight_vectors
        sector,extra=weight_vectors(self.config['input_weights'])
        encoder=self.policy.policy.features_extractor
        np.testing.assert_allclose(encoder.sector_weights.cpu().numpy(),sector,rtol=0,atol=0)
        np.testing.assert_allclose(encoder.extra_weights.cpu().numpy(),extra,rtol=0,atol=0)

    def predict(self,context,model_input,params=None):
        obs=np.asarray(model_input['observation'],np.float32)
        hidden=np.asarray(model_input['hidden'],np.float32);cell=np.asarray(model_input['cell'],np.float32)
        start=np.asarray(model_input['episode_start'],bool)
        if obs.ndim!=2 or obs.shape[1:]!=self.policy.observation_space.shape:raise ValueError('观测维数错误')
        n=len(obs)
        if hidden.shape!=(n,1,64) or cell.shape!=hidden.shape or start.shape!=(n,):raise ValueError('LSTM状态/重置标志形状错误')
        if not all(np.isfinite(x).all() for x in (obs,hidden,cell)):raise ValueError('观测/记忆非有限')
        if np.any(abs(obs)>100):raise ValueError('观测须按训练schema构造并裁剪')
        state=(hidden.transpose(1,0,2),cell.transpose(1,0,2)) if self.recurrent else None
        action,state=self.policy.predict(obs,state=state,episode_start=start,deterministic=True)
        if self.recurrent:hidden,cell=(x.transpose(1,0,2).astype('float32') for x in state)
        else:hidden=np.zeros_like(hidden);cell=np.zeros_like(cell)
        return dict(action=action.astype('float32'),hidden=hidden,cell=cell)
