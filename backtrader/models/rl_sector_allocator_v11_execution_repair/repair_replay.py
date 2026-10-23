"""冻结v10权重/检查点/选型，只升级已证明失败的费用预算边界。"""
import json
import shutil
import tempfile
from pathlib import Path
import numpy as np
import mlflow
import torch
from .research import ROOT,read,behavior_audit
from .data import DEST,sha,write_json
from .environment import Panel
from .model import PolicyBundle
from .training import ENVIRONMENT_VERSION
from .evaluation import evaluate
from .archive_helpers import TRACKING,verify,numeric
from .mlflow_model import SectorPolicyModel

SOURCE=Path('D:/database/sector_rl/research_v10_position_control')
EXPERIMENT='881板块RL_v11_执行费用振荡修复_冻结模型复核'

def main():
    torch.set_num_threads(2);torch.set_num_interop_threads(1)
    ROOT.mkdir(exist_ok=True);mlflow.set_tracking_uri(TRACKING);mlflow.set_experiment(EXPERIMENT)
    source_code=Path(__file__).parent
    if not (ROOT/'mlflow.json').exists():
        with mlflow.start_run(run_name='冻结13模型_修复费用预算振荡后逐笔复核') as run:
            write_json(ROOT/'mlflow.json',dict(run_id=run.info.run_id,experiment_id=run.info.experiment_id))
            mlflow.log_params(dict(source_experiment=33,retrained=False,selection_frozen_before_repair=True,environment_version=ENVIRONMENT_VERSION))
    parent=read(ROOT/'mlflow.json');client=mlflow.MlflowClient()
    client.set_tag(parent['run_id'],'delivery_status','in_progress')
    for name in ('protocol.json','normal_floor_protocol.json','restart_verification.json'):
        shutil.copy2(SOURCE/name,ROOT/name)
    write_json(ROOT/'repair_protocol.json',dict(source_parent=read(SOURCE/'mlflow.json'),weights_frozen=True,selection=read(SOURCE/'frozen_selection_2023.json'),
        change='only on original64-iteration nonconvergence, monotonically suppress oscillating ordinary orders; preserve risk sales and actual costs',
        post2023_known=True,retrained=False,validation_replay='2023 all selected bundles; compare with original metrics without reselecting'))
    panel=Panel(DEST);rows=[]
    for source in read(SOURCE/'training_summary.json'):
        folder=ROOT/'training'/source['key'];completed=folder/'complete.json'
        if completed.exists() and read(completed).get('load_verified'):
            PolicyBundle(folder);rows.append(read(completed));write_json(ROOT/'training_summary.json',rows);continue
        folder.mkdir(parents=True,exist_ok=True);old=Path(source['folder'])
        for name in ('selected.zip','normalization.json','checkpoints.json','counterfactual_training.json','episodes.json'):
            if (old/name).exists():shutil.copy2(old/name,folder/name)
        shutil.copytree(source_code,folder/'code',dirs_exist_ok=True,ignore=shutil.ignore_patterns('__pycache__','test_*.py'))
        meta=read(old/'training_config.json');meta['training_environment_version']=meta['environment_version']
        meta['training_source_hashes']=meta['source_hashes'];meta['environment_version']=ENVIRONMENT_VERSION
        meta['source_hashes']={p.name:sha(p) for p in source_code.glob('*.py')}
        meta['execution_repair']=dict(source_run=source['run_id'],retrained=False,weights_sha256=source['selected_sha256'],only_original_nonconvergence_changed=True)
        schema=read(old/'feature_schema.json');schema['version']=ENVIRONMENT_VERSION;write_json(folder/'feature_schema.json',schema)
        meta['feature_schema_sha256']=sha(folder/'feature_schema.json');write_json(folder/'training_config.json',meta)
        with mlflow.start_run(run_name=source['key']+'_execution_repair',tags={'mlflow.parentRunId':parent['run_id'],'source_run_id':source['run_id'],'retrained':'false'}) as run:
            done={**source,'folder':str(folder),'run_id':run.info.run_id,'load_verified':False,'source_run_id':source['run_id'],'source_model_uri':source['model_uri'],'execution_repair':True}
            done.pop('model_uri',None);write_json(completed,done);write_json(folder/'mlflow.json',dict(run_id=run.info.run_id,experiment_id=run.info.experiment_id))
            bundle=PolicyBundle(folder);validation=folder/'validation_repaired'
            m=evaluate(panel,bundle.config,'2023-01-01','2023-12-31',bundle.policy,validation);behavior_audit(validation,panel,bundle.config)
            diffs={k:m[k]-source['validation'][k] for k in ('total_return','max_drawdown','mean_exposure','excess_total_return','orders')}
            done.update(validation=m,original_validation=source['validation'],validation_repair_deltas=diffs)
            write_json(completed,done);mlflow.log_metrics(numeric(m,'validation_'));mlflow.log_dict(diffs,'validation_repair_deltas.json')
            mlflow.log_params(dict(retrained=False,source_run=source['run_id'],algorithm=source['algorithm'],seed=source['seed'],execution=source['mode'],selected_steps=source['selected_steps'],environment_version=ENVIRONMENT_VERSION))
            signature=mlflow.models.get_model_info(source['model_uri']).signature
            with tempfile.TemporaryDirectory(prefix='rl11_repair_') as tmp:
                modules=Path(tmp)/'models';modules.mkdir();(modules/'__init__.py').write_text('')
                shutil.copytree(source_code,modules/source_code.name,ignore=shutil.ignore_patterns('__pycache__','test_*.py'))
                # 原zip仅按模块名引用旧SectorEncoder；提供其原始定义供反序列化，不调用旧执行器。
                compat=modules/'rl_sector_allocator_v10_position_control';compat.mkdir();(compat/'__init__.py').write_text('')
                shutil.copy2(source_code.parent/'rl_sector_allocator_v10_position_control'/'policy.py',compat/'policy.py')
                logged=mlflow.pyfunc.log_model(name='position_policy',python_model=SectorPolicyModel(),artifacts={'bundle':str(folder)},code_paths=[str(modules)],signature=signature,
                    pip_requirements=['mlflow','numpy','pandas','torch','gymnasium','stable-baselines3','sb3-contrib','backtrader','pyarrow'])
            verify(mlflow.pyfunc.load_model(logged.model_uri),folder,panel.n*57+25)
            done.update(model_uri=logged.model_uri,load_verified=True);write_json(completed,done);mlflow.log_artifacts(str(folder),'repaired_bundle')
            rows.append(done);write_json(ROOT/'training_summary.json',rows)
            print(dict(repaired=source['key'],validation_delta=diffs),flush=True)
    write_json(ROOT/'training_complete.json',dict(models=len(rows),retrained=False,source_models_preserved=True))
    client.log_artifact(parent['run_id'],str(ROOT/'repair_protocol.json'),'protocol')
    from .review import run
    run(calibration=False,frozen_override=read(SOURCE/'frozen_selection_2023.json'))

if __name__=='__main__':main()
