"""板块共享特征编码；PPO接MLP，RecurrentPPO再接组合级LSTM。"""
import torch
from torch import nn
from stable_baselines3.common.torch_layers import BaseFeaturesExtractor


class SectorEncoder(BaseFeaturesExtractor):
    def __init__(self,observation_space,n_sectors=90,sector_width=54,features_dim=128,sector_weights=None,extra_weights=None):
        super().__init__(observation_space,features_dim)
        self.n_sectors=n_sectors;self.sector_width=sector_width
        self.sector=nn.Sequential(nn.Linear(sector_width,16),nn.Tanh(),nn.Linear(16,8),nn.Tanh())
        extra=observation_space.shape[0]-n_sectors*sector_width
        self.register_buffer('sector_weights',torch.tensor(sector_weights if sector_weights is not None else [1.]*sector_width,dtype=torch.float32))
        self.register_buffer('extra_weights',torch.tensor(extra_weights if extra_weights is not None else [1.]*extra,dtype=torch.float32))
        self.combine=nn.Sequential(nn.Linear(n_sectors*8+extra,features_dim),nn.Tanh())

    def forward(self,observations):
        count=self.n_sectors*self.sector_width
        sectors=observations[:,:count].reshape(-1,self.n_sectors,self.sector_width)
        encoded=self.sector(sectors*self.sector_weights)
        # valid在每板块末列；无效市场输入不形成伪造信号。
        encoded=encoded*sectors[:,:,-1:]
        return self.combine(torch.cat([encoded.flatten(1),observations[:,count:]*self.extra_weights],dim=1))
