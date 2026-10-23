from pathlib import Path
import sys
import numpy as np
import pandas as pd
import pytest

sys.path.append(str(Path(__file__).resolve().parent))
from formula import Program, reference, OUTPUTS


def fixture_data(p,n=800):
    rng=np.random.default_rng(731)
    c=10*np.exp(np.cumsum(rng.normal(0,0.027,n)))
    o=c*np.exp(rng.normal(0,0.008,n))
    h=np.maximum(c,o)*1.015
    l=np.minimum(c,o)*0.985
    data={"O":o,"H":h,"L":l,"C":c,"V":np.full(n,10000.)}
    for name in p.costs:
        data[name]=pd.Series(c).rolling(30,min_periods=1).mean().to_numpy()*(0.7+int(name[4:])*0.006)
    return data


@pytest.fixture(scope="module")
def program(tmp_path_factory):
    p=Program(); run=p.native(tmp_path_factory.mktemp("tdx_cpp"))
    return p,run


def test_python_cpp_all_intermediates(program):
    p,run=program
    data=fixture_data(p)
    expected=p.python(data)
    actual=run(data)
    for name in expected:
        np.testing.assert_allclose(actual[name],expected[name],rtol=2e-10,atol=2e-9,equal_nan=True,err_msg=name)
    assert actual["五日内六级"][:249].sum()==0
    assert np.all(actual["五日内六级"]<=actual["五日内六级（去掉集中总）"])
    pd.testing.assert_series_equal(
        pd.Series(actual["超强底"]).rolling(5,min_periods=1).max(),
        pd.Series(actual["五日内六级"]),check_names=False)


def test_prefix_no_future_dependency(program):
    p,run=program
    data=fixture_data(p)
    full=run(data)
    for stop in [1,9,249,250,500,799]:
        short=run({k:v[:stop] for k,v in data.items()})
        for name in OUTPUTS+["五日内六级（去掉集中总）"]:
            np.testing.assert_allclose(short[name],full[name][:stop],atol=1e-10,rtol=1e-10,equal_nan=True,err_msg=f"{stop}/{name}")


def test_boundaries_and_array_periods():
    x=np.array([1.,3.,1.,2.]); period=np.full(4,4.)
    assert reference("LLVBARS",[x,period])[-1]==1
    assert reference("LOWRANGE",[np.array([4.,3.,2.])]).tolist()==[0,1,2]
    assert reference("LOWRANGE",[np.array([3.,3.,2.])]).tolist()==[0,0,2]
    assert reference("HHV",[x,np.zeros(4)]).tolist()==[1,3,3,3]
    a=reference("REF",[x,np.array([0,1,2,1])])
    assert a.tolist()==[1,1,1,1]
    assert np.isnan(reference("div",[x,np.zeros(4)])).all()
    assert reference("BARSLAST",[np.zeros(4)]).tolist()==[1,2,3,4]
    np.testing.assert_allclose(reference("STD",[np.arange(20.),np.full(20,20.)])[-1],np.std(np.arange(20.)))


def test_empty_single_missing_invalid(program):
    p,run=program
    for n in [0,1]:
        data=fixture_data(p,n)
        r=run(data); py=p.python(data)
        for k in r:np.testing.assert_allclose(r[k],py[k],equal_nan=True)
    data=fixture_data(p,50)
    data["C"][3]=np.nan
    with pytest.raises(ValueError):run(data)
    data=fixture_data(p,50)
    del data["cost33"]
    with pytest.raises(ValueError):run(data)
    data=fixture_data(p,50)
    data["V"][:]=0
    assert np.all(run(data)["五日内六级"]==0)
    for k in p.costs:data[k][:]=np.nan
    assert np.all(run(data)["五日内六级"]==0)


def test_parser_order_and_reject():
    p=Program("X:=1>0>0; Y:=1 OR 0 AND 0;")
    data={k:np.ones(2) for k in p.input_order}
    assert p.python(data)["X"].tolist()==[1,1]
    assert p.python(data)["Y"].tolist()==[1,1]
    with pytest.raises(ValueError):Program("X:=UNSUPPORTED(C);")
    with pytest.raises(ValueError):Program("X:=C;X:=O;")
    with pytest.raises(ValueError):Program("X:=__import__('os');")


def test_drawnull_guard_is_not_general_nan_equality(tmp_path):
    p=Program("X:=REF(C,3); Y:=IF(X=DRAWNULL,0,1); Z:=X=X;")
    data={k:np.ones(5) for k in p.input_order}
    a=p.python(data);b=p.native(tmp_path)(data)
    assert a["Y"].tolist()==[0,0,0,1,1]
    assert a["Z"].tolist()==[0,0,0,1,1]
    for k in a:np.testing.assert_allclose(a[k],b[k],equal_nan=True)
