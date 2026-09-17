import numpy as np
import pandas as pd

from .config import SIGNAL_COLUMNS
from .train import run_seed


def test_run_seed_rebalances_during_test_without_updates():
    rows = []
    codes = [f"881{101 + i:03d}.THS" for i in range(25)]
    dates = pd.date_range("2020-01-01", periods=25, freq="D")
    for day_index, date in enumerate(dates):
        for code_index, code in enumerate(codes):
            row = {"htsc_code": code, "time": date, "current_return_1d": 0.01 * ((day_index + code_index) % 3 - 1), "next_close_return": 0.002 * ((code_index % 5) + 1)}
            row.update({column: 0.1 + 0.01 * ((day_index * (code_index + 1)) % 17) for column in SIGNAL_COLUMNS})
            rows.append(row)
    frame = pd.DataFrame(rows)
    result = run_seed(frame, 42, "2020-01-10", "2020-01-16")
    records = pd.DataFrame(result["records"])
    test = records.loc[records["phase"].eq("test")]
    assert len(test) > 2
    assert float(test["turnover"].sum()) > 0.0
