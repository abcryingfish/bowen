"""Recheck frozen trial inputs against the current Python and generated C++."""
from pathlib import Path
import argparse
import hashlib
import json
import time
import numpy as np
import pandas as pd
from formula import Program
from run_trial import CODES,SIGNALS,label


def main():
    ap=argparse.ArgumentParser()
    ap.add_argument("directory",type=Path)
    args=ap.parse_args()
    root=args.directory.resolve()
    p=Program();native=p.native(root/"build")
    rows=[];max_errors={}
    for i,code in enumerate(CODES,1):
        frame=pd.read_parquet(root/f"{code}_inputs.parquet")
        stored=pd.read_parquet(root/f"{code}_all_factors.parquet")
        inputs={k:frame[k].to_numpy() for k in p.input_order}
        t0=time.perf_counter();cpp=native(inputs);nt=time.perf_counter()-t0
        t0=time.perf_counter();py=p.python(inputs);pt=time.perf_counter()-t0
        for k in cpp:
            np.testing.assert_allclose(cpp[k],py[k],atol=1e-8,rtol=1e-8,equal_nan=True,err_msg=f"{code}/{k}/python")
            if k=="DRAWNULL":continue
            np.testing.assert_allclose(cpp[k],stored[label(k)],atol=1e-8,rtol=1e-8,equal_nan=True,err_msg=f"{code}/{k}/saved")
            valid=np.isfinite(cpp[k])&np.isfinite(py[k])
            error=float(np.max(np.abs(cpp[k][valid]-py[k][valid]))) if valid.any() else 0.
            max_errors[k]=max(max_errors.get(k,0),error)
            if k in SIGNALS:
                assert np.array_equal(cpp[k],py[k]),(code,k)
                assert np.array_equal(cpp[k],stored[label(k)]),(code,k)
        for stop in sorted(set([1,9,249,250,len(frame)//2,len(frame)-1])):
            partial=native({k:v[:stop] for k,v in inputs.items()})
            for k in SIGNALS:np.testing.assert_array_equal(partial[k],cpp[k][:stop],err_msg=f"{code}/{k}/prefix")
        rows.append({"code":code,"bars":len(frame),"python_seconds":pt,"native_seconds":nt,"status":"PASS"})
        print(f"[{i}/20] {code} frozen inputs PASS",flush=True)
    report={"status":"PASS","source_sha256":{f:hashlib.sha256((Path(__file__).parent/f).read_bytes()).hexdigest()
            for f in ["formula.py","native_runtime.hpp","原始公式.tdx"]},
            "native_library":native.dll,"per_stock":rows,"max_abs_errors":max_errors,
            "signal_mismatch_count":0,"prefix_checks":len(CODES)*6}
    (root/"final_verification.json").write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding="utf-8")
    print("ALL_20_STOCKS_PASS",flush=True)


if __name__=="__main__":main()
