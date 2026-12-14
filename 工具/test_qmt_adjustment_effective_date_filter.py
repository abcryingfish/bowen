from datetime import datetime
import importlib.util
import sys
from pathlib import Path

import pandas as pd


MODULE_PATH = Path(__file__).with_name("qmt获得股票日频复权因子.py")
SPEC = importlib.util.spec_from_file_location("qmt_adjustment_effective_date_filter", MODULE_PATH)
MODULE = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = MODULE
SPEC.loader.exec_module(MODULE)


def test_filter_uses_beijing_effective_day_and_keeps_neighboring_dates(monkeypatch):
    # QMT milliseconds at 16:00 UTC are 00:00 the next day in Beijing.
    raw = pd.DataFrame(
        {
            "time": [
                int(pd.Timestamp("2026-11-25T16:00:00Z").timestamp() * 1000),
                int(pd.Timestamp("2026-11-26T16:00:00Z").timestamp() * 1000),
                int(pd.Timestamp("2026-11-27T16:00:00Z").timestamp() * 1000),
            ],
            "dr": [1.01, 1.02, 1.03],
        }
    )
    monkeypatch.setattr(MODULE.xtdata, "get_divid_factors", lambda *args: raw.copy())

    result = MODULE.fetch_qmt_divid_factors(
        ["000001.SZ"], datetime(2026, 11, 26), datetime(2026, 11, 26), 0
    )

    assert len(result) == 1
    assert result.iloc[0]["event_date"] == pd.Timestamp("2026-11-25")
    assert result.iloc[0]["dr"] == 1.01
