from datetime import datetime

import duckdb
import polars as pl
import pytest

from 工具.证券增量索引 import latest_times, minute_state


def publish(root, month, data):
    path = root / "year=2026" / f"month={month:02}" / "merged.parquet"
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    pl.DataFrame(data).write_parquet(temporary)
    temporary.replace(path)
    return path


def test_refresh_replacement_removal_and_crash(tmp_path, capsys):
    nov, dec = datetime(2026, 11, 30), datetime(2026, 12, 1)
    old = publish(tmp_path, 11, {"htsc_code": ["A", " B "], "time": [nov, nov]})
    assert latest_times(tmp_path) == {"A": nov, "B": nov}
    new = publish(tmp_path, 12, {"htsc_code": ["a"], "time": [dec]})
    assert latest_times(tmp_path) == {"A": dec, "B": nov}
    assert "读取变化分区 1/2" in capsys.readouterr().out
    assert latest_times(tmp_path) == {"A": dec, "B": nov}
    assert "读取变化分区 0/2" in capsys.readouterr().out
    new.write_bytes(b"interrupted write")
    with pytest.raises(RuntimeError, match="水位读取失败"):
        latest_times(tmp_path)
    index, = (tmp_path / "_meta").glob("*.duckdb")
    with duckdb.connect(str(index), read_only=True) as con:
        assert dict(con.execute("SELECT code,ts FROM latest").fetchall()) == {"A": dec, "B": nov}
    publish(tmp_path, 12, {"htsc_code": ["C"], "time": [dec]})
    assert latest_times(tmp_path) == {"A": nov, "B": nov, "C": dec}
    old.unlink()
    assert latest_times(tmp_path) == {"C": dec}
    new.unlink()
    assert latest_times(tmp_path) == {}


def test_minute_last_valid_close_across_partitions(tmp_path):
    nov, dec = datetime(2026, 11, 30, 15), datetime(2026, 12, 1, 9, 31)
    publish(tmp_path, 11, {"htsc_code": ["A"], "time": [nov], "close": [7.]})
    assert minute_state(tmp_path) == ({"A": nov}, {"A": 7.})
    publish(tmp_path, 12, {"htsc_code": ["A", "B"], "time": [dec, dec], "close": [None, 4.]})
    assert minute_state(tmp_path) == ({"A": dec, "B": dec}, {"A": 7., "B": 4.})
