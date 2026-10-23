"""RL研究父run、全部种子子run和真正可加载的Logged Models。"""
import json
import math
from pathlib import Path
import shutil
import tempfile
from types import SimpleNamespace
import mlflow
from mlflow.models import ModelSignature
from mlflow.types import Schema,TensorSpec
import numpy as np
import pandas as pd
from .data import write_json
from .experiment import OUT,read
from .mlflow_model import SectorPolicyModel

TRACKING='sqlite:///D:/database/sector_peak_valley_ml/models/mlflow.db'
EXPERIMENT='881板块RL_v5_执行修复与重训复核'


def numeric_metrics(values,prefix=''):
    return {prefix+k:float(v) for k,v in values.items() if isinstance(v,(float,int,bool)) and math.isfinite(v)}


def package_model(folder,destination):
    destination.mkdir()
    for name in ('selected.zip','final.zip','complete.json','training_config.json','feature_schema.json',
                 'normalization.json','manifest.json','data_validation.json','rng_state.pt','mlflow.json'):
        shutil.copy2(folder/name,destination/name)
    shutil.copytree(folder/'code',destination/'training_source')


def verify_loaded(loaded,folder):
    direct=SectorPolicyModel();direct.load_context(SimpleNamespace(artifacts={'bundle':str(folder)}))
    # 连续两步、两个互相独立账户：第二步只重置第二账户。
    inputs=dict(observation=np.zeros((2,3711),np.float32),hidden=np.zeros((2,1,64),np.float32),
                cell=np.zeros((2,1,64),np.float32),episode_start=np.ones(2,bool))
    rng=np.random.default_rng(53)
    for step in range(2):
        inputs['observation']=rng.normal(0,.1,(2,3711)).astype('float32')
        inputs['episode_start']=np.array([step==0,True])
        expected=direct.predict(None,inputs);actual=loaded.predict(inputs)
        for key in expected:np.testing.assert_allclose(actual[key],expected[key],rtol=1e-7,atol=1e-7)
        inputs.update(hidden=actual['hidden'],cell=actual['cell'])
    return True


