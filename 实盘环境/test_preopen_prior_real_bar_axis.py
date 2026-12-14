"""V6盘前依赖不得随同批证券的交易日集合变化。"""
from pathlib import Path
import importlib.util
import numpy as np
import pandas as pd


def test_prior_signals_are_invariant_to_other_stocks_calendar():
    path = Path(__file__).parent / '实时因子/盘前状态准备.py'
    spec = importlib.util.spec_from_file_location('preopen_prior_axis_test', path)
    prep = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(prep)
    # Real regression inputs include both a spurious hit and a missing hit in the old path.
    combined = pd.read_parquet(Path(__file__).parent / 'testdata/preopen_prior_real_bar_axis.parquet')
    batch = prep.compute_prior_states_wide(combined, pd.DataFrame())
    for code, frame in combined.groupby('htsc_code'):
        alone = prep.compute_prior_states_wide(frame, pd.DataFrame())
        np.testing.assert_array_equal(batch[code], alone[code])
    np.testing.assert_array_equal(batch['002129.SZ'], [0., 0., 0., 0.])
    np.testing.assert_array_equal(batch['600678.SH'], [0., 0., 0., 1.])
    np.testing.assert_array_equal(batch['688228.SH'], [0., 0., 0., 0.])
