"""MLflow完整研究记录和可加载模型；不只保存一条空run。"""
import math
import shutil
import tempfile
from pathlib import Path
from types import SimpleNamespace
import numpy as np
import pandas as pd
import mlflow
from mlflow.models import ModelSignature
from mlflow.types import Schema,TensorSpec
from .data import write_json
from .review import OUT,read
from .training import ROOT
from .mlflow_model import SectorPolicyModel

TRACKING='sqlite:///D:/database/sector_peak_valley_ml/models/mlflow.db'
EXPERIMENT='881板块RL_v6_成本盈亏状态与输入权重'


def numeric(values,prefix=''):
    return {prefix+k:float(v) for k,v in values.items() if isinstance(v,(int,float,bool)) and math.isfinite(v)}


def verify(loaded,folder,width):
    direct=SectorPolicyModel();direct.load_context(SimpleNamespace(artifacts={'bundle':str(folder)}))
    rng=np.random.default_rng(29)
    inputs=dict(observation=np.zeros((2,width),np.float32),hidden=np.zeros((2,1,64),np.float32),
        cell=np.zeros((2,1,64),np.float32),episode_start=np.ones(2,bool))
    for step in range(2):
        inputs['observation']=rng.normal(0,.1,(2,width)).astype('float32')
        inputs['episode_start']=np.array([step==0,True])
        expected=direct.predict(None,inputs);actual=loaded.predict(inputs)
        for key in expected:np.testing.assert_allclose(actual[key],expected[key],rtol=1e-7,atol=1e-7)
        inputs.update(hidden=actual['hidden'],cell=actual['cell'])