def run():
    stage=read(OUT/'evaluation_validation.json')
    if not stage['passed']:raise ValueError('历史回放未验收')
    trade_scope=read(OUT.parent/'trade_review_v5/scope.json')
    assert trade_scope['issue_count']==0
    state_path=OUT/'mlflow.json'
    state=read(state_path) if state_path.exists() else dict(children={})
    mlflow.set_tracking_uri(TRACKING)
    client=mlflow.MlflowClient();experiment=client.get_experiment_by_name(EXPERIMENT)
    if experiment is None:
        artifact=Path('D:/database/sector_peak_valley_ml/models/mlflow_artifacts/rl_sector_v5')
        experiment_id=client.create_experiment(EXPERIMENT,artifact_location=artifact.as_uri())
    else:experiment_id=experiment.experiment_id
    state['experiment_id']=experiment_id
    with mlflow.start_run(run_id=state.get('parent_run_id'),experiment_id=experiment_id,
                          run_name='v5_最小必要减仓与调仓门槛修复_同预算重训') as parent:
        state['parent_run_id']=parent.info.run_id;write_json(state_path,state)
        mlflow.set_tags(dict(purpose='realistic_high_exposure_constraint',historical_reconstruction='true',
            evaluation_eligible='false',selection_period='2022',production_promoted='false',
            later_period_previously_seen='true',trade_review_status='execution_passed_performance_requires_review'))
        mlflow.log_params(dict(train='2017–2021',validation='2022',previously_seen_review='2023;2024–2025',
            algorithms='PPO;LSTM-PPO',seeds='11;29;47',steps_per_run=8192,
            initial_exposure=.8,mean_exposure_target=.8,max_exposure=.95,max_drawdown_target=.3,
            commission=.0003,slippage=.005,deadband=.0001,relative_deadband=.05,models=12))
        for path in OUT.iterdir():
            if path.is_file() and path.name!='mlflow.json':mlflow.log_artifact(str(path),'research')
        signature=ModelSignature(inputs=Schema([
            TensorSpec(np.dtype('float32'),(-1,3711),'observation'),TensorSpec(np.dtype('float32'),(-1,1,64),'hidden'),
            TensorSpec(np.dtype('float32'),(-1,1,64),'cell'),TensorSpec(np.dtype('bool'),(-1,),'episode_start')]),
            outputs=Schema([TensorSpec(np.dtype('float32'),(-1,91),'action'),
                TensorSpec(np.dtype('float32'),(-1,1,64),'hidden'),TensorSpec(np.dtype('float32'),(-1,1,64),'cell')]))
        mlflow.log_artifacts(str(OUT.parent/'checks_v5'),'execution_checks')
        archive=shutil.make_archive(str(OUT.parent/'trade_review_v5'),'zip',OUT.parent/'trade_review_v5')
        mlflow.log_artifact(archive,'trade_review')
        models=read(OUT/'frozen_selection.json');rows=read(OUT/'summary.json')
        for row in models:
            key=f"{row['algorithm']}_{row['execution']}_seed{row['seed']}"
            if state['children'].get(key,{}).get('load_verified'):continue
            folder=Path(row['folder']);cfg=read(folder/'training_config.json')
            with mlflow.start_run(run_id=state['children'].get(key,{}).get('run_id'),experiment_id=experiment_id,
                                  run_name=key,nested=True) as child:
                entry=dict(run_id=child.info.run_id);state['children'][key]=entry;write_json(state_path,state)
                record=dict(tracking_uri=TRACKING,experiment_id=experiment_id,parent_run_id=parent.info.run_id,run_id=child.info.run_id)
                write_json(folder/'mlflow.json',record)
                mlflow.set_tags(dict(algorithm=row['algorithm'],execution=row['execution'],selected_on_2022=str(row['selected_on_2022']),
                    historical_reconstruction='true',evaluation_eligible='false',environment_version=cfg['environment_version'],
                    git_commit=cfg['git_commit'],git_dirty=str(cfg['git_dirty'])))
                params={k:v for k,v in cfg.items() if isinstance(v,(int,float,str,bool))}
                params.update({f'execution_{k}':v for k,v in cfg['execution'].items()})
                params['selected_steps']=row['steps'];mlflow.log_params(params)
                mlflow.log_metrics(numeric_metrics(row['validation'],'validation_2022_'))
                mlflow.log_artifacts(str(folder/'optimization'),'optimization')
                log=pd.read_csv(folder/'optimization/progress.csv')
                for _,point in log.iterrows():
                    step=int(point.get('time/total_timesteps',0))
                    values={k.replace('/','_'):float(v) for k,v in point.items() if pd.notna(v) and np.isfinite(v)}
                    mlflow.log_metrics(values,step=step)
                for result in rows:
                    if result['kind']=='retrained_v5' and result.get('algorithm')==row['algorithm'] and result.get('seed')==row['seed'] and result['execution']==row['execution']:
                        mlflow.log_metrics(numeric_metrics(result,f"review_{result['period']}_"))
                        mlflow.log_metrics(numeric_metrics(result['behavior'],f"behavior_{result['period']}_"))
                        mlflow.log_artifacts(result['folder'],f"evaluation/{result['period']}")
                mlflow.log_artifacts(str(folder/f"validation_{row['steps']}"),'evaluation/2022')
                with tempfile.TemporaryDirectory(prefix='sector_rl_mlflow_') as temp:
                    temp=Path(temp);bundle=temp/'bundle';package_model(folder,bundle)
                    codes=temp/'models';codes.mkdir();(codes/'__init__.py').write_text('',encoding='utf-8')
                    shutil.copytree(Path(__file__).parent,codes/'rl_sector_allocator_v5',ignore=shutil.ignore_patterns('__pycache__','test_*.py'))
                    dependencies=cfg['dependencies']
                    requirements=[f'{k}=={v}' for k,v in dependencies.items()]
                    requirements.extend(['cloudpickle','matplotlib'])
                    info=mlflow.pyfunc.log_model(name='sector_policy',python_model=SectorPolicyModel(),artifacts={'bundle':str(bundle)},
                        code_paths=[str(codes)],signature=signature,pip_requirements=requirements,
                        metadata=dict(state_semantics='batch_first_hidden_cell; episode_start resets individual account',
                            input_semantics='normalized_observation_in_saved_schema_order',action_semantics=cfg['action_schema']))
                loaded=mlflow.pyfunc.load_model(info.model_uri);verify_loaded(loaded,folder)
                entry.update(model_uri=info.model_uri,model_id=info.model_id,load_verified=True)
                mlflow.set_tag('model_load_verified','true')
                mlflow.log_dict(entry,'model_loading.json');record.update(entry);write_json(folder/'mlflow.json',record)
                write_json(state_path,state)
                print(dict(archived=key,**entry),flush=True)
        mlflow.log_dict(state,'mlflow_models.json')
        mlflow.log_metrics(dict(models_archived=len(state['children']),models_load_verified=sum(r.get('load_verified',False) for r in state['children'].values())))
    stage['mlflow_pending']=False;stage['logged_models_verified']=len(state['children']);write_json(OUT/'evaluation_validation.json',stage)
    print(dict(complete=True,parent_run_id=state['parent_run_id'],experiment_id=experiment_id),flush=True)


