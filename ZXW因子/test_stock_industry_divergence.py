import math

import duckdb
import pandas as pd

from 个股行业背离卖出 import calculate


def _price_path(start, log_returns):
    values = [start]
    for log_return in log_returns:
        values.append(values[-1] * math.exp(log_return))
    return values


def test_beta_alpha_divergence_and_missing_inputs(tmp_path):
    days = pd.bdate_range("2026-01-01", periods=80)
    cases = [
        ("alpha_hit", 0.10, 0.004, -0.001, 1),
        ("higher_beta_hit", 0.95, 0.004, -0.001, 1),
        ("beta_too_high", 1.20, 0.004, -0.001, 0),
        ("alpha_too_small", 0.10, 0.0002, -0.001, 0),
        ("beta_zero", 0.00, 0.004, -0.001, 0),
        ("beta_negative", -0.10, 0.004, -0.001, 0),
        ("sector_up", 0.10, 0.004, 0.001, 0),
        ("stock_down", 0.10, -0.004, -0.001, 0),
        ("one_day_divergence", 0.10, 0.004, 0.001, 1),
        ("opposite_today", 0.10, 0.004, -0.001, 0),
    ]
    stock_rows, index_rows, groups = [], [], []
    index_logs = {}
    sector_logs_by_case = {}
    alpha_stock_prices = None

    for name, beta, alpha, final_index_return, _ in cases:
        index_code = f"I_{name}"
        code = name.upper()
        log_returns = [
            final_index_return if step >= 65 else (0.01 if step % 2 else -0.01)
            for step in range(1, len(days))
        ]
        stock_logs = [beta * value + alpha for value in log_returns]
        if name == "one_day_divergence":
            log_returns[-1] = -0.002
        if name == "opposite_today":
            log_returns[-1] = 0.002
            stock_logs[-1] = -0.003
        index_prices = _price_path(100, log_returns)
        stock_prices = _price_path(100, stock_logs)
        groups.append({"index": index_code, "stocks": [[code, code]]})
        index_logs[index_code] = list(zip(days, index_prices))
        sector_logs_by_case[name] = log_returns
        stock_rows.extend((day, code, price) for day, price in zip(days, stock_prices))
        if name == "alpha_hit":
            alpha_stock_prices = stock_prices

    # 基准日缺股价、未映射股票和行业当前端点缺价都应保留为未知。
    groups[0]["stocks"].append(["SUSPENDED", "SUSPENDED"])
    groups[0]["stocks"].append(["SPARSE_CONTEXT", "SPARSE_CONTEXT"])
    stock_rows.extend(
        (day, "SUSPENDED", price)
        for index, (day, price) in enumerate(zip(days, alpha_stock_prices))
        if index != len(days) - 16
    )
    stock_rows.extend(
        (day, "SPARSE_CONTEXT", price)
        for index, (day, price) in enumerate(zip(days, alpha_stock_prices))
        if index != 19
    )
    stock_rows.extend((day, "UNMAPPED", price) for day, price in zip(days, alpha_stock_prices))
    groups.append({"index": "I_MISSING", "stocks": [["MISSING_INDEX", "MISSING_INDEX"]]})
    stock_rows.extend((day, "MISSING_INDEX", price) for day, price in zip(days, alpha_stock_prices))
    index_logs["I_MISSING"] = index_logs["I_alpha_hit"][:-1]

    # α取绝对值，因此过去回归α为负但近15期个股反弹时也应通过α门槛。
    negative_alpha_logs = [
        0.10 * sector_return + (-0.01 if step < 65 else 0.008)
        for step, sector_return in enumerate(sector_logs_by_case["alpha_hit"], start=1)
    ]
    negative_alpha_prices = _price_path(100, negative_alpha_logs)
    groups.append({"index": "I_ALPHA_NEGATIVE", "stocks": [["ALPHA_NEGATIVE", "ALPHA_NEGATIVE"]]})
    stock_rows.extend((day, "ALPHA_NEGATIVE", price) for day, price in zip(days, negative_alpha_prices))
    index_logs["I_ALPHA_NEGATIVE"] = index_logs["I_alpha_hit"]

    for index_code, values in index_logs.items():
        index_rows.extend((day, index_code, price) for day, price in values)

    for folder, rows in [
        ("stock_basic_data_daily", stock_rows),
        ("index_data_daily", index_rows),
    ]:
        path = tmp_path / folder / "year=2026/month=01/merged.parquet"
        path.parent.mkdir(parents=True)
        pd.DataFrame(rows, columns=["time", "htsc_code", "close"]).to_parquet(path, index=False)

    path = tmp_path / "stock_adj_daily/adj_factor_segments.parquet"
    path.parent.mkdir()
    pd.DataFrame({"htsc_code": ["other"], "begin_date": [days[0]], "xdy": [1.0]}).to_parquet(
        path, index=False
    )

    with duckdb.connect() as db:
        calculate(db, tmp_path, {"industries": groups}, days[-1])
        actual = dict(
            db.execute("SELECT htsc_code,value FROM result WHERE time=?", [days[-1]]).fetchall()
        )
        for name, _, _, _, expected in cases:
            assert actual[name.upper()] == expected
        assert actual["ALPHA_NEGATIVE"] == 1
        assert actual["SPARSE_CONTEXT"] == 1
        expected_beta = db.execute(
            "SELECT beta FROM result WHERE time=? AND htsc_code='SPARSE_CONTEXT'",
            [days[-1]],
        ).fetchone()[0]
        assert actual["SUSPENDED"] is None
        assert actual["UNMAPPED"] is None
        assert actual["MISSING_INDEX"] is None
        assert db.execute(
            "SELECT count(*) FROM result WHERE time=? AND reason='个股15期前无收盘价'",
            [days[-1]],
        ).fetchone() == (1,)
        assert db.execute(
            "SELECT count(*) FROM result WHERE time=? AND reason='无最新行业归属'",
            [days[-1]],
        ).fetchone() == (1,)
        assert db.execute(
            "SELECT count(*) FROM result WHERE time=? AND reason='行业区间端点缺行情'",
            [days[-1]],
        ).fetchone() == (1,)
        assert db.execute("SELECT count(value) FROM result WHERE time<?", [days[40]]).fetchone() == (0,)

    with duckdb.connect() as db:
        calculate(db, tmp_path, {"industries": groups}, days[-1], start=days[-1])
        incremental = dict(
            db.execute("SELECT htsc_code,value FROM result WHERE time=?", [days[-1]]).fetchall()
        )
        assert incremental == actual
        actual_beta = db.execute(
            "SELECT beta FROM result WHERE time=? AND htsc_code='SPARSE_CONTEXT'",
            [days[-1]],
        ).fetchone()[0]
        assert math.isclose(actual_beta, expected_beta, rel_tol=1e-10)
        assert db.execute("SELECT count(DISTINCT time) FROM bars").fetchone() == (63,)

    with duckdb.connect() as db:
        calculate(db, tmp_path, {"industries": groups}, days[-1], start=days[-1],
                  target_codes=["SPARSE_CONTEXT", "UNMAPPED"])
        assert db.sql("SELECT DISTINCT htsc_code FROM bars ORDER BY 1").fetchall() == [
            ("SPARSE_CONTEXT",), ("UNMAPPED",)
        ]
        assert dict(db.execute("SELECT htsc_code,value FROM result WHERE time=?", [days[-1]]).fetchall()) == {
            "SPARSE_CONTEXT": actual["SPARSE_CONTEXT"], "UNMAPPED": None
        }
