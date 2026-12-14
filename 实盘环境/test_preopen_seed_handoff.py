"""交易日种子衔接：只操作pytest临时库，不调用生产下载或实时接口。"""
import copy
import json
import sqlite3
from contextlib import closing
from datetime import datetime

import numpy as np
import pytest

from test_factor_state_incremental import prepared_store


def core(prep):
    import sys
    return sys.modules[prep.preserve_close_preopen_seed.__module__]


def freeze(rt, db, day, codes):
    path = db.with_name(f"quote_adjustment_{day}.json")
    path.write_text(json.dumps(dict(trading_day=day, formula_version=rt.FACTOR_FORMULA_VERSION,
        evidence="live_qmt_query", records={code: {} for code in codes}, errors={})), encoding="utf-8")
    return path


def test_same_natural_day_advance_preserves_actual_later_seed(tmp_path):
    prep, db, states = prepared_store(tmp_path)
    rt = core(prep)
    # 上午由23日准备24日，晚上先准备25日。自然日备份只能留下23日版本。
    prep.persist_prepared_states(db, states, trading_day="2026-09-24", now=datetime(2026, 9, 24, 9, 18))
    states["301999.SZ"].close_history[-1] = 11.0
    prep.persist_prepared_states(db, states, trading_day="2026-09-24", now=datetime(2026, 9, 24, 9, 20))
    frozen = freeze(rt, db, "2026-09-24", states)
    expected = copy.deepcopy(states)
    states["301999.SZ"].close_history[-1] = 12.0
    prep.persist_prepared_states(db, states, trading_day="2026-09-25", now=datetime(2026, 9, 24, 18))
    chosen = rt.find_close_preopen_state("2026-09-24", db)
    loaded = rt.load_runtime_states(chosen)
    assert loaded["301999.SZ"].close_history[-1] == 11.0
    np.testing.assert_array_equal(loaded["301999.SZ"].chip, expected["301999.SZ"].chip)
    assert chosen.with_name(frozen.name).read_bytes() == frozen.read_bytes()
    backup = next(tmp_path.glob("state_before_*.sqlite"))
    with closing(sqlite3.connect(backup)) as conn:
        assert dict(conn.execute("SELECT key,value FROM state_meta"))["trading_day"] == "2026-09-23"
    assert rt.load_runtime_states(db)["301999.SZ"].close_history[-1] == 12.0


def test_idempotent_reuses_content_even_if_update_timestamp_changes(tmp_path):
    prep, db, states = prepared_store(tmp_path)
    rt = core(prep)
    freeze(rt, db, "2026-09-23", states)
    path = rt.preserve_close_preopen_seed(db)
    before = path.stat().st_mtime_ns
    with closing(sqlite3.connect(db)) as conn:
        conn.execute("UPDATE state_meta SET value='later' WHERE key='updated_at'")
        conn.execute("INSERT OR REPLACE INTO state_meta VALUES('input_sources', 'month-file-appended-future-date')")
        conn.commit()
    assert rt.preserve_close_preopen_seed(db) == path
    assert path.stat().st_mtime_ns == before
    assert len(list(rt._daily_seed_root(db).rglob("state.sqlite"))) == 1


def test_snapshot_includes_uncheckpointed_wal(tmp_path):
    prep, db, states = prepared_store(tmp_path)
    rt = core(prep)
    with closing(sqlite3.connect(db)) as writer:
        writer.execute("PRAGMA wal_autocheckpoint=0")
        writer.execute("UPDATE code_state SET float_shares=123456")
        writer.commit()
        assert db.with_name(db.name + "-wal").stat().st_size > 0
        path = rt.preserve_close_preopen_seed(db)
        assert rt.load_runtime_states(path)["301999.SZ"].float_shares == 123456


