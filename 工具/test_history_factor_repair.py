"""逐行历史修复、备份及中断恢复的隔离测试。"""
import importlib.util
from pathlib import Path

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

spec = importlib.util.spec_from_file_location('history_repair',Path(__file__).with_name('核验并修复历史因子.py'))
repair = importlib.util.module_from_spec(spec)
spec.loader.exec_module(repair)


def case(tmp_path):
    base = tmp_path/'formal'
    formal = base/'factor=test/year=2026/month=11/merged.parquet'
    formal.parent.mkdir(parents=True)
    data = pd.DataFrame({'htsc_code':['A','B','C'],'time':pd.to_datetime(['2026-11-09']*3),
                         'value':np.array([0.,1.,np.nan],dtype='float32')})
    data.to_parquet(formal,index=False)
    changes = data.iloc[[0]].rename(columns={'value':'old_value'}).copy()
    changes['new_value'] = 1.
    return base,formal,data,changes


def test_preserves_untouched_rows_schema_and_original(tmp_path):
    base,path,data,changes = case(tmp_path)
    before = repair.sha(path)
    item = repair.stage_partition(path,changes,tmp_path/'candidate.parquet')
    assert repair.sha(path)==before
    actual = pd.read_parquet(item['candidate'])
    assert actual.value.iloc[0]==1 and np.isnan(actual.value.iloc[2])
    pd.testing.assert_frame_equal(data.iloc[1:],actual.iloc[1:],check_exact=True)
    assert pq.ParquetFile(path).schema_arrow==pq.ParquetFile(item['candidate']).schema_arrow


@pytest.mark.parametrize('problem',['duplicate','missing','stale','overflow','noop'])
def test_rejects_invalid_patch(tmp_path,problem):
    base,path,data,changes = case(tmp_path)
    if problem=='duplicate': changes=pd.concat([changes,changes])
    if problem=='missing': changes['htsc_code']='D'
    if problem=='stale': changes['old_value']=4.
    if problem=='overflow': changes['new_value']=1e50
    if problem=='noop': changes['new_value']=0.
    with pytest.raises(ValueError):
        repair.stage_partition(path,changes,tmp_path/'candidate.parquet')
    pd.testing.assert_frame_equal(pd.read_parquet(path),data)


def test_publish_backup_and_resume(tmp_path):
    base,path,data,changes = case(tmp_path)
    item=repair.stage_partition(path,changes,tmp_path/'candidate.parquet')
    manifest={'status':'staged','partitions':[item]}
    dest=tmp_path/'manifest.json'
    backup=tmp_path/'backups'
    repair.publish_manifest(manifest,dest,formal_root=base,backup_root=backup)
    assert manifest['status']=='published'
    assert repair.sha(Path(item['backup']))==item['original_sha256']
    assert repair.sha(path)==item['candidate_sha256']
    manifest['status']='publishing'
    repair.publish_manifest(manifest,dest,formal_root=base,backup_root=backup)
    assert repair.sha(Path(item['backup']))==item['original_sha256']


def test_no_publish_when_other_writer_changes_original(tmp_path):
    base,path,data,changes = case(tmp_path)
    item=repair.stage_partition(path,changes,tmp_path/'candidate.parquet')
    data.loc[1,'value']=9
    data.to_parquet(path,index=False)
    with pytest.raises(RuntimeError,match='其他任务'):
        repair.publish_manifest({'status':'staged','partitions':[item]},tmp_path/'manifest.json',
                                formal_root=base,backup_root=tmp_path/'backups')
    assert pd.read_parquet(path).value.iloc[0]==0


def test_backup_must_be_outside_factor_root(tmp_path):
    base,path,data,changes=case(tmp_path)
    item=repair.stage_partition(path,changes,tmp_path/'candidate.parquet')
    with pytest.raises(ValueError,match='正式因子库之外'):
        repair.publish_manifest({'status':'staged','partitions':[item]},tmp_path/'manifest.json',
                                formal_root=base,backup_root=base/'backup')


def test_explicit_missing_key_addition_preserves_all_originals(tmp_path):
    base,path,data,changes=case(tmp_path)
    changes['htsc_code']='D'
    changes['old_value']=np.nan
    changes['old_present']=False
    item=repair.stage_partition(path,changes,tmp_path/'candidate.parquet')
    actual=pd.read_parquet(item['candidate'])
    assert item['inserted_rows']==1 and len(actual)==4
    pd.testing.assert_frame_equal(actual.iloc[:3],data,check_exact=True)
    assert actual.iloc[-1].htsc_code=='D' and actual.iloc[-1].value==1


def test_rejects_changed_or_added_patch_after_staging(tmp_path):
    path=tmp_path/'patch.parquet'
    pd.DataFrame({'value':[1.]}).to_parquet(path,index=False)
    manifest={'patch_sources':[{'path':str(path),'sha256':repair.sha(path)}]}
    repair.verify_patch_sources(manifest,tmp_path)
    pd.DataFrame({'value':[2.]}).to_parquet(path,index=False)
    with pytest.raises(RuntimeError,match='准备后变化'):
        repair.verify_patch_sources(manifest,tmp_path)
    manifest['patch_sources'][0]['sha256']=repair.sha(path)
    pd.DataFrame({'value':[1.]}).to_parquet(tmp_path/'new.parquet',index=False)
    with pytest.raises(RuntimeError,match='集合已变化'):
        repair.verify_patch_sources(manifest,tmp_path)


def test_resume_after_replace_before_checkpoint(tmp_path,monkeypatch):
    import json
    base,path,data,changes=case(tmp_path)
    second=base/'factor=second/year=2026/month=11/merged.parquet'
    second.parent.mkdir(parents=True);data.to_parquet(second,index=False)
    manifest={'status':'staged','partitions':[
        repair.stage_partition(path,changes,tmp_path/'one.parquet'),
        repair.stage_partition(second,changes,tmp_path/'two.parquet')]}
    dest=tmp_path/'manifest.json';replace=repair.os.replace
    def interrupted(source,target):
        if Path(target)==second:raise OSError('simulated interruption')
        return replace(source,target)
    monkeypatch.setattr(repair.os,'replace',interrupted)
    with pytest.raises(OSError):
        repair.publish_manifest(manifest,dest,formal_root=base,backup_root=tmp_path/'backup')
    disk=json.loads(dest.read_text(encoding='utf-8'))
    assert disk['status']=='backed_up'
    monkeypatch.setattr(repair.os,'replace',replace)
    repair.publish_manifest(disk,dest,formal_root=base,backup_root=tmp_path/'backup')
    assert disk['status']=='published'
    for item in disk['partitions']:
        assert repair.sha(Path(item['backup']))==item['original_sha256']
        assert repair.sha(Path(item['formal']))==item['candidate_sha256']


def test_explicit_unknown_correction_preserves_float_schema(tmp_path):
    _,path,data,changes=case(tmp_path)
    changes['new_value']=np.nan
    item=repair.stage_partition(path,changes,tmp_path/'candidate.parquet')
    actual=pq.ParquetFile(item['candidate']).read()
    assert actual.schema==pq.ParquetFile(path).schema_arrow
    assert pd.isna(actual.to_pandas().value.iloc[0])
    pd.testing.assert_frame_equal(actual.to_pandas().iloc[1:],data.iloc[1:],check_exact=True)
