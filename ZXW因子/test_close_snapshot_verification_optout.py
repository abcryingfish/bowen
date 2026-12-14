"""日常盘后生产不做盘中快照逐项对照。"""
import ast
from pathlib import Path
import sys
from types import SimpleNamespace

import pandas as pd


def test_after_close_loader_disables_saved_intraday_snapshot_comparison(monkeypatch):
    source = Path(__file__).with_name("ZXW策略技术因子生成.py").read_text(encoding="utf-8")
    node = next(
        item for item in ast.parse(source).body
        if isinstance(item, ast.FunctionDef) and item.name == "_load_aligned_close_bundle"
    )
    calls = []
    module_name = "_zxw_after_close_realtime_core"
    monkeypatch.setitem(sys.modules, module_name, SimpleNamespace(
        load_close_factor_bundle=lambda day, **kwargs: calls.append((day, kwargs)) or {"provenance": {}}
    ))
    namespace = {
        "pd": pd, "sys": sys, "importlib": __import__("importlib"),
        "Path": Path, "SCOPED_RUN": True, "END_DATE": pd.Timestamp("2026-11-26"),
    }
    exec(compile(ast.Module(body=[node], type_ignores=[]), "after_close_loader", "exec"), namespace)

    result = namespace["_load_aligned_close_bundle"]("2026-11-26")

    assert result == {"provenance": {}}
    assert calls == [("2026-11-26", {"verify_saved_snapshot": False})]
