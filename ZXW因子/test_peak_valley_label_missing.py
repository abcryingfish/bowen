import ast
import importlib.util
from pathlib import Path
import numpy as np
import pandas as pd
import polars as pl
import pytest

HERE=Path(__file__).resolve().parent
spec=importlib.util.spec_from_file_location("label_missing_test",HERE/"peak_valley_expost_annotation_v2.py")
labels=importlib.util.module_from_spec(spec);spec.loader.exec_module(labels)

def test_empty_symbol_is_missing_and_other_labels_unchanged():
    days=pd.bdate_range("2026-01-01",periods=80)
    close=pd.DataFrame({"GOOD":10+np.sin(np.arange(80)/5),"EMPTY":np.nan},index=days)
    result=labels.build_peak_valley_expost_v2_label_bundle(close+.2,close-.2,close)
    reference=labels.annotate_peak_valley_ex_post(close.GOOD+.2,close.GOOD-.2,close.GOOD)
    assert result["missing_input_codes"]==["EMPTY"]
    for key,frame in result["factor_dfs"].items():
        assert frame.EMPTY.isna().all()
        pd.testing.assert_series_equal(frame.GOOD,reference[key],check_names=False)

def test_scoped_generation_does_not_refresh_unrelated_labels():
    source=ast.parse((HERE/"ZXW策略技术因子生成.py").read_text(encoding="utf-8"))
    node=next(n for n in source.body if isinstance(n,ast.Assign)
        and any(isinstance(t,ast.Name) and t.id=="_PEAK_VALLEY_V2_NEEDS_REFRESH" for t in n.targets))
    for scoped,expected in [(True,False),(False,True)]:
        scope=dict(_peak_valley_v2_refresh_plan={"needs_refresh":True},SCOPED_RUN=scoped)
        exec(compile(ast.Module(body=[node],type_ignores=[]),"label_scope","exec"),scope)
        assert scope["_PEAK_VALLEY_V2_NEEDS_REFRESH"] is expected


@pytest.mark.parametrize("multi_index",[False,True])
def test_observed_missing_rows_survive_without_copying_large_metadata(multi_index):
    source=HERE/"ZXW策略技术因子生成.py"
    node=next(n for n in ast.parse(source.read_text(encoding="utf-8")).body
        if isinstance(n,ast.FunctionDef) and n.name=="_factor_month_to_long_polars")
    scope=dict(pd=pd,np=np,pl=pl)
    exec(compile(ast.Module(body=[node],type_ignores=[]),str(source),"exec"),scope)
    class NoDeepcopy(list):
        def __deepcopy__(self,memo):raise AssertionError("禁止复制全历史观测键")
    dates=pd.to_datetime(["2026-11-13","2026-11-16"])
    frame=pd.DataFrame({"A":[np.nan,1.],"B":[np.nan,0.]},index=dates)
    keys=NoDeepcopy([(dates[0],"A"),(dates[1],"A"),(dates[1],"B")])
    frame.attrs["observed_key_names"]=["time","htsc_code"]
    frame.attrs["observed_keys"]=pd.MultiIndex.from_tuples(keys,names=["time","htsc_code"]) if multi_index else keys
    result=scope["_factor_month_to_long_polars"](frame,dates[0],dates[1],drop_null_values=True).to_pandas()
    assert list(zip(result.time,result.htsc_code))==[(dates[0],"A"),(dates[1],"A"),(dates[1],"B")]
    assert np.isnan(result.value.iloc[0]) and result.value.iloc[1:].tolist()==[1.,0.]
    assert len(frame.attrs["observed_keys"])==3 and np.isnan(frame.to_numpy(copy=False)[0,0])


def test_unconfirmed_label_keeps_observed_nulls_and_excludes_matrix_padding():
    source=HERE/"ZXW策略技术因子生成.py"
    nodes=[n for n in ast.parse(source.read_text(encoding="utf-8")).body
           if isinstance(n,ast.FunctionDef) and n.name in
           {"_attach_observed_factor_keys","_factor_month_to_long_polars"}]
    scope=dict(pd=pd,np=np,pl=pl)
    exec(compile(ast.Module(body=nodes,type_ignores=[]),str(source),"exec"),scope)
    dates=pd.to_datetime(["2026-11-13","2026-11-16"])
    frames=[pd.DataFrame(np.nan,index=dates,columns=["A","B"]) for _ in range(2)]
    observed=pd.MultiIndex.from_tuples([(dates[0],"A"),(dates[1],"A"),(dates[1],"B"),
        (dates[1],"OUTSIDE")],names=["time","htsc_code"])
    scope["_attach_observed_factor_keys"](frames,observed)
    assert frames[0].attrs["observed_keys"] is frames[1].attrs["observed_keys"]
    for frame in frames:
        result=scope["_factor_month_to_long_polars"](frame,dates[0],dates[1],drop_null_values=True)
        assert result.height==3 and result["value"].null_count()==3
        assert set(result["htsc_code"])=={"A","B"}