@pytest.mark.parametrize("fault", ["version", "day", "pool", "evidence"])
def test_invalid_frozen_input_blocks_overwrite(tmp_path, fault):
    prep, db, states = prepared_store(tmp_path)
    rt = core(prep)
    frozen = freeze(rt, db, "2026-09-23", states)
    payload = json.loads(frozen.read_text(encoding="utf-8"))
    payload[{"version": "formula_version", "day": "trading_day", "pool": "records", "evidence": "evidence"}[fault]] = {} if fault == "pool" else "invalid"
    frozen.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(ValueError, match="冻结输入"):
        prep.persist_prepared_states(db, states, trading_day="2026-09-24")
    with closing(sqlite3.connect(db)) as conn:
        assert dict(conn.execute("SELECT key,value FROM state_meta"))["trading_day"] == "2026-09-23"


def test_missing_frozen_input_preserves_state_without_fabricating_evidence(tmp_path):
    prep, db, states = prepared_store(tmp_path)
    rt = core(prep)
    prep.persist_prepared_states(db, states, trading_day="2026-09-24")
    path = rt.find_close_preopen_state("2026-09-23", db)
    assert path.is_file()
    assert not path.with_name("quote_adjustment_2026-09-23.json").exists()


def test_seed_failure_leaves_main_state_unchanged(tmp_path, monkeypatch):
    prep, db, states = prepared_store(tmp_path)
    before = db.read_bytes()
    def failed(*args, **kwargs):
        raise OSError("disk full")
    monkeypatch.setattr(prep, "preserve_close_preopen_seed", failed)
    with pytest.raises(OSError, match="disk full"):
        prep.persist_prepared_states(db, states, trading_day="2026-09-24")
    assert db.read_bytes() == before


@pytest.mark.parametrize("fault", ["state", "freeze", "formula", "day"])
def test_registered_damage_never_falls_back_to_primary(tmp_path, fault):
    prep, db, states = prepared_store(tmp_path)
    rt = core(prep)
    frozen = freeze(rt, db, "2026-09-23", states)
    path = rt.preserve_close_preopen_seed(db)
    if fault == "state":
        path.write_bytes(b"damaged")
    elif fault == "freeze":
        path.with_name(frozen.name).unlink()
    else:
        with closing(sqlite3.connect(rt._daily_seed_root(db) / "registry.sqlite")) as conn:
            payload = json.loads(conn.execute("SELECT payload FROM seeds").fetchone()[0])
            payload["formula_version" if fault == "formula" else "trading_day"] = "wrong"
            conn.execute("UPDATE seeds SET payload=?", (json.dumps(payload),))
            conn.commit()
    with pytest.raises(ValueError):
        rt.find_close_preopen_state("2026-09-23", db)


def test_changed_same_day_seed_cannot_replace_pinned_version(tmp_path):
    prep, db, states = prepared_store(tmp_path)
    rt = core(prep)
    path = rt.find_close_preopen_state("2026-09-23", db)
    before = path.read_bytes()
    states["301999.SZ"].float_shares += 1
    prep.save_runtime_states(db, states.values(), trading_day="2026-09-23")
    with pytest.raises(ValueError, match="不能静默替换"):
        rt.preserve_close_preopen_seed(db)
    assert path.read_bytes() == before


def test_pending_seed_survives_completed_five_day_retention(tmp_path):
    prep, db, states = prepared_store(tmp_path)
    rt = core(prep)
    pending = rt.preserve_close_preopen_seed(db)
    finished = []
    for day in range(24, 31):
        target = f"2026-09-{day}"
        prep.save_runtime_states(db, states.values(), trading_day=target)
        finished.append(rt.preserve_close_preopen_seed(db))
        rt.complete_close_preopen_seed(target, db)
    assert pending.exists()
    assert [p.exists() for p in finished] == [False, False, True, True, True, True, True]
    assert rt.find_close_preopen_state("2026-09-23", db) == pending


def test_partial_files_are_not_selected(tmp_path):
    prep, db, states = prepared_store(tmp_path)
    rt = core(prep)
    folder = rt._daily_seed_root(db) / "2026-09-24"
    folder.mkdir(parents=True)
    (folder / "state.sqlite.partial").write_bytes(db.read_bytes())
    with pytest.raises(RuntimeError, match="缺少对应盘前状态"):
        rt.find_close_preopen_state("2026-09-24", db)


