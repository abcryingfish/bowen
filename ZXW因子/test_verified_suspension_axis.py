"""公告停牌占位跳过，其他股票和真实坏输入保留。"""
import ast
from datetime import datetime, timedelta
from pathlib import Path
import duckdb
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]

def load_function(path, name, scope):
    tree = ast.parse(path.read_text(encoding='utf-8-sig'))
    node = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == name)
    exec(compile(ast.Module(body=[node], type_ignores=[]), str(path), 'exec'), scope)
    return scope[name]

def test_both_readers_skip_only_verified_suspension_before_counting(tmp_path):
    data = pd.DataFrame([
        ['002062.SZ','2021-05-21',4.4,100.],
        ['002062.SZ','2021-05-24',4.46,0.],
        ['002062.SZ','2021-05-25',4.46,0.],
        ['002062.SZ','2021-05-26',4.5,110.],
        ['000001.SZ','2021-05-24',0.,100.],
        ['000001.SZ','2021-05-25',None,120.],
    ], columns=['htsc_code','time','close','volume'])
    data.time = pd.to_datetime(data.time)
    for c in ['open','high','low']:
        data[c] = data.close
    path = tmp_path/'year=2021/month=05/merged.parquet'
    path.parent.mkdir(parents=True)
    data.to_parquet(path, index=False)
    view = load_function(ROOT/'ZXW因子/ZXW策略技术因子生成.py', '_market_daily_view_sql', {})
    with duckdb.connect() as conn:
        conn.execute(view('bars', [path.as_posix()]))
        actual = conn.execute('SELECT htsc_code,time FROM bars ORDER BY htsc_code,time').df()
    read = load_function(ROOT/'实盘环境/实时因子/盘前状态准备.py', '_read_recent_daily',
        dict(Path=Path, pd=pd, duckdb=duckdb, datetime=datetime, timedelta=timedelta, CHIP_HISTORY_START='2010-01-01'))
    recent = read(tmp_path, '2021-05-26', 2)
    assert len(actual) == 4 and len(recent) == 4
    assert recent[recent.htsc_code.eq('002062.SZ')].time.tolist() == list(pd.to_datetime(['2021-05-21','2021-05-26']))
    other = recent[recent.htsc_code.eq('000001.SZ')]
    assert other.close.iloc[0] == 0 and pd.isna(other.close.iloc[1])
    assert len(pd.read_parquet(path)) == 6