def archive_continuation(folder):
    """续训结果单独建子run，避免改写已冻结父run。"""
    folder=Path(folder);cfg=read(folder/'training_config.json');done=read(folder/'complete.json')
    mlflow.set_tracking_uri(TRACKING)
    experiment=mlflow.get_experiment_by_name(EXPERIMENT)
    if experiment is None:raise ValueError('RL MLflow experiment不存在')
    with mlflow.start_run(experiment_id=experiment.experiment_id,
        run_name=f"continuation_{cfg['algorithm']}_{cfg['execution']['execution']}_{cfg['seed']}") as run:
        mlflow.set_tags(dict(run_kind='continuation',parent=str(cfg['continuation_parent']),production_promoted='false'))
        mlflow.log_params({k:v for k,v in cfg.items() if isinstance(v,(str,int,float,bool))})
        mlflow.log_metrics(numeric_metrics(done['validation'],'validation_2022_'))
        record=dict(tracking_uri=TRACKING,experiment_id=experiment.experiment_id,run_id=run.info.run_id)
        write_json(folder/'mlflow.json',record)
        mlflow.log_artifacts(str(folder),'bundle')
        signature=ModelSignature(inputs=Schema([
            TensorSpec(np.dtype('float32'),(-1,3711),'observation'),TensorSpec(np.dtype('float32'),(-1,1,64),'hidden'),
            TensorSpec(np.dtype('float32'),(-1,1,64),'cell'),TensorSpec(np.dtype('bool'),(-1,),'episode_start')]))
        with tempfile.TemporaryDirectory(prefix='sector_rl_continue_') as temp:
            temp=Path(temp);bundle=temp/'bundle';package_model(folder,bundle)
            codes=temp/'models';codes.mkdir();(codes/'__init__.py').write_text('',encoding='utf-8')
            shutil.copytree(Path(__file__).parent,codes/'rl_sector_allocator_v5',ignore=shutil.ignore_patterns('__pycache__','test_*.py'))
            info=mlflow.pyfunc.log_model(name='sector_policy',python_model=SectorPolicyModel(),artifacts={'bundle':str(bundle)},
                code_paths=[str(codes)],signature=signature,pip_requirements=[f'{k}=={v}' for k,v in cfg['dependencies'].items()])
        verify_loaded(mlflow.pyfunc.load_model(info.model_uri),folder)
        record.update(model_uri=info.model_uri,model_id=info.model_id,load_verified=True)
        write_json(folder/'mlflow.json',record);mlflow.log_dict(record,'model_loading.json')
        return run.info.run_id


if __name__=='__main__':run()