def test_reopened_completed_seed_is_protected_until_recommit(tmp_path):
    prep, db, states = prepared_store(tmp_path)
    rt = core(prep)
    seed = rt.find_close_preopen_state("2026-09-23", db)
    rt.complete_close_preopen_seed("2026-09-23", db, keep=1)
    assert rt.find_close_preopen_state("2026-09-23", db) == seed
    prep.save_runtime_states(db, states.values(), trading_day="2026-09-24")
    rt.preserve_close_preopen_seed(db)
    rt.complete_close_preopen_seed("2026-09-24", db, keep=1)
    assert seed.exists()
    rt.complete_close_preopen_seed("2026-09-23", db, keep=1)
    assert not seed.exists()
    with pytest.raises(ValueError, match="已清理"):
        rt.find_close_preopen_state("2026-09-23", db)


def test_seed_and_natural_backup_share_only_immutable_old_content(tmp_path):
    prep, db, states = prepared_store(tmp_path)
    rt = core(prep)
    prep.persist_prepared_states(db, states, trading_day="2026-09-24", now=datetime(2026, 9, 24))
    seed = rt.find_close_preopen_state("2026-09-23", db)
    backup = next(tmp_path.glob("state_before_*.sqlite"))
    assert seed.samefile(backup)
    assert not db.samefile(seed)
    backup.unlink()
    assert rt.load_runtime_states(seed)["301999.SZ"].close_history[-1] == 10.0


def test_no_hardlink_support_falls_back_to_sqlite_backup(tmp_path, monkeypatch):
    prep, db, states = prepared_store(tmp_path)
    def unavailable(*args):
        raise OSError("no hardlink support")
    monkeypatch.setattr(prep.os, "link", unavailable)
    prep.persist_prepared_states(db, states, trading_day="2026-09-24")
    backup = next(tmp_path.glob("state_before_*.sqlite"))
    assert prep.load_runtime_states(backup)["301999.SZ"].close_history[-1] == 10.0


def test_registry_publish_failure_keeps_primary_and_retries_cleanly(tmp_path, monkeypatch):
    prep, db, states = prepared_store(tmp_path)
    rt = core(prep)
    real_registry = rt._seed_registry
    class Interrupted:
        def __init__(self, conn): self.conn = conn
        def execute(self, *args): return self.conn.execute(*args)
        def commit(self): raise OSError("simulated publish interruption")
        def close(self): self.conn.close()
    monkeypatch.setattr(rt, "_seed_registry", lambda root: Interrupted(real_registry(root)))
    with pytest.raises(OSError, match="publish interruption"):
        prep.persist_prepared_states(db, states, trading_day="2026-09-24")
    with closing(sqlite3.connect(db)) as conn:
        assert dict(conn.execute("SELECT key,value FROM state_meta"))["trading_day"] == "2026-09-23"
    with closing(sqlite3.connect(rt._daily_seed_root(db) / "registry.sqlite")) as conn:
        assert conn.execute("SELECT COUNT(*) FROM seeds").fetchone()[0] == 0
    monkeypatch.setattr(rt, "_seed_registry", real_registry)
    prep.persist_prepared_states(db, states, trading_day="2026-09-24")
    assert rt.find_close_preopen_state("2026-09-23", db).is_file()
    assert len(list(rt._daily_seed_root(db).rglob("state.sqlite"))) == 1


def test_completion_hook_occurs_only_after_full_batch_commit():
    import ast
    from pathlib import Path
    path = Path(__file__).resolve().parents[1] / "ZXW因子/ZXW策略技术因子生成.py"
    tree = ast.parse(path.read_text(encoding="utf-8"))
    branch = next(n for n in ast.walk(tree) if isinstance(n, ast.If)
        and "_factor_cache_manifest_payload.get" in ast.unparse(n.test)
        and "complete" in ast.unparse(n.test))
    calls = [n for n in ast.walk(ast.Module(body=branch.body,type_ignores=[])) if isinstance(n,ast.Call)]
    watermark = next(n for n in calls if ast.unparse(n.func) == "_commit_staged_batch_watermark")
    seed = next(n for n in calls if ast.unparse(n.func).endswith(".complete_close_preopen_seed"))
    assert seed.lineno > watermark.lineno
