"""单因子缓存归属、版本、原子写入及五日保留边界。"""
import importlib.util
import json
from pathlib import Path

import pandas as pd
import pytest

spec = importlib.util.spec_from_file_location("independent_state_test", Path(__file__).with_name("因子热缓存管理.py"))
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def test_independent_versions_snapshots_and_idempotence(tmp_path):
    for name in ("a", "b"):
        cache = module.IndependentFactorState(tmp_path, name, "v1")
        for day in pd.bdate_range("2026-11-02", periods=8):
            cache.stage("STOCK", day, {"remaining": [0, 4], "unknown": None})
            cache.commit(day, batch_complete=True, expected_codes={"STOCK"})
        assert len(list(cache.directory.glob("state_*.parquet"))) == 5
        before = cache.path.read_bytes()
        cache.stage("STOCK", day, {"remaining": [0, 4], "unknown": None})
        assert cache.commit(day, batch_complete=True) is False
        assert cache.path.read_bytes() == before
    assert not module.IndependentFactorState(tmp_path, "a", "v2").rows
    assert module.IndependentFactorState(tmp_path, "b", "v1").rows["STOCK"]["payload"]["unknown"] is None


@pytest.mark.parametrize("complete,scoped", [(False, False), (True, True)])
def test_failed_or_subset_run_does_not_publish_or_prune(tmp_path, complete, scoped):
    cache = module.IndependentFactorState(tmp_path, "a", "v1")
    cache.stage("A", "2026-11-19", {"x": 1})
    cache.commit("2026-11-19", batch_complete=True)
    before = cache.path.read_bytes()
    cache.stage("A", "2026-11-20", {"x": 2})
    assert not cache.commit("2026-11-20", batch_complete=complete, scoped_run=scoped)
    assert cache.path.read_bytes() == before
    assert len(list(cache.directory.glob("state_*.parquet"))) == 1


def test_corrupt_unknown_and_missing_codes_are_rejected(tmp_path):
    cache = module.IndependentFactorState(tmp_path, "a", "v1")
    with pytest.raises(ValueError):
        cache.stage("A", "2026-11-20", {"x": float("nan")})
    cache.stage("A", "2026-11-20", {"x": None})
    with pytest.raises(ValueError, match="应有证券"):
        cache.commit("2026-11-20", batch_complete=True, expected_codes={"A", "B"})
    assert not cache.path.exists()
    with pytest.raises(ValueError, match="倒退"):
        cache.stage("A", "2026-11-19", {"x": 0})


def test_prefix_guard_allows_append_but_rejects_consumed_revision(tmp_path):
    path = tmp_path / "factor=mac_total/year=2026/month=11/merged.parquet"
    path.parent.mkdir(parents=True)
    frame = pd.DataFrame(dict(htsc_code=["A"], time=pd.to_datetime(["2026-11-19"]), value=[1.]))
    frame.to_parquet(path, index=False)
    original = module.factor_prefix_provenance(tmp_path, {"mac_total"}, "2026-11-19")
    extra = pd.DataFrame(dict(htsc_code=["A"], time=pd.to_datetime(["2026-11-20"]), value=[0.]))
    pd.concat([frame, extra]).to_parquet(path, index=False)
    module.assert_factor_prefix_unchanged(tmp_path, {"mac_total"}, "2026-11-19", original)
    frame.loc[0, "value"] = 0.
    pd.concat([frame, extra]).to_parquet(path, index=False)
    with pytest.raises(ValueError, match="历史依赖发生修订"):
        module.assert_factor_prefix_unchanged(tmp_path, {"mac_total"}, "2026-11-19", original)


