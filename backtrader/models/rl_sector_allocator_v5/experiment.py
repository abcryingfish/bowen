"""分阶段执行v5修复评估；先冻结规则，后按顺序诊断、训练与复核。"""
from pathlib import Path
import json
import torch
from .config import Config
from .data import DEST,sha,write_json
from .environment import Panel
from .training import model_class,ROOT,ENVIRONMENT_VERSION
from .evaluation import evaluate
from .checks import validate_replay,behavior

BASE=Path('D:/database/sector_rl')
OUT=BASE/'evaluation_v5'
PERIODS={'2022':['2022-01-01','2022-12-31'],'2023':['2023-01-01','2023-12-31'],'2024_2025':['2024-01-01','2025-12-31']}


def read(path):return json.loads(Path(path).read_text(encoding='utf-8'))


def freeze_protocol():
    OUT.mkdir(exist_ok=True)
    protocol=dict(environment_version=ENVIRONMENT_VERSION,config=Config().to_dict(),
        parameters_not_tuned_on_returns=True,training='2017–2021',selection='2022',
        review_after_seen='2023;2024–2025',evaluation_eligible=False,
        steps=8192,seeds=[11,29,47],
        core_hashes={name:sha(Path(__file__).with_name(name)) for name in ('environment.py','execution.py','config.py','policy.py')})
    path=OUT/'protocol.json'
    if path.exists():assert read(path)==protocol,'研究规则已冻结，不能原地修改后重新看收益'
    else:write_json(path,protocol)
    return protocol


def execute(panel,cfg,start,end,policy,folder):
    folder=Path(folder)
    if not (folder/'audit.json').exists():
        metrics=evaluate(panel,cfg,start,end,policy,folder)
        audit=validate_replay(folder,panel,cfg)
        write_json(folder/'audit.json',audit)
    else:metrics=read(folder/'metrics.json')
    b=behavior(folder);write_json(folder/'behavior.json',b)
    return dict(**metrics,behavior=b,folder=str(folder))


def diagnose():
    freeze_protocol();assert read(BASE/'checks_v5/environment.json')['passed']
    torch.set_num_threads(2);panel=Panel(DEST);rows=[]
    old=read(BASE/'evaluation_v4/frozen_protocol.json')['models']
    for model in old:
        assert sha(Path(model['folder'])/'selected.zip')==model['sha256']
        policy=model_class(model['algorithm']).load(Path(model['folder'])/'selected.zip',device='cpu')
        name=f"{model['algorithm']}_seed{model['seed']}";cfg=Config(execution=model['execution'])
        result=execute(panel,cfg,*PERIODS['2022'],policy,OUT/'transferred_v4'/model['execution']/name/'2022')
        rows.append(dict(kind='transferred_v4',algorithm=model['algorithm'],execution=model['execution'],seed=model['seed'],
            name=name,period='2022',selected_on_2022=model['selected_on_2022'],old_validation=model['validation'],**result))
        print(dict(name=name,mode=cfg.execution,return_=result['total_return'],exposure=result['mean_exposure'],behavior=result['behavior']),flush=True)
    for mode in ('close','next_open'):
        for name in ('hold_initial','fixed_85'):
            result=execute(panel,Config(execution=mode),*PERIODS['2022'],name,OUT/'baseline'/mode/name/'2022')
            rows.append(dict(kind='baseline',execution=mode,name=name,period='2022',**result))
    write_json(OUT/'diagnostic_2022.json',rows)
    write_json(OUT/'diagnostic_validation.json',dict(passed=True,replays=len(rows),execution_audits_passed=True))


def holdout():
    freeze_protocol()
    for algorithm in ('ppo','lstm_ppo'):assert read(ROOT/algorithm/'stage_validation.json')['passed']
    models=[]
    for algorithm in ('ppo','lstm_ppo'):
        best=read(ROOT/algorithm/'frozen_selection.json')
        for r in read(ROOT/algorithm/'summary.json'):
            models.append(dict(algorithm=algorithm,execution=r['execution'],seed=r['seed'],steps=r['selected_steps'],
                selected_on_2022=r['seed']==best[r['execution']]['seed'],sha256=r['selected_sha256'],validation=r['validation'],
                folder=str(ROOT/algorithm/r['execution']/f"seed_{r['seed']}")))
    freeze=OUT/'frozen_selection.json'
    if freeze.exists():assert read(freeze)==models
    else:write_json(freeze,models)
    torch.set_num_threads(2);panel=Panel(DEST);rows=[]
    for row in read(OUT/'diagnostic_2022.json'):rows.append(row)
    for mode in ('close','next_open'):
        for name in ('hold_initial','fixed_85'):
            for period in ('2023','2024_2025'):
                result=execute(panel,Config(execution=mode),*PERIODS[period],name,OUT/'baseline'/mode/name/period)
                rows.append(dict(kind='baseline',execution=mode,name=name,period=period,**result))
    # 原权重修复执行的后期对照，不重新挑选旧模型。
    for model in read(BASE/'evaluation_v4/frozen_protocol.json')['models']:
        policy=model_class(model['algorithm']).load(Path(model['folder'])/'selected.zip',device='cpu')
        name=f"{model['algorithm']}_seed{model['seed']}";cfg=Config(execution=model['execution'])
        for period in ('2023','2024_2025'):
            result=execute(panel,cfg,*PERIODS[period],policy,OUT/'transferred_v4'/cfg.execution/name/period)
            rows.append(dict(kind='transferred_v4',algorithm=model['algorithm'],execution=cfg.execution,seed=model['seed'],name=name,
                period=period,selected_on_2022=model['selected_on_2022'],**result))
            print(dict(kind='transfer',name=name,mode=cfg.execution,period=period,return_=result['total_return']),flush=True)
    for model in models:
        path=Path(model['folder']);assert sha(path/'selected.zip')==model['sha256']
        cfg=Config(execution=model['execution']);name=f"{model['algorithm']}_seed{model['seed']}"
        policy=model_class(model['algorithm']).load(path/'selected.zip',device='cpu')
        for period in PERIODS:
            if period=='2022':
                folder=path/f"validation_{model['steps']}";result=dict(**model['validation'],behavior=behavior(folder),folder=str(folder))
            else:result=execute(panel,cfg,*PERIODS[period],policy,OUT/'retrained_v5'/cfg.execution/name/period)
            rows.append(dict(kind='retrained_v5',algorithm=model['algorithm'],execution=cfg.execution,seed=model['seed'],name=name,
                period=period,selected_on_2022=model['selected_on_2022'],**result))
            print(dict(kind='retrained',name=name,mode=cfg.execution,period=period,return_=result['total_return'],dd=result['max_drawdown'],
                exposure=result['mean_exposure'],behavior=result['behavior']),flush=True)
    write_json(OUT/'summary.json',rows);write_json(OUT/'evaluation_validation.json',dict(passed=True,runs=len(rows),models=12,
        selection_2022_only=True,review_not_unseen_test=True,all_replays_audited=True))


if __name__=='__main__':
    import argparse
    parser=argparse.ArgumentParser();parser.add_argument('stage',choices=['diagnose','holdout']);args=parser.parse_args()
    diagnose() if args.stage=='diagnose' else holdout()
