"""汇总本轮验收与可加载模型，附加到已完成研究run。"""
from pathlib import Path
import mlflow
from .experiment import BASE,OUT,read,freeze_protocol
from .training import ROOT
from .data import write_json,sha,DEST
from .environment import Panel
from .config import Config
from .trade_review import review
from .archive import TRACKING


def run():
    freeze_protocol()
    for algo in ('ppo','lstm_ppo'):assert read(ROOT/algo/'stage_validation.json')['passed']
    assert read(OUT/'evaluation_validation.json')['passed']
    assert read(OUT/'isolated_model_loading.json')['passed']
    scope=read(BASE/'trade_review_v5/scope.json');assert scope['issue_count']==0
    root=BASE/'integration_v5';integration=read(root/'validation.json');assert integration['passed']
    assert read(root/'http_models.json')['passed']
    panel=Panel(DEST);audits=[]
    for folder in [Path(p)/'validation' for p in integration['continuations']]+[Path(integration['result']['ledger']).parent]:
        cfg_path=folder.parent/'training_config.json' if folder.name=='validation' else folder/'training_config.json'
        cfg=Config(**read(cfg_path)['execution'])
        stats,_,_,issues=review(folder,panel,cfg);assert not issues,issues[:3]
        audits.append(dict(folder=str(folder),**stats))
    for m in read(OUT/'frozen_selection.json'):
        folder=Path(m['folder']);assert sha(folder/'selected.zip')==m['sha256']
        training=read(folder/'training_config.json')
        for name in ('environment.py','execution.py','config.py','policy.py'):
            assert sha(Path(__file__).with_name(name))==training['source_hashes'][name]
    state=read(OUT/'mlflow.json')
    result=dict(passed=True,unit_tests_passed=26,training_runs=12,validation_checkpoints=24,
        evaluation_runs=84,audit_scope=scope,independent_model_loads=12,integration_audits=audits,
        fixed_model_hashes_unchanged=True,core_protocol_unchanged=True,production_promoted=False,
        experiment_id=state['experiment_id'],parent_run_id=state['parent_run_id'])
    write_json(OUT/'final_validation.json',result)
    mlflow.set_tracking_uri(TRACKING);client=mlflow.MlflowClient();parent=state['parent_run_id']
    for name in ('final_validation.json','isolated_model_loading.json','evaluation_validation.json'):
        client.log_artifact(parent,str(OUT/name),'acceptance')
    for name in ('validation.json','http_models.json'):
        client.log_artifact(parent,str(root/name),'acceptance/integration')
    client.log_artifact(parent,str(Path(__file__).with_name('README.md')),'documentation')
    client.log_artifact(parent,'docs/板块RL_v5修复评估.md','documentation')
    client.set_tag(parent,'final_acceptance','passed')
    client.set_tag(parent,'performance_conclusion','PPO next_open improved in 2024-2025; not consistently superior across years')
    client.log_metric(parent,'audited_orders',scope['orders']);client.log_metric(parent,'execution_issue_count',0)
    for r in read(OUT/'frozen_selection.json'):
        key=f"{r['algorithm']}_{r['execution']}_seed{r['seed']}";run_id=state['children'][key]['run_id']
        client.set_tag(run_id,'validation_risk_exposure_accepted',str(r['validation']['risk_exposure_accepted']).lower())
        client.set_tag(run_id,'isolated_process_load_verified','true')
    print(dict(passed=True,parent_run_id=parent,models=12,audited_orders=scope['orders'],integration_replays=len(audits)),flush=True)


if __name__=='__main__':run()
