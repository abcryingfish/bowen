"""按已发布 merged 分区维护逐证券末次时间。索引可从源分区独立恢复。"""
from datetime import datetime
from pathlib import Path

import duckdb


_used = set()
_MONTH = "year=*/month=*/merged.parquet"


def _manifest(root, minute):
    files = root.rglob("merged.parquet") if minute else root.glob(_MONTH)
    result = {}
    for path in files:
        stat = path.stat()
        result[path.as_posix()] = (stat.st_size, stat.st_mtime_ns, str(stat.st_ino))
    return result


def _update(con, files, column, minute):
    old = {path: (size, mtime, identity) for path, size, mtime, identity
           in con.execute("SELECT * FROM files").fetchall()}
    changed = sorted(path for path in files if files[path] != old.get(path))
    removed = old.keys() - files.keys()
    if not changed and not removed:
        return 0

    obsolete = list(removed) + [path for path in changed if path in old]
    if obsolete:
        for table in ("files", "parts"):
            con.execute(f"DELETE FROM {table} WHERE path IN (SELECT unnest(?))", [obsolete])
    # 分别保存最后时刻和最后一个有效 close 的时刻；两者可能落在不同分区。
    close = "TRY_CAST(close AS DOUBLE)" if minute else "NULL::DOUBLE"
    for offset in range(0, len(changed), 32):
        batch = changed[offset:offset + 32]
        con.execute(f"""
            INSERT INTO parts
            WITH src AS (
                SELECT replace(filename, chr(92), '/') AS path,
                       upper(trim(CAST(htsc_code AS VARCHAR))) AS code,
                       CAST("{column}" AS TIMESTAMP) AS ts, {close} AS price
                FROM read_parquet(?, filename=true, hive_partitioning=false, union_by_name=true)
                WHERE htsc_code IS NOT NULL AND "{column}" IS NOT NULL
            )
            SELECT path, code, max(ts), max(ts) FILTER (WHERE price IS NOT NULL),
                   arg_max(price, ts)
            FROM src GROUP BY path, code ORDER BY path, code
        """, [batch])
        con.execute("INSERT INTO files SELECT unnest(?), unnest(?), unnest(?), unnest(?)",
                    [batch, *zip(*(files[path] for path in batch))])

    # 替换/删除分区时旧最大值可能回退，重新汇总索引内的分区摘要。
    # 仅新增分区时，和现有证券末值合并即可。
    if old and not obsolete:
        source = """(SELECT * FROM latest UNION ALL
                     SELECT code, ts, price_ts, price FROM parts WHERE path IN (SELECT unnest(?)))"""
        parameters = [changed]
    else:
        source = "parts"
        parameters = []
    con.execute(f"""CREATE OR REPLACE TABLE latest AS
        SELECT code, max(ts) AS ts, max(price_ts) AS price_ts, arg_max(price, price_ts) AS price
        FROM {source} GROUP BY code""", parameters)
    return len(changed)


def _read(root, column, minute):
    if column not in {"time", "event_date", "report_date"}:
        raise ValueError(column)
    index = root / "_meta" / f"security_watermark_v1_{column}{'_minute' if minute else ''}.duckdb"
    files = _manifest(root, minute)
    if not files and not index.exists():
        return []
    index.parent.mkdir(parents=True, exist_ok=True)
    with duckdb.connect(str(index)) as con:
        con.execute("BEGIN TRANSACTION")
        if not con.execute("SHOW TABLES").fetchall():
            con.execute("CREATE TABLE files(path VARCHAR, size BIGINT, mtime BIGINT, identity VARCHAR)")
            con.execute("CREATE TABLE parts(path VARCHAR, code VARCHAR, ts TIMESTAMP, price_ts TIMESTAMP, price DOUBLE)")
            con.execute("CREATE TABLE latest(code VARCHAR, ts TIMESTAMP, price_ts TIMESTAMP, price DOUBLE)")
        count = _update(con, files, column, minute)
        if files != _manifest(root, minute):
            raise RuntimeError(f"建索引期间源分区发生变化，请重试 {root}")
        rows = con.execute("SELECT code, ts, price FROM latest").fetchall()
        con.execute("COMMIT")
    print(f"[逐证券索引] {root.name}/{column} 读取变化分区 {count}/{len(files)}，证券 {len(rows)}")
    return rows


def _indexed_rows(root, column, minute=False):
    root = Path(root).resolve()
    try:
        rows = _read(root, column, minute)
    except Exception as exc:
        raise RuntimeError(f"水位读取失败，请检查索引及源分区 {root}: {exc}") from exc
    _used.add((root, column, minute))
    return rows


def latest_times(root, column="time", *, date_only=True) -> dict[str, datetime]:
    return {code: ts.replace(hour=0, minute=0, second=0, microsecond=0) if date_only else ts
            for code, ts, _ in _indexed_rows(root, column)}


def minute_state(root):
    rows = _indexed_rows(root, "time", minute=True)
    return ({code: ts.replace(second=0, microsecond=0) for code, ts, _ in rows},
            {code: price for code, _, price in rows if price is not None and price == price})


def refresh_used_indexes():
    """正常写入结束后同步本进程读过的索引。中断后下次查起点时也会校正。"""
    for root, column, minute in sorted(_used):
        _read(root, column, minute)
