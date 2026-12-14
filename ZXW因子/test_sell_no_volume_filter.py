import ast
from pathlib import Path

import pandas as pd
import polars as pl
import pytest

import 卖出因子_无量能过滤 as factor


def test_three_valued_signal():
    import itertools
    rows = list(itertools.product((None, -1., 0., 1., 3., float("nan")), repeat=3))
    frame = pl.DataFrame(rows, schema=factor.COMPONENTS, orient="row").with_row_index("time").with_columns(
        pl.lit("000001.SZ").alias("htsc_code"))
    def expected(row):
        if any(pd.notna(v) and v <= 0 for v in row):
            return 0
        return 1 if all(pd.notna(v) and v > 0 for v in row) else None
    assert factor.compute_signal(frame)["value"].to_list() == [expected(row) for row in rows]


def test_planned_close_appends_after_components_and_retries(tmp_path):
    code = "000001.SZ"
    other = "000002.SZ"
    stock = tmp_path / "stocks"
    suffix = Path("year=2026/month=12/merged.parquet")
    dates = pd.to_datetime(["2026-12-03", "2026-12-03", "2026-12-04"])
    axis = pl.DataFrame({"time": dates, "htsc_code": [code, other, code]})
    def save(path, data):
        path.parent.mkdir(parents=True, exist_ok=True)
        data.write_parquet(path)
    save(stock / suffix, axis)
    entry = Path(__file__).with_name("ZXW策略技术因子生成.py")
    tree = ast.parse(entry.read_text(encoding="utf-8-sig"))
    hook = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "_publish_planned_sell_no_volume")
    ns = dict(PLANNED_FACTOR_TIME_RANGES={}, sell_no_volume=factor, OUTPUT_BASE_DIR=tmp_path,
              BASE_PATH=stock, ADJ_SEGMENTS_PATH="", PRODUCTION_SCOPE={"stock_codes":[code,other]},
              TARGET_CODES=None, _updated_factor_ids=set())
    exec(compile(ast.Module(body=[hook], type_ignores=[]), str(entry), "exec"), ns)
    publish = ns[hook.name]
    publish()
    for name in factor.COMPONENTS:
        save(tmp_path / f"factor={name}" / suffix, axis.with_columns(pl.lit(1.).alias("value")))
    for d in dates.unique():
        ns["PLANNED_FACTOR_TIME_RANGES"][factor.FACTOR_ID] = (d, d)
        publish()
    path = tmp_path / f"factor={factor.FACTOR_ID}" / suffix
    assert pl.read_parquet(path)["value"].to_list() == [1., 1., 1.]
    before = path.read_bytes()
    publish()
    assert path.read_bytes() == before
    assert ns["_updated_factor_ids"] == {factor.FACTOR_ID}
    save(tmp_path / f"factor={factor.COMPONENTS[0]}" / suffix,
         axis.head(2).with_columns(pl.lit(0.).alias("value")))
    with pytest.raises(ValueError, match="缺少正式组件主键"):
        publish()
    assert path.read_bytes() == before
