"""单进程依次启动独立训练；每项完成与重载验收后才开始下一项。"""
import json
import subprocess
import sys
from pathlib import Path

ROOT=Path('D:/database/sector_rl/training_v6_cost_state')
MODULE='models.rl_sector_allocator_v6_cost_state.training'


def run():
    ROOT.mkdir(exist_ok=True)
    protocol=Path(__file__).with_name('research_protocol.json').read_bytes()
    frozen=ROOT/'research_protocol.json'
    if frozen.exists():assert frozen.read_bytes()==protocol
    else:frozen.write_bytes(protocol)
    rows=[]
    for mode in ('next_open','close'):
        for algorithm,seed in [('ppo',29),('lstm_ppo',11)]:
            for profile in ('balanced','pnl_cost_2x','pnl_cost_4x'):
                folder=ROOT/algorithm/mode/profile/f'seed_{seed}'
                complete=folder/'complete.json'
                if not complete.exists():
                    command=[sys.executable,'-u','-X','faulthandler','-c',
                        "import sys,runpy; sys.path.append('backtrader'); runpy.run_module('"+MODULE+"',run_name='__main__')",
                        '--algorithm',algorithm,'--mode',mode,'--profile',profile,'--seed',str(seed)]
                    result=subprocess.run(command)
                    if result.returncode:
                        raise RuntimeError(f'训练失败，停止后续任务: {algorithm} {mode} {profile} exit={result.returncode}')
                done=json.loads(complete.read_text(encoding='utf-8'))
                assert done['reload_replay_passed']
                current=json.loads(Path(__file__).with_name('input_weights.json').read_text(encoding='utf-8'))['profiles'][profile]
                saved=json.loads((folder/'training_config.json').read_text(encoding='utf-8'))
                assert saved['input_weights']==current,'已训练同名权重被修改，须新研究目录，禁止静默跳过'
                rows.append(done)
                (ROOT/'series_progress.json').write_text(json.dumps(dict(completed=len(rows),total=12,last=str(folder)),ensure_ascii=False,indent=2),encoding='utf-8')
    (ROOT/'summary.json').write_text(json.dumps(rows,ensure_ascii=False,indent=2),encoding='utf-8')
    print('Training series complete: 12 candidates, replay verified.',flush=True)


if __name__=='__main__':run()
