"""重复学习研究的固定网络与选择标准；验收平均仓位70%，奖励目标仍80%。"""
import numpy as np
from stable_baselines3 import PPO
from sb3_contrib import RecurrentPPO
from .policy import SectorEncoder
from .feature_config import load_profile,weight_vectors,SECTOR_WIDTH
ENVIRONMENT_VERSION='bt_v11_execution_repair_v1'
REWARD_VERSION='excess_log_initial20_hold_dd_turnover_exposure_mature_cf_v1'
ACCEPT_EXPOSURE=.70

def model_class(algorithm):
    if algorithm=='ppo':return PPO
    if algorithm=='lstm_ppo':return RecurrentPPO
    raise ValueError(algorithm)

def selection_key(metrics):
    violation=max(0,metrics['max_drawdown']-.30)+max(0,ACCEPT_EXPOSURE-metrics['mean_exposure'])
    return (violation<=1e-12,-violation,metrics['excess_total_return'],-metrics['max_drawdown'])

def make_model(algorithm,env,seed,profile='balanced',gamma=.995):
    weights=load_profile(profile);sector,extra=weight_vectors(weights)
    kwargs=dict(features_extractor_class=SectorEncoder,
        features_extractor_kwargs=dict(n_sectors=env.panel.n,sector_width=SECTOR_WIDTH,sector_weights=sector,extra_weights=extra),
        net_arch=dict(pi=[64],vf=[64]),log_std_init=-1.5)
    if algorithm=='lstm_ppo':kwargs.update(lstm_hidden_size=64,n_lstm_layers=1,shared_lstm=False,enable_critic_lstm=True)
    return model_class(algorithm)('MlpPolicy' if algorithm=='ppo' else 'MlpLstmPolicy',env,
        learning_rate=3e-5,n_steps=512,batch_size=128,n_epochs=5,gamma=gamma,gae_lambda=.95,
        clip_range=.2,target_kl=.025,ent_coef=.0002,vf_coef=.5,max_grad_norm=.5,seed=seed,device='cpu',policy_kwargs=kwargs,verbose=0)
