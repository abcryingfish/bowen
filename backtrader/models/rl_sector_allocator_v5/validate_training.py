"""每个算法完成后验收训练包，再允许进入下一算法或冻结评估。"""
import json
from pathlib import Path
import numpy as np
import torch
from .data import sha,write_json
from .training import ROOT,SEEDS,model_class,selection_key,ENVIRONMENT_VERSION,REWARD_VERSION
from .environment import Panel
from .config import Config
from .checks import validate_replay
from .trade_review import review


def validate(algorithm):
    root=ROOT/algorithm
    read=lambda p:json.loads(p.read_text(encoding='utf-8'))
    rows=read(root/'summary.json');frozen=read(root/'frozen_selection.json')
    assert len(rows)==6
    assert {(r['execution'],r['seed']) for r in rows}=={(m,s) for m in ('close','next_open') for s in SEEDS}
    torch.set_num_threads(1)
    panel=None;audited_days=0
    for row in rows:
        folder=root/row['execution']/f"seed_{row['seed']}";cfg=read(folder/'training_config.json')
        assert cfg['train_start']=='2017-01-01' and cfg['train_end']=='2021-12-31'
        assert cfg['validation_start']=='2022-01-01' and cfg['validation_end']=='2022-12-31'
        assert cfg['environment_version']==ENVIRONMENT_VERSION and cfg['reward_version']==REWARD_VERSION
        assert cfg['execution']['exposure_target']==.8 and cfg['execution']['drawdown_target']==.3
        assert cfg['feature_order_sha256']==sha(folder/'feature_schema.json')
        assert cfg['normalization_sha256']==sha(folder/'normalization.json')
        assert row['selected_sha256']==sha(folder/'selected.zip') and row['final_sha256']==sha(folder/'final.zip')
        assert row['reload_replay_passed']
        if panel is None:panel=Panel(cfg['dataset'])
        for steps in (4096,8192):
            check=validate_replay(folder/f'validation_{steps}',panel,Config(**cfg['execution']))
            stats,_,_,issues=review(folder/f'validation_{steps}',panel,Config(**cfg['execution']))
            assert not issues,issues[:5]
            write_json(folder/f'validation_{steps}'/'audit.json',dict(**check,behavior=stats))
            audited_days+=check['days']
        for name,digest in cfg['source_hashes'].items():assert sha(folder/'code'/name)==digest
        selected=model_class(algorithm).load(folder/'selected.zip',device='cpu')
        final=model_class(algorithm).load(folder/'final.zip',device='cpu')
        assert selected.observation_space.shape==(3711,) and selected.action_space.shape==(91,)
        assert selected.num_timesteps==row['selected_steps'] and final.num_timesteps==8192
        assert final.policy.optimizer.state_dict()['state']
        assert all(torch.isfinite(p).all() for p in selected.policy.parameters())
        for k,v in row['validation'].items():
            if isinstance(v,(int,float)):assert np.isfinite(v)
        best=max(row['checkpoints'],key=lambda x:selection_key(x['metrics']))
        assert best['steps']==row['selected_steps']
        assert (folder/'optimization/progress.csv').stat().st_size>0
    for mode in ('close','next_open'):
        expected=max([r for r in rows if r['execution']==mode],key=lambda r:selection_key(r['validation']))
        assert expected['seed']==frozen[mode]['seed']
    result=dict(passed=True,algorithm=algorithm,runs=6,all_reload_replay_passed=True,
        all_optimizer_states_saved=True,feature_schema_verified=True,selection_uses_2022_only=True,
        qualified_count=sum(r['validation']['risk_exposure_accepted'] for r in rows),execution_days_independently_audited=audited_days)
    write_json(root/'stage_validation.json',result);print(result,flush=True)
    for mode in ('close','next_open'):
        group=[r['validation'] for r in rows if r['execution']==mode]
        print(dict(mode=mode,mean_return=float(np.mean([r['total_return'] for r in group])),
            mean_exposure=float(np.mean([r['mean_exposure'] for r in group])),
            best_seed=frozen[mode]['seed'],best_validation=frozen[mode]['validation']),flush=True)


if __name__=='__main__':
    import argparse
    parser=argparse.ArgumentParser();parser.add_argument('algorithm',choices=['ppo','lstm_ppo'])
    validate(parser.parse_args().algorithm)
