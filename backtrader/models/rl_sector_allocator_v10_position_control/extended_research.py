"""仅据2023触发的预声明充分探索补充实验，不读取后期回测。"""
import json
import sys
import subprocess
from dataclasses import replace
from pathlib import Path
import numpy as np
import torch
from . import research as base
from .counterfactual import CounterfactualCallback
from .data import write_json


class FourEvents(CounterfactualCallback):
    def _on_rollout_end(self):
        for _ in range(4):
            count=len(self.records)
            super()._on_rollout_end()
            if len(self.records)==count:break
            index=self.records[-1]['rollout_index']
            self.samples=[r for r in self.samples if r['index']!=index]


def train(algorithm):
    root=base.ROOT
    base.ROOT=root/'extended';base.STEPS=(16384,32768)
    base.ROOT.mkdir(exist_ok=True)
    write_json(base.ROOT/'mlflow.json',base.read(root/'mlflow.json'))
    original_make=base.make_model;original_schema=base.save_schema;original_config=base.Config
    base.Config=lambda **kw:replace(original_config(**kw),counterfactual_tolerance=.00001)
    def make(*args,**kwargs):
        model=original_make(*args,**kwargs)
        model.learning_rate=3e-5;model.lr_schedule=lambda _:3e-5;model.target_kl=.025
        with torch.no_grad():model.policy.log_std.fill_(np.log(.55))
        return model
    def schema(*args,**kwargs):
        meta=original_schema(*args,**kwargs)
        meta['optimizer'].update(learning_rate=3e-5,target_kl=.025,initial_sector_action_std=.55)
        meta.update(extension='2023-only inactive-policy followup',counterfactual_events_per_rollout=4)
        write_json(args[0]/'training_config.json',meta)
        return meta
    base.make_model=make;base.save_schema=schema;base.CounterfactualCallback=FourEvents
    torch.set_num_threads(2);torch.set_num_interop_threads(1)
    base.train(algorithm,'next_open',11,True)


def run_if_needed():
    root=base.ROOT;rows=base.read(root/'training_summary.json')
    protocol=dict(trigger='all main next_open seed11 2023 checkpoints have zero ordinary trades',
        algorithms=['ppo','lstm_ppo'],train='2019-2022',selection='2023 only',seed=11,steps=[16384,32768],
        learning_rate=.00003,target_kl=.025,sector_std=.55,counterfactual_events_per_rollout=4,counterfactual_tolerance=.00001,
        interpretation='additional exploratory configuration changes several training settings; not isolated causal CF comparison')
    path=root/'extension_protocol.json'
    if not path.exists():write_json(path,protocol)
    initial=[r for r in rows if r['mode']=='next_open' and r['seed']==11 and not r['key'].startswith('extended_')]
    active=sum(c['audit']['ordinary_orders'] for r in initial for c in base.read(Path(r['folder'])/'checkpoints.json'))
    if active:
        write_json(root/'extension_skipped.json',dict(reason='initial policies already active',ordinary_orders=active));return
    for algorithm in protocol['algorithms']:
        key='extended_'+algorithm+'_next_open_seed11_cf1'
        if any(r['key']==key for r in rows):continue
        cmd=[sys.executable,'-u','-c',"import sys;sys.path.append('backtrader');from models.rl_sector_allocator_v10_position_control.extended_research import train;train(sys.argv[1])",algorithm]
        subprocess.run(cmd,check=True)
        item=base.read(root/'extended'/'training'/f'{algorithm}_next_open_seed11_cf1'/'complete.json')
        assert item['load_verified'];item['key']=key;item['extension']=True
        rows.append(item);write_json(root/'training_summary.json',rows)


if __name__=='__main__':run_if_needed()
