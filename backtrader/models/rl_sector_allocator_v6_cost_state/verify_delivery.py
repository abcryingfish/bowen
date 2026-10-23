"""核对MLflow真实附件与模型记录，以及现有网页结果详情的可访问性。"""
import json
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import urlopen
import mlflow
from .data import write_json
from .review import OUT,read
from .archive import TRACKING


def fetch(url):
    with urlopen(url,timeout=30) as response:
        assert response.status==200
        return response.read()


def run():
    state=read(OUT/'mlflow.json')
    assert len(state['children'])==12 and all(c['load_verified'] for c in state['children'].values())
    client=mlflow.MlflowClient(tracking_uri=TRACKING)
    for entry in state['children'].values():
        run=client.get_run(entry['run_id']);assert run.info.status=='FINISHED'
        assert run.data.tags['model_load_verified']=='true'
        assert run.info.experiment_id==state['experiment_id']
        artifacts=client.list_artifacts(entry['run_id'],'configuration')
        assert len(artifacts)==4 and all(a.file_size>0 for a in artifacts)
        assert client.get_logged_model(entry['model_id']).source_run_id==entry['run_id']
    parent=client.get_run(state['parent_run_id']);assert parent.info.status=='FINISHED'
    served=json.loads(fetch('http://127.0.0.1:5000/api/2.0/mlflow/runs/get?'+urlencode({'run_id':state['parent_run_id']})))
    assert served['run']['info']['experiment_id']==state['experiment_id']
    report=fetch('http://127.0.0.1:5000/get-artifact?'+urlencode({'path':'research/report.md','run_uuid':state['parent_run_id']}))
    assert report==(OUT/'report.md').read_bytes()
    pages=[]
    for p in read(OUT/'published.json'):
        result=json.loads(fetch('http://127.0.0.1:8000/api/backtest/history/detail?'+urlencode({'run_tag':p['run_tag']})))['item']
        summary=result['summary']
        assert len(summary['板块持仓周期'])>0 and len(summary['年度回测指标'])==3
        assert 'RLv6成本权重' in result['strategy_name']
        for name in ('position_log','order_log','summary','holding_cycles','yearly_metrics'):
            assert Path(p['saved_paths'][name]).stat().st_size>0
        for path in summary['审计文件'].values():assert Path(path).is_file()
        pages.append(dict(run_tag=p['run_tag'],holding_cycles=len(summary['板块持仓周期']),frontend_detail_passed=True))
    assert len(pages)==4
    validation=dict(passed=True,mlflow_experiment=state['experiment_id'],parent_run_id=state['parent_run_id'],
        model_packages=12,model_load_verified=12,mlflow_http_artifact_verified=True,frontend_records=pages)
    write_json(OUT/'delivery_validation.json',validation)
    client.log_artifact(state['parent_run_id'],str(OUT/'delivery_validation.json'),'research')
    print(json.dumps(validation,ensure_ascii=False,indent=2))


if __name__=='__main__':run()
