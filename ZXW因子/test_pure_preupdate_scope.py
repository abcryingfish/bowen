"""纯技术预更新不得越过子集/修复范围，也不能重复执行修复任务。"""
from pathlib import Path
import ast
import pytest


@pytest.mark.parametrize("selected,scoped,requires,expected", [
    ({"pure_technical"}, True, True, 0),
    ({"pure_technical", "macd"}, True, True, 0),
    ({"macd"}, True, True, 0),
    ({"pure_technical"}, False, True, 1),
    ({"pure_technical"}, False, False, 0),
    ({"macd"}, False, True, 0),
])
def test_only_regular_full_run_uses_pure_preupdate(selected, scoped, requires, expected):
    path = Path(__file__).with_name("ZXW策略技术因子生成.py")
    tree = ast.parse(path.read_text(encoding="utf-8-sig"))
    matches = [node for node in tree.body if isinstance(node, ast.If) and any(
        isinstance(child, ast.Call) and isinstance(child.func, ast.Name)
        and child.func.id == "_update_pure_technical_factors" for child in ast.walk(node))]
    assert len(matches) == 1
    calls = []
    ns = dict(selected_bundle_set=selected, SCOPED_RUN=scoped, TARGET_FACTORS=[], END_DATE="2026-11-13",
              _target_factors_require_pure_technical=lambda: requires,
              _update_pure_technical_factors=lambda day: calls.append(day))
    exec(compile(ast.Module(body=matches, type_ignores=[]), str(path), "exec"), ns)
    assert calls == ["2026-11-13"] * expected
