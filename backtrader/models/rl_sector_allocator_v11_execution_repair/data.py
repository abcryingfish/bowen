"""研究版仅复用冻结数据快照，禁止从这里重建或覆盖生产因子。"""
import hashlib
import json
import os
from pathlib import Path

DEST=Path('D:/database/sector_rl/881_v3_exposure80')
EVAL_DEST=Path('D:/database/sector_rl/881_v5_eval_2026_08')


def sha(path):
    h=hashlib.sha256()
    with Path(path).open('rb') as source:
        for block in iter(lambda:source.read(1024*1024),b''):h.update(block)
    return h.hexdigest()


def write_json(path,value):
    path=Path(path);temporary=path.with_name(path.name+'.tmp')
    with temporary.open('w',encoding='utf-8') as target:
        target.write(json.dumps(value,ensure_ascii=False,indent=2,default=str,allow_nan=False))
        target.flush();os.fsync(target.fileno())
    os.replace(temporary,path)
