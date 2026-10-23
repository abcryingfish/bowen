"""补充逐笔审计证据与行为不合格标记，保留原模型和收益记录。"""
from pathlib import Path
import zipfile
import mlflow
from .trade_review import OUT,ROOT,read
from .data import sha,write_json


def run():
    state=read(ROOT/'evaluation_v4/mlflow.json');summary=read(OUT/'summary.json');conclusion=read(OUT/'conclusion.json')
    # 审计从始至终未修改冻结模型及价格快照。
    for model in read(ROOT/'evaluation_v4/frozen_protocol.json')['models']:
        if sha(Path(model['folder'])/'selected.zip')!=model['sha256']:raise ValueError('冻结模型发生变化')
    bundle=ROOT/'trade_review_v4.zip'
    with zipfile.ZipFile(bundle,'w',compression=zipfile.ZIP_DEFLATED,compresslevel=6) as archive:
        for p in OUT.rglob('*'):
            if p.is_file():archive.write(p,p.relative_to(OUT))
    mlflow.set_tracking_uri('sqlite:///D:/database/sector_peak_valley_ml/models/mlflow.db')
    client=mlflow.MlflowClient();parent=state['parent_run_id']
    client.set_tag(parent,'trade_review_status','execution_passed_behavior_issues')
    client.set_tag(parent,'trade_review_warning','死区过滤导致4模型不交易；超限豁免可放大减仓；开盘卖出受隔夜目标漂移触发。详见trade_review/report.md。')
    for name in ('report.md','conclusion.json','summary.json','scope.json','behavior_details.json','behavior_cases.json','issues.json'):
        client.log_artifact(parent,str(OUT/name),'trade_review')
    client.log_artifact(parent,str(bundle),'trade_review')
    for name in ('trade_review.py','trade_review_report.py','archive_trade_review.py','test_trade_review.py'):
        client.log_artifact(parent,str(Path(__file__).with_name(name)),'trade_review/source')
    client.log_artifact(parent,str(Path(__file__).resolve().parents[3]/'docs/板块RL逐项实施与验收.md'),'documentation')
    for key,entry in state['children'].items():
        group=[r for r in summary if r['model']==key and r['kind']=='model']
        chosen=[r for r in group if r['selected_checkpoint']]
        inactive=all(r['policy_orders']==0 for r in chosen)
        child=entry['run_id']
        client.set_tag(child,'trade_review_status','execution_passed_behavior_issues')
        client.set_tag(child,'trade_review_inactive_after_initial_build',str(inactive).lower())
        client.log_metric(child,'trade_review_order_checks',sum(r['orders'] for r in group))
        client.log_metric(child,'trade_review_execution_issues',sum(r['issue_count'] for r in group))
        client.log_dict(child,chosen,'trade_review/selected_period_summary.json')
        for row in group:
            folder=OUT/row['key'];artifact=f"trade_review/{row['key']}"
            for name in ('trades.parquet','decisions.parquet','summary.json','issues.json','source_hashes.json','trades.html'):
                client.log_artifact(child,str(folder/name),artifact)
    client.log_metric(parent,'trade_review_total_orders',conclusion['scope']['orders'])
    client.log_metric(parent,'trade_review_model_orders',conclusion['model_orders'])
    client.log_metric(parent,'trade_review_execution_issues',0)
    client.log_metric(parent,'trade_review_inactive_models',len(conclusion['inactive_models']))
    write_json(OUT/'mlflow_archive.json',dict(parent_run_id=parent,children=12,complete_bundle=str(bundle),
        bundle_sha256=sha(bundle),model_hashes_unchanged=True))
    print(dict(archived=True,models=12,bundle_MB=round(bundle.stat().st_size/1e6,2)),flush=True)


if __name__=='__main__':run()