def run():
    rows=read(OUT/'summary.json');models=read(ROOT/'summary.json');selected=read(OUT/'frozen_selection.json')
    assert len(models)==12 and len(selected)==4
    mlflow.set_tracking_uri(TRACKING);client=mlflow.MlflowClient()
    experiment=client.get_experiment_by_name(EXPERIMENT)
    eid=experiment.experiment_id if experiment else client.create_experiment(EXPERIMENT,
        artifact_location=Path('D:/database/sector_peak_valley_ml/models/mlflow_artifacts/rl_sector_v6_cost_state').as_uri())
    state_path=OUT/'mlflow.json';state=read(state_path) if state_path.exists() else dict(experiment_id=eid,children={})
    with mlflow.start_run(run_id=state.get('parent_run_id'),experiment_id=eid,run_name='成本盈亏状态补全与3组输入权重_逐项验收') as parent:
        state['parent_run_id']=parent.info.run_id;write_json(state_path,state)
        mlflow.set_tags(dict(production_promoted='false',historical_reconstruction='true',evaluation_eligible='false',
            validation_selection='2022_only',later_periods_previously_seen='true',seed_robustness='one_seed_per_algorithm_screening'))
        mlflow.log_params(dict(train='2017-2021',validation='2022',profiles='balanced,pnl_cost_2x,pnl_cost_4x',
            cost_state='fee_inclusive_remaining_cost_and_unitized_holdings',steps=8192,models=12,
            commission=.0003,slippage=.005,mean_exposure_target=.80,max_drawdown_target=.30))
        for name in ('README.md','input_weights.json','research_protocol.json'):
            mlflow.log_artifact(str(Path(__file__).with_name(name)),'protocol')
        for file in OUT.iterdir():
            if file.is_file() and file.name!='mlflow.json':mlflow.log_artifact(str(file),'research')
        for row in models:
            key=f"{row['algorithm']}_{row['mode']}_{row['profile']}_seed{row['seed']}"
            if state['children'].get(key,{}).get('load_verified'):continue
            folder=Path(row['folder']);cfg=read(folder/'training_config.json');width=read(folder/'feature_schema.json')['observation_width']
            with mlflow.start_run(run_id=state['children'].get(key,{}).get('run_id'),experiment_id=eid,run_name=key,nested=True) as child:
                entry=dict(run_id=child.info.run_id);state['children'][key]=entry;write_json(state_path,state)
                record=dict(tracking_uri=TRACKING,experiment_id=eid,parent_run_id=parent.info.run_id,run_id=child.info.run_id)
                write_json(folder/'mlflow.json',record)
                chosen=selected[f"{row['algorithm']}_{row['mode']}"]['profile']==row['profile']
                mlflow.set_tags(dict(selected_on_2022=str(chosen),algorithm=row['algorithm'],execution=row['mode'],profile=row['profile'],
                    environment_version=cfg['environment_version'],git_commit=cfg['git_commit'],production_promoted='false'))
                params={k:v for k,v in cfg.items() if isinstance(v,(str,float,int,bool))}
                params.update({f'weight_{k}':v for k,v in cfg['input_weights'].items()})
                params.update({f'execution_{k}':v for k,v in cfg['execution'].items()})
                params['selected_steps']=row['selected_steps'];mlflow.log_params(params)
                for name in ('training_config.json','feature_schema.json','normalization.json','complete.json'):
                    mlflow.log_artifact(str(folder/name),'configuration')
                mlflow.log_metrics(numeric(row['validation'],'validation_2022_'))
                mlflow.log_artifacts(str(folder/'optimization'),'optimization')
                for point in pd.read_csv(folder/'optimization/progress.csv').to_dict('records'):
                    step=int(point.get('time/total_timesteps',0));metrics={k.replace('/','_'):float(v) for k,v in point.items() if isinstance(v,(int,float)) and math.isfinite(v)}
                    mlflow.log_metrics(metrics,step=step)
                for result in rows:
                    if result['key']==key and result.get('folder'):
                        mlflow.log_metrics(numeric(result,f"review_{result['period']}_"))
                        mlflow.log_artifacts(result['folder'],f"evaluation/{result['period']}")
                mlflow.log_artifacts(str(folder/f"validation_{row['selected_steps']}"),'evaluation/2022')
                signature=ModelSignature(inputs=Schema([
                    TensorSpec(np.dtype('float32'),(-1,width),'observation'),TensorSpec(np.dtype('float32'),(-1,1,64),'hidden'),
                    TensorSpec(np.dtype('float32'),(-1,1,64),'cell'),TensorSpec(np.dtype('bool'),(-1,),'episode_start')]),
                    outputs=Schema([TensorSpec(np.dtype('float32'),(-1,91),'action'),TensorSpec(np.dtype('float32'),(-1,1,64),'hidden'),TensorSpec(np.dtype('float32'),(-1,1,64),'cell')]))
                with tempfile.TemporaryDirectory(prefix='rl_v6_cost_mlflow_') as temp:
                    temp=Path(temp);bundle=temp/'bundle';bundle.mkdir()
                    for name in ('selected.zip','final.zip','complete.json','training_config.json','feature_schema.json','normalization.json','rng_state.pt','mlflow.json'):
                        shutil.copy2(folder/name,bundle/name)
                    shutil.copytree(folder/'code',bundle/'training_source')
                    code=temp/'models';code.mkdir();(code/'__init__.py').write_text('',encoding='utf-8')
                    shutil.copytree(Path(__file__).parent,code/'rl_sector_allocator_v6_cost_state',ignore=shutil.ignore_patterns('__pycache__','test_*.py'))
                    requirements=[f'{k}=={v}' for k,v in cfg['dependencies'].items()]+['mlflow','cloudpickle','matplotlib','pyarrow']
                    requirements.insert(0,'--extra-index-url https://download.pytorch.org/whl/cpu')
                    info=mlflow.pyfunc.log_model(name='sector_cost_policy',python_model=SectorPolicyModel(),artifacts={'bundle':str(bundle)},
                        code_paths=[str(code)],signature=signature,pip_requirements=requirements,
                        metadata=dict(input_semantics='4881 normalized features in saved schema, weights inside model',state_semantics='explicit recurrent hidden/cell',
                            action_semantics='90 sector residuals and total exposure residual'))
                verify(mlflow.pyfunc.load_model(info.model_uri),folder,width)
                entry.update(model_uri=info.model_uri,model_id=info.model_id,load_verified=True)
                record.update(entry);write_json(folder/'mlflow.json',record);write_json(state_path,state)
                mlflow.log_dict(record,'model_loading.json');mlflow.set_tag('model_load_verified','true')
                print(dict(archived=key,**entry),flush=True)
        mlflow.log_dict(state,'mlflow_models.json')
        mlflow.log_metrics(dict(models_archived=len(state['children']),models_load_verified=sum(bool(c.get('load_verified')) for c in state['children'].values())))
    write_json(state_path,state)
    print(dict(experiment_id=eid,parent_run_id=state['parent_run_id']),flush=True)


if __name__=='__main__':run()