def test_new_version_cannot_roll_back_date_and_concurrent_writer_cannot_overwrite(tmp_path):
    original=module.IndependentFactorState(tmp_path,"a","v1")
    original.stage("A","2026-11-19",{"x":1})
    original.commit("2026-11-19",batch_complete=True)
    other=module.IndependentFactorState(tmp_path,"a","v1")
    original.stage("A","2026-11-20",{"x":2})
    original.commit("2026-11-20",batch_complete=True)
    other.stage("A","2026-11-20",{"x":99})
    with pytest.raises(RuntimeError,match="其他运行"):
        other.commit("2026-11-20",batch_complete=True)
    newer=module.IndependentFactorState(tmp_path,"a","v2")
    newer.stage("A","2026-11-19",{"x":1})
    with pytest.raises(ValueError,match="版本切换时日期倒退"):
        newer.commit("2026-11-19",batch_complete=True)
    assert module.IndependentFactorState(tmp_path,"a","v1").rows["A"]["payload"]=={"x":2}


def test_memory_decoding_reuse_keeps_factor_files_and_nested_states_independent(tmp_path):
    for key in ['factor_a','factor_b']:
        store=module.IndependentFactorState(tmp_path,key,'v1')
        store.stage('A','2026-11-20',{'nested':{'x':[1,None]}})
        store.commit('2026-11-20',batch_complete=True)
    a=module.IndependentFactorState(tmp_path,'factor_a','v1')
    b=module.IndependentFactorState(tmp_path,'factor_b','v1')
    assert a.path!=b.path
    original=b.path.read_bytes()
    payload=a.rows['A']['payload']
    with pytest.raises(TypeError,match='只读'):payload['nested']['x'][0]=99
    with pytest.raises(TypeError,match='只读'):payload['nested']['x'].append(2)
    with pytest.raises(TypeError,match='只读'):payload['nested'].update(x=2)
    a.stage('A','2026-11-20',{'nested':{'x':[2,None]}})
    a.commit('2026-11-20',batch_complete=True)
    assert b.path.read_bytes()==original
    assert b.rows['A']['payload']['nested']['x']==[1,None]


def test_producer_namespace_is_not_inferred_as_parquet_data(tmp_path):
    cache=module.IndependentFactorState(tmp_path,"a","v1",namespace="producer_a")
    cache.stage("A","2026-11-20",{"value":1})
    assert cache.commit("2026-11-20",batch_complete=True)
    restored=module.IndependentFactorState(tmp_path,"a","v1",namespace="producer_a")
    assert restored.rows["A"]["payload"]=={"value":1}
    assert restored.status=="ready"
    other=module.IndependentFactorState(tmp_path,"a","v1",namespace="producer_b")
    assert not other.rows


def test_large_payload_lossless_serialization_and_immutable_snapshots(tmp_path):
    import pyarrow.parquet as pq
    payload={"nested":[{"value":i/7,"unknown":None,"text":"中文状态"} for i in range(700)]}
    frozen=module.freeze_factor_payload(payload)
    assert module.freeze_factor_payload(frozen) is frozen
    stores=[module.IndependentFactorState(tmp_path,k,"v1") for k in ['large_a','large_b']]
    for store in stores:
        store.stage('A','2026-11-19',frozen)
        store.commit('2026-11-19',batch_complete=True)
    encoded=pq.ParquetFile(stores[0].path).read(columns=['payload']).column(0)[0].as_py()
    assert json.loads(encoded)==payload
    assert module.IndependentFactorState(tmp_path,'large_a','v1').rows['A']['payload']==payload
    snapshot=stores[0].directory/'state_20261119.parquet';before=snapshot.read_bytes()
    other_before=stores[1].path.read_bytes()
    stores[0].stage('A','2026-11-20',{'new':1})
    stores[0].commit('2026-11-20',batch_complete=True)
    assert snapshot.read_bytes()==before
    assert stores[1].path.read_bytes()==other_before


def test_explicit_deepcopy_yields_owned_mutable_state():
    import copy
    state=module.freeze_factor_payload({'nested':{'items':[1,None]}})
    working=copy.deepcopy(state)
    working['nested']['items'].append(2)
    assert state['nested']['items']==[1,None]
    assert working['nested']['items']==[1,None,2]
