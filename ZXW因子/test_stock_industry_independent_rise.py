import math

import pandas as pd

from 个股行业独立上涨卖出 import FACTOR_IDS, VARIANTS, calculate


def test_all_variants_capture_persistent_independent_rise(tmp_path):
    days = pd.bdate_range("2024-01-02", periods=700)
    industry_returns = [0.001 if index % 2 else -0.001 for index in range(len(days))]
    industry_returns[-10:] = [0.0] * 10
    stock_returns = [0.2 * value for value in industry_returns]
    stock_returns[-40:] = [0.2 * industry_returns[index] + 0.013
                           for index in range(len(days) - 40, len(days))]

    def prices(returns):
        result = [100.0]
        for value in returns[1:]:
            result.append(result[-1] * math.exp(value))
        return result

    industry = "881102.THS"
    code = "001201.SZ"
    stock_path = tmp_path / "stock_basic_data_daily/year=2026/month=09/merged.parquet"
    index_path = tmp_path / "index_data_daily/year=2026/month=09/merged.parquet"
    stock_path.parent.mkdir(parents=True)
    index_path.parent.mkdir(parents=True)
    pd.DataFrame({"time": days, "htsc_code": code, "close": prices(stock_returns)}).to_parquet(
        stock_path, index=False
    )
    pd.DataFrame({"time": days, "htsc_code": industry, "close": prices(industry_returns)}).to_parquet(
        index_path, index=False
    )
    adjustment_path = tmp_path / "stock_adj_daily/adj_factor_segments.parquet"
    adjustment_path.parent.mkdir()
    pd.DataFrame({"htsc_code": [code], "begin_date": [days[0]], "xdy": [1.0]}).to_parquet(
        adjustment_path, index=False
    )
    members = {"asOf": "2026-12-07", "industries": [{"index": industry, "stocks": [[code, code]]}]}
    result = calculate(tmp_path, members, days[-1], days[-1], [code], VARIANTS)

    assert result.loc[0, list(FACTOR_IDS)].to_dict() == {factor_id: 1.0 for factor_id in FACTOR_IDS}
    assert result.loc[0, "time"] == days[-1]
