"""独立加载已冻结模型进行指定日期回放；不隐式重训或更换输入顺序。"""
import argparse
from pathlib import Path
from .model import PolicyBundle
from .environment import Panel
from .data import EVAL_DEST,sha,write_json
from .evaluation import evaluate
from .research import behavior_audit
from .review import records


def run(bundle_path,start_date,end_date,output,dataset=EVAL_DEST):
    folder=Path(output)
    folder.mkdir(parents=True,exist_ok=False)
    bundle=PolicyBundle(bundle_path);panel=Panel(dataset)
    if list(map(str,panel.codes))!=bundle.codes:raise ValueError('回测板块映射与模型不一致')
    metrics=evaluate(panel,bundle.config,start_date,end_date,bundle.policy,folder)
    audit=behavior_audit(folder,panel,bundle.config);records(folder,panel,bundle.config)
    write_json(folder/'replay_manifest.json',dict(bundle=str(bundle_path),selected_sha256=bundle.complete['selected_sha256'],
        dataset=str(dataset),dataset_sha256=sha(Path(dataset)/'panel.npz'),start=start_date,end=end_date,
        execution=bundle.config.to_dict(),audit=audit,metrics=metrics))
    return metrics


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--bundle',required=True);p.add_argument('--start',required=True)
    p.add_argument('--end',required=True);p.add_argument('--output',required=True);p.add_argument('--dataset',default=str(EVAL_DEST))
    a=p.parse_args();print(run(a.bundle,a.start,a.end,a.output,a.dataset))
