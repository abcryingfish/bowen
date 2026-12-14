"""ZXW 因子热缓存快照与全因子水位清单管理。"""
from __future__ import annotations

import json
import math
import os
import re
import shutil
import tempfile
import hashlib
import uuid
import ast
import weakref
import base64
import sqlite3
import zlib
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Iterable, Mapping

import pandas as pd
import numpy as np
from numba import njit
import duckdb


CACHE_SCHEMA_VERSION = 2
MAX_SNAPSHOTS = 5
RECENT_COVERAGE_DAYS = 45
MIN_PREVIOUS_DAY_COVERAGE_RATIO = 0.80


def load_factor_production_scope(base_dir):
    """读取用户明确确认的长期生产范围；缺配置保持原契约，坏配置拒绝扩大。"""
    path = Path(base_dir) / "_state" / "factor_production_scope.json"
    if not path.is_file():
        return None
    payload = json.loads(path.read_text(encoding="utf-8"))
    if payload.get("schema_version") != 1 or payload.get("mode") != "existing_stocks":
        raise ValueError(f"因子生产范围配置无效: {path}")
    codes = payload.get("stock_codes")
    factors = payload.get("factor_ids")
    if (not isinstance(codes, list) or not codes or len(codes) != len(set(codes))
            or any(not isinstance(c, str) or not re.fullmatch(r"\d{6}\.(SH|SZ|BJ)", c) for c in codes)
            or not isinstance(factors, list) or not factors or len(factors) != len(set(factors))
            or any(not isinstance(f, str) or not f.strip() for f in factors)
            or not payload.get("history_before") or not payload.get("authorization")):
        raise ValueError(f"因子生产范围必须有既有股票/字段清单及授权: {path}")
    return payload


def factor_production_scope_summary(scope):
    if scope is None:
        return None
    return {"mode": scope["mode"], "history_before": scope["history_before"],
            "stock_count": len(scope["stock_codes"]), "factor_count": len(scope["factor_ids"]),
            "scope_sha256": hashlib.sha256(json.dumps(scope, sort_keys=True,
                ensure_ascii=False).encode("utf-8")).hexdigest(),
            "excluded_assets": ["ETF", "index", "sector"],
            "new_security_policy": "skip_unless_explicitly_requested",
            **({"factor_scope_overrides": scope["factor_scope_overrides"]}
               if scope.get("factor_scope_overrides") else {})}


class _ReadOnlyStateDict(dict):
    """进程内只读对象，不让相同字节的解码复用变成跨因子状态写入。"""
    __slots__ = ("__weakref__", "_encoded_payload")

    def _immutable(self, *args, **kwargs):
        raise TypeError("已加载因子状态只读；请生成新状态后独立 stage")

    __setitem__ = __delitem__ = clear = pop = popitem = setdefault = update = __ior__ = _immutable

    def __deepcopy__(self,memo):
        import copy
        result={};memo[id(self)]=result
        result.update((copy.deepcopy(key,memo),copy.deepcopy(value,memo)) for key,value in self.items())
        return result


class _ReadOnlyStateList(list):
    def _immutable(self, *args, **kwargs):
        raise TypeError("已加载因子状态只读；请生成新状态后独立 stage")

    __setitem__ = __delitem__ = append = extend = insert = pop = remove = clear = reverse = sort = __iadd__ = __imul__ = _immutable

    def __deepcopy__(self,memo):
        import copy
        result=[];memo[id(self)]=result
        result.extend(copy.deepcopy(value,memo) for value in self)
        return result


_decoded_state_payloads = weakref.WeakValueDictionary()


def _decode_state_payload(text):
    # 每个文件仍独立检查因子归属、版本和签名。仅完全相同的JSON字节在
    # 本进程中复用不可变解码对象；不同版本/内容互不依赖，磁盘不设共享状态。
    digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    cached = _decoded_state_payloads.get(digest)
    if cached is not None:
        return cached
    def freeze(value):
        if isinstance(value, dict):
            return _ReadOnlyStateDict((key, freeze(item)) for key, item in value.items())
        if isinstance(value, list):
            return _ReadOnlyStateList(freeze(item) for item in value)
        return value
    def reject_constant(value):
        raise ValueError(f"独立缓存包含非法数值: {value}")
    decoded=json.loads(text,parse_constant=reject_constant)
    result = freeze(decoded)
    if not isinstance(result, _ReadOnlyStateDict):
        raise ValueError("独立缓存payload必须为对象")
    result._encoded_payload=text
    _decoded_state_payloads[digest] = result
    return result


def freeze_factor_payload(payload):
    """在一个生产组内只验证/编码一次，提供不可变的逐因子持久化输入。"""
    if isinstance(payload,_ReadOnlyStateDict):return payload
    return _decode_state_payload(json.dumps(payload,ensure_ascii=False,allow_nan=False,sort_keys=True))


def _encode_state_payload(payload):
    return freeze_factor_payload(payload)._encoded_payload


def resume_input_digest(value):
    """只摘要本次实际传入的内容；不使用不断追加的月文件整体指纹。"""
    digest = hashlib.sha256()
    def visit(item):
        if isinstance(item, pd.DataFrame):
            visit((list(item.columns), [str(v) for v in item.dtypes],
                   list(item.index.names), list(item.columns.names)))
            array = item.to_numpy()
            if array.dtype.kind in 'biufM':
                visit(item.index.to_numpy())
                visit(array)
            else:
                digest.update(pd.util.hash_pandas_object(item, index=True).to_numpy().tobytes())
        elif isinstance(item, np.ndarray):
            visit((str(item.dtype), item.shape))
            if item.dtype.hasobject: visit(item.tolist())
            else: digest.update(np.ascontiguousarray(item).tobytes())
        elif isinstance(item, Mapping):
            digest.update(b'{')
            for key in sorted(item, key=str):
                visit(str(key)); visit(item[key])
            digest.update(b'}')
        elif isinstance(item, (list, tuple)):
            digest.update(b'[')
            for part in item: visit(part)
            digest.update(b']')
        else:
            if isinstance(item, (pd.Timestamp, datetime)): item = item.isoformat()
            if isinstance(item, np.generic): item = item.item()
            if isinstance(item, float) and not math.isfinite(item): item = {'nonfinite_float': repr(item)}
            digest.update(json.dumps(item, ensure_ascii=False, sort_keys=True,
                                     allow_nan=False).encode('utf-8') + b'\0')
    visit(value)
    return digest.hexdigest()


def _resume_pack(value):
    # 不使用pickle，恢复记录损坏不能触发任意代码执行。
    if isinstance(value, pd.DataFrame):
        # 因子宽表同dtype时按连续数值块保存，避免每字段重复构造数百列Arrow schema。
        # 混合财务事件表仍由Arrow保存各列精确类型。
        dtypes = list(value.dtypes)
        array = value.to_numpy()
        if (dtypes and all(isinstance(dtype, np.dtype) and dtype == dtypes[0] for dtype in dtypes)
                and array.dtype.kind in 'biuf'
                and not isinstance(value.index, pd.MultiIndex)
                and not isinstance(value.columns, pd.MultiIndex)
                and all(isinstance(col, str) for col in value.columns)
                and not getattr(value.index, 'tz', None)):
            array = np.ascontiguousarray(array)
            if isinstance(value.index, pd.DatetimeIndex):
                axis = value.index.to_numpy()
                index = {'type': 'datetime', 'dtype': axis.dtype.str,
                         'value': base64.b64encode(axis.tobytes()).decode('ascii'),
                         'freq': value.index.freqstr}
            elif isinstance(value.index, pd.RangeIndex):
                index = {'type': 'range', 'value': [value.index.start, value.index.stop, value.index.step]}
            else:
                index = {'type': 'index', 'dtype': str(value.index.dtype), 'value': value.index.tolist()}
            index['name'] = value.index.name
            return {'kind': 'numeric_frame', 'value': {'dtype': array.dtype.str, 'shape': array.shape,
                'data': base64.b64encode(array.tobytes()).decode('ascii'), 'index': index,
                'columns': list(value.columns), 'columns_name': value.columns.name}}
        import pyarrow as pa
        sink = pa.BufferOutputStream()
        table = pa.Table.from_pandas(value, preserve_index=True)
        with pa.ipc.new_stream(sink, table.schema) as writer: writer.write_table(table)
        return {'kind': 'frame', 'value': base64.b64encode(sink.getvalue()).decode('ascii'),
                'index_freq': value.index.freqstr if isinstance(value.index, pd.DatetimeIndex) else None}
    if isinstance(value, Mapping):
        return {'kind': 'dict', 'value': [[str(k), _resume_pack(v)] for k, v in value.items()]}
    if isinstance(value, (list, tuple)):
        return {'kind': 'tuple' if isinstance(value, tuple) else 'list',
                'value': [_resume_pack(v) for v in value]}
    if isinstance(value, np.generic): value = value.item()
    return {'kind': 'scalar', 'value': value}


def _resume_unpack(value):
    kind, item = value['kind'], value['value']
    if kind == 'numeric_frame':
        axis = item['index']
        if axis['type'] == 'datetime':
            index = pd.DatetimeIndex(np.frombuffer(base64.b64decode(axis['value'], validate=True),
                                                   dtype=axis['dtype']), name=axis['name'], freq=axis['freq'])
        elif axis['type'] == 'range': index = pd.RangeIndex(*axis['value'], name=axis['name'])
        else: index = pd.Index(axis['value'], dtype=axis['dtype'], name=axis['name'])
        array = np.frombuffer(base64.b64decode(item['data'], validate=True), dtype=item['dtype']).reshape(item['shape']).copy()
        return pd.DataFrame(array, index=index, columns=pd.Index(item['columns'], name=item['columns_name']))
    if kind == 'frame':
        import pyarrow as pa
        frame = pa.ipc.open_stream(base64.b64decode(item, validate=True)).read_all().to_pandas()
        if isinstance(frame.index, pd.DatetimeIndex): frame.index.freq = value.get('index_freq')
        return frame
    if kind == 'dict': return {k: _resume_unpack(v) for k, v in item}
    if kind == 'list': return [_resume_unpack(v) for v in item]
    if kind == 'tuple': return tuple(_resume_unpack(v) for v in item)
    if kind == 'scalar': return item
    raise ValueError('未知恢复记录编码')


_active_resume_journals = {}


def clear_completed_factor_resume_journals():
    """只由完整日更成功提交后调用，不删除其他日期/入口的进行中任务。"""
    for journal in list(_active_resume_journals.values()):
        try:
            journal.clear()
        except (OSError, sqlite3.Error) as exc:
            print(f'[断点恢复] 正式提交已完成，暂存清理待重试: {journal.path}: {exc}', flush=True)
    _active_resume_journals.clear()


class FactorResumeJournal:
    """一个模块一份本轮暂存；结果、候选状态和完成标记同一事务落盘。

    只用于计算重启，不是正式缓存或发布凭据。不同输入重新算该批次，
    正式种子仅接受原种子或本批次已提交的新种子，不按日期猜测兼容性。
    """
    def __init__(self, state_dir, owner, *, context):
        if not re.fullmatch(r'[A-Za-z0-9_]+', str(owner)):
            raise ValueError('非法恢复模块ID')
        self.path = Path(state_dir) / '_resume' / owner / 'current.sqlite'
        self.context = resume_input_digest({'schema': 2, 'context': context})
        self.owner = owner
        self.hits = 0
        _active_resume_journals[str(self.path.resolve())] = self

    @contextmanager
    def _connect(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.path, timeout=30)
        conn.execute('PRAGMA journal_mode=DELETE')
        conn.execute('PRAGMA synchronous=FULL')
        conn.execute('CREATE TABLE IF NOT EXISTS meta (id INTEGER PRIMARY KEY, context TEXT NOT NULL)')
        conn.execute('CREATE TABLE IF NOT EXISTS batches '
                     '(slot TEXT PRIMARY KEY, inputs TEXT NOT NULL, digest TEXT NOT NULL, payload BLOB NOT NULL)')
        conn.commit()
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def load(self, slot, inputs, *, stores=None):
        if not self.path.is_file(): return None
        with self._connect() as conn:
            context = conn.execute('SELECT context FROM meta WHERE id=1').fetchone()
            if context != (self.context,): return None
            row = conn.execute('SELECT inputs,digest,payload FROM batches WHERE slot=?', (slot,)).fetchone()
        if row is None or row[0] != inputs: return None
        if hashlib.sha256(row[2]).hexdigest() != row[1]:
            raise ValueError(f'恢复暂存内容损坏: {self.path}/{slot}')
        record = _resume_unpack(json.loads(zlib.decompress(row[2]).decode('utf-8')))
        stores = stores or {}
        if set(record['states']) != set(stores): return None
        row_pool = {key: {'last_dt': row['last_dt'], 'payload': _decode_state_payload(row['payload_text'])}
                    for key, row in record['row_pool'].items()}
        def decode_rows(rows): return {code: row_pool[key] if key is not None else None for code, key in rows.items()}
        restore = []
        for key, state in record['states'].items():
            store = stores[key]
            if state['identity'] != self._identity(store): return None
            before_rows, pending_rows = decode_rows(state['before']), decode_rows(state['pending'])
            for code, before in before_rows.items():
                current = store.rows.get(code)
                after = pending_rows.get(code)
                if current != before and (after is None or current != after): return None
            for code, after in pending_rows.items():
                current_pending = store.pending.get(code)
                if current_pending and current_pending != after: return None
                if store.rows.get(code) != after: restore.append((store, code, after))
        # 全部检查通过才更改内存，不能只恢复前几个因子。
        for store, code, after in restore:
            store.stage(code, after['last_dt'], after['payload'])
        self.hits += 1
        print(f'[断点恢复] {self.owner} 复用批次 {slot[:12]}', flush=True)
        return record['result']

    @staticmethod
    def _identity(store):
        return [str(store.path.resolve()), store.factor_id, store.version, store.implementation_signature]

    def save(self, slot, inputs, result, *, stores=None, codes=()):
        stores = stores or {}
        if isinstance(result, Mapping) and 'factor_dfs' in result:
            frames = result['factor_dfs']
            if set(stores) - set(frames):
                raise ValueError('恢复结果缺少对应独立状态的因子字段')
            for key, frame in frames.items():
                if (not isinstance(frame, pd.DataFrame) or not frame.index.is_unique
                        or not frame.columns.is_unique or frame.index.hasnans or frame.columns.hasnans
                        or np.isinf(frame.to_numpy(dtype=float, na_value=np.nan)).any()):
                    raise ValueError(f'恢复结果主键或数值不完整: {key}')
        row_pool, payload_ids = {}, {}
        def encode_row(row):
            if row is None: return None
            payload = row['payload']
            identity = id(payload)
            if identity not in payload_ids:
                encoded = _encode_state_payload(payload)
                payload_ids[identity] = (hashlib.sha256(encoded.encode('utf-8')).hexdigest(), encoded)
            digest, encoded = payload_ids[identity]
            key = row['last_dt'] + ':' + digest
            if key not in row_pool: row_pool[key] = {'last_dt': row['last_dt'], 'payload_text': encoded}
            return key
        states = {key: {'identity': self._identity(store),
                       'before': {str(code): encode_row(store.rows.get(str(code))) for code in codes},
                       'pending': {str(code): encode_row(store.pending[str(code)]) for code in codes if str(code) in store.pending}}
                  for key, store in stores.items()}
        encoded = zlib.compress(json.dumps(_resume_pack({'result': result, 'states': states, 'row_pool': row_pool}),
            ensure_ascii=False, allow_nan=False, separators=(',', ':')).encode('utf-8'), level=1)
        digest = hashlib.sha256(encoded).hexdigest()
        # context切换与批次替换原子提交；失败保留前一份完整记录。
        with self._connect() as conn:
            conn.execute('BEGIN IMMEDIATE')
            old = conn.execute('SELECT context FROM meta WHERE id=1').fetchone()
            if old != (self.context,):
                conn.execute('DELETE FROM batches')
                conn.execute('INSERT OR REPLACE INTO meta VALUES (1,?)', (self.context,))
            conn.execute('INSERT OR REPLACE INTO batches VALUES (?,?,?,?)', (slot, inputs, digest, encoded))
        with self._connect() as conn:
            saved = conn.execute('SELECT digest,payload FROM batches WHERE slot=?', (slot,)).fetchone()
            if saved is None or saved[0] != digest or hashlib.sha256(saved[1]).hexdigest() != digest:
                raise ValueError('恢复暂存写后验证失败')

    def clear(self):
        # 仅在所属正式缓存/整批成功提交后调用；失败和子集不删除。
        if not self.path.is_file(): return
        with self._connect() as conn:
            conn.execute('BEGIN IMMEDIATE')
            if conn.execute('SELECT context FROM meta WHERE id=1').fetchone() == (self.context,):
                conn.execute('DELETE FROM batches')
        # 释放大blob占用，不逐次备份、不按重试累积文件。
        with self._connect() as conn: conn.execute('VACUUM')


class IndependentFactorState:
    """单因子独立递推状态；公式由所属因子维护，此处只管理持久化。

    计算只暂存在内存，整批验收后才原子提交。payload 不允许 NaN：未知值
    使用 JSON null，避免日期/浮点编码的隐式转换。子集和失败运行不提交。
    """

    def __init__(self, state_dir, factor_id, version, *, implementation_signature=None, namespace=None):
        if not re.fullmatch(r"[A-Za-z0-9_]+", str(factor_id)):
            raise ValueError("非法独立缓存因子 ID")
        self.factor_id = str(factor_id)
        self.version = str(version)
        self.implementation_signature = implementation_signature
        self.resume_context = None
        self.directory = Path(state_dir) / "independent" / self.factor_id
        if namespace is not None:
            if not re.fullmatch(r"[A-Za-z0-9_]+",str(namespace)):
                raise ValueError("非法因子生产分支 ID")
            self.directory = self.directory / ("producer="+str(namespace))
        self.path = self.directory / "latest.parquet"
        self.rows = {}
        self.pending = {}
        self.provenance = {}
        self.status = "missing"
        self.previous_asof = None
        self.loaded_fingerprint = None
        if self.path.is_file():
            stat = self.path.stat()
            self.loaded_fingerprint = (stat.st_size, stat.st_mtime_ns)
            import pyarrow.parquet as pq
            # producer=... 是状态隔离目录，不属于 Parquet 数据列。
            table = pq.ParquetFile(self.path).read()
            meta = json.loads((table.schema.metadata or {}).get(b"zxw_state", b"{}"))
            if meta.get("factor_id") != self.factor_id:
                raise ValueError(f"独立缓存归属不匹配: {self.path}")
            self.previous_asof = meta.get("asof_date")
            if (meta.get("version") != self.version
                    or (implementation_signature is not None
                        and meta.get("implementation_signature") != implementation_signature)):
                self.status = "version_mismatch"
                return
            frame = table.to_pandas()
            if (not {"htsc_code", "last_dt", "payload"} <= set(frame)
                    or frame.htsc_code.isna().any() or frame.htsc_code.duplicated().any()
                    or pd.to_datetime(frame.last_dt, errors="coerce").isna().any()):
                raise ValueError(f"独立缓存主键或日期损坏: {self.path}")
            self.rows = {row.htsc_code: {"last_dt": pd.Timestamp(row.last_dt).strftime("%Y-%m-%d"),
                         "payload": _decode_state_payload(row.payload)} for row in frame.itertuples()}
            self.provenance = meta.get("provenance", {})
            self.status = "ready"

    def before(self, code, write_start):
        row = self.rows.get(str(code))
        if row and pd.Timestamp(row["last_dt"]) < pd.Timestamp(write_start):
            return row
        return None

    def stage(self, code, last_dt, payload):
        # 提前验证序列化；持久化时不能把 NaN/无穷悄悄改为 0。
        payload=freeze_factor_payload(payload)
        date = pd.Timestamp(last_dt).strftime("%Y-%m-%d")
        old = self.pending.get(str(code), self.rows.get(str(code)))
        if old and date < old["last_dt"]:
            raise ValueError(f"拒绝独立缓存日期倒退: {self.factor_id}/{code}")
        self.pending[str(code)] = {"last_dt": date, "payload": payload}

    def commit(self, target_date, *, batch_complete, scoped_run=False, expected_codes=None, provenance=None):
        if scoped_run or not batch_complete:
            self.pending.clear()
            return False
        if not self.pending:
            return False
        target = pd.Timestamp(target_date).strftime("%Y-%m-%d")
        if self.previous_asof and target < self.previous_asof:
            raise ValueError(f"拒绝独立缓存版本切换时日期倒退: {self.factor_id}")
        current_fingerprint = None
        if self.path.exists():
            stat = self.path.stat()
            current_fingerprint = (stat.st_size, stat.st_mtime_ns)
        if current_fingerprint != self.loaded_fingerprint:
            raise RuntimeError(f"独立缓存被其他运行修改，拒绝覆盖: {self.factor_id}")
        combined = {**self.rows, **self.pending}
        if expected_codes is not None and set(expected_codes) - set(combined):
            raise ValueError(f"独立缓存缺少应有证券: {self.factor_id}")
        if any(row["last_dt"] > target for row in combined.values()):
            raise ValueError(f"独立缓存含未来状态: {self.factor_id}")
        if max(row["last_dt"] for row in combined.values()) != target:
            raise ValueError(f"独立缓存实际水位未到目标日: {self.factor_id}")
        next_provenance = self.provenance if provenance is None else provenance
        if combined == self.rows and next_provenance == self.provenance and self.path.is_file():
            self.pending.clear()
            return False
        import pyarrow as pa
        import pyarrow.parquet as pq
        rows = [dict(htsc_code=code, last_dt=pd.Timestamp(item["last_dt"]),
                     payload=_encode_state_payload(item["payload"]))
                for code, item in sorted(combined.items())]
        table = pa.Table.from_pandas(pd.DataFrame(rows), preserve_index=False)
        metadata = dict(table.schema.metadata or {})
        metadata[b"zxw_state"] = json.dumps(dict(schema_version=1, factor_id=self.factor_id,
            version=self.version, implementation_signature=self.implementation_signature,
            asof_date=target, provenance=next_provenance),
            ensure_ascii=False, allow_nan=False, sort_keys=True).encode("utf-8")
        table = table.replace_schema_metadata(metadata)
        self.directory.mkdir(parents=True, exist_ok=True)
        temporary = self.directory / f".{uuid.uuid4().hex}.parquet"
        snapshot = self.directory / f"state_{target.replace('-', '')}.parquet"
        snapshot_tmp = self.directory / f".{uuid.uuid4().hex}.snapshot"
        try:
            pq.write_table(table, temporary, compression="zstd")
            if not pq.ParquetFile(temporary).read().equals(table, check_metadata=True):
                raise ValueError(f"独立缓存写后校验失败: {self.factor_id}")
            # 同一因子的latest和当日不可变快照可共用磁盘块；提交永远替换路径，
            # 不原地改文件。不同因子绝不建立链接，下一日不会改变旧快照。
            try:
                os.link(temporary,snapshot_tmp)
            except OSError:
                shutil.copy2(temporary,snapshot_tmp)
            os.replace(snapshot_tmp, snapshot)
            os.replace(temporary, self.path)
        finally:
            temporary.unlink(missing_ok=True)
            snapshot_tmp.unlink(missing_ok=True)
        self.rows, self.provenance = combined, next_provenance
        self.pending.clear()
        self.status = "ready"
        self.previous_asof = target
        stat = self.path.stat()
        self.loaded_fingerprint = (stat.st_size, stat.st_mtime_ns)
        for old in sorted(self.directory.glob("state_????????.parquet"), reverse=True)[MAX_SNAPSHOTS:]:
            old.unlink()
        return True


def run_resumable_factor_batch(stores, owner, codes, inputs, calculate, *, slot_parts=None):
    """生产入口显式启用后，保留一个模块本轮各证券批次的结果及独立状态。"""
    configured = [getattr(store, 'resume_context', None) for store in stores.values()]
    if not configured or any(value is None for value in configured): return calculate()
    context = configured[0]
    if any(value != context for value in configured[1:]):
        raise ValueError('同批次独立因子恢复范围不一致')
    journal = FactorResumeJournal(context['state_dir'], owner, context=context)
    slot = resume_input_digest({'codes': sorted(map(str, codes)), 'fields': sorted(stores), 'slot': slot_parts})
    fingerprint = resume_input_digest({'inputs': inputs,
        'versions': {key: [store.version, store.implementation_signature] for key, store in stores.items()}})
    result = journal.load(slot, fingerprint, stores=stores)
    if result is not None: return result
    result = calculate()
    journal.save(slot, fingerprint, result, stores=stores, codes=codes)
    return result


def compute_financial_event_checkpoint(builder, tables, factor_keys, stores, *, target_date):
    selected = {key: stores[key] for key in sorted(factor_keys)}
    if not selected:
        return _compute_financial_event_checkpoint_uncached(builder, tables, factor_keys, stores, target_date=target_date)
    codes = sorted(set().union(*(set(frame.htsc_code.astype(str)) for frame in tables if len(frame))))
    owner = 'financial_' + next(iter(selected.values())).directory.name.replace('producer=', '')
    return run_resumable_factor_batch(selected, owner, codes,
        {'tables': tables, 'target_date': str(pd.Timestamp(target_date).date())},
        lambda: _compute_financial_event_checkpoint_uncached(builder, tables, factor_keys, stores,
                                                            target_date=target_date))


def _compute_financial_event_checkpoint_uncached(builder, tables, factor_keys, stores, *, target_date):
    """按证券核对真实财报输入，只重算披露/修订或种子缺失的证券。

    每个因子保存自己的事件序列和输入摘要。估值分母、每日横截面仍由原
    builder按目标日计算。历史查询不使用未来缓存，NULL事件原样保留。
    """
    keys = sorted(factor_keys)
    target = pd.Timestamp(target_date).strftime("%Y-%m-%d")
    grouped = [{str(code): group for code, group in frame.groupby("htsc_code", sort=False)}
               if len(frame) else {} for frame in tables]
    codes = sorted(set().union(*(set(group) for group in grouped)))
    signatures = {}
    for code in codes:
        digest = hashlib.sha256()
        for position, by_code in enumerate(grouped):
            part = by_code.get(code)
            digest.update(str(position).encode())
            if part is not None:
                part = part.sort_values([name for name in ["report_date", "announce_date"] if name in part])
                digest.update("|".join(part.columns).encode("utf-8"))
                digest.update(pd.util.hash_pandas_object(part, index=False).to_numpy().tobytes())
        signatures[code] = digest.hexdigest()
    result = {key: [] for key in keys}
    dirty = []
    for code in codes:
        rows = {key: stores[key].pending.get(code, stores[key].rows.get(code)) for key in keys}
        if all(row and row["last_dt"] <= target and row["payload"].get("financial_source_digest") == signatures[code]
               for row in rows.values()):
            for key, row in rows.items():
                events = row["payload"]["quarter_events"]
                result[key].extend(dict(htsc_code=code, effective_date=pd.Timestamp(day),
                    value=np.nan if value is None else value) for day, value in events)
                stores[key].stage(code, target, dict(row["payload"]))
        else:
            dirty.append(code)
    if dirty:
        selected = set(dirty)
        fresh = builder(*[frame[frame.htsc_code.isin(selected)].copy() for frame in tables], factor_keys=set(keys))
        for key in keys:
            events_by_code = {str(code): part for code, part in fresh[key].groupby("htsc_code", sort=False)}
            for code in dirty:
                part = events_by_code.get(code)
                events = []
                if part is not None:
                    result[key].extend(part.to_dict("records"))
                    events = [[str(pd.Timestamp(row.effective_date).date()),
                               float(row.value) if pd.notna(row.value) else None] for row in part.itertuples()]
                prior = stores[key].rows.get(code)
                if not prior or prior["last_dt"] <= target:
                    stores[key].stage(code, target, {"financial_source_digest": signatures[code],
                        "quarter_events": events})
    return {key: pd.DataFrame(rows, columns=["htsc_code", "effective_date", "value"])
            for key, rows in result.items()}


def factor_implementation_signature(source, function_names):
    """只登记该因子真正使用的函数实现；注释和其他函数不使种子失效。"""
    tree = ast.parse(Path(source).read_text(encoding="utf-8-sig"))
    nodes = [node for node in tree.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
             and node.name in set(function_names)]
    if {node.name for node in nodes} != set(function_names):
        raise ValueError("独立缓存实现签名缺少指定函数")
    referenced = {node.id for function in nodes for node in ast.walk(function) if isinstance(node, ast.Name)}
    nodes.extend(node for node in tree.body if isinstance(node, ast.Assign)
                 and any(isinstance(target, ast.Name) and target.id in referenced for target in node.targets))
    return hashlib.sha256(ast.dump(ast.Module(body=nodes, type_ignores=[]), include_attributes=False).encode("utf-8")).hexdigest()


def factor_prefix_provenance(base_dir, factor_ids, through_date, previous=None):
    """检测已消费输入的修订；正常追加仅重读变化分区的旧日期前缀。

    文件指纹不变时复用已有内容摘要；变化后用有序的主键和值核对，允许
    增加新日期，禁止把历史修订误认为普通追加。仅使用受管已合并分区。
    """
    target = pd.Timestamp(through_date).floor("D")
    old = previous or {}
    entries = {}
    with duckdb.connect(config={"threads": 2}) as conn:
        for factor_id in sorted(set(factor_ids)):
            paths = sorted((Path(base_dir) / f"factor={factor_id}").glob("year=*/month=*/merged.parquet"))
            for path in paths:
                year, month = int(path.parent.parent.name.split("=")[1]), int(path.parent.name.split("=")[1])
                if (year, month) > (target.year, target.month):
                    continue
                key = str(path.resolve())
                stat = path.stat()
                stamp = [stat.st_size, stat.st_mtime_ns]
                cached = old.get(key)
                cutoff = min(target, pd.Timestamp(year=year, month=month, day=1) + pd.offsets.MonthEnd(0)).strftime("%Y-%m-%d")
                if cached and cached.get("stamp") == stamp and cached.get("cutoff") == cutoff:
                    entries[key] = cached
                    continue
                frame = conn.execute("SELECT htsc_code,time,value FROM read_parquet(?) WHERE time < ? ORDER BY htsc_code,time",
                    [str(path), pd.Timestamp(cutoff) + pd.Timedelta(days=1)]).df()
                # 时间明确统一到 ns，与 pandas 存储分辨率无关。
                frame["time"] = pd.to_datetime(frame.time).astype("datetime64[ns]")
                digest = hashlib.sha256(pd.util.hash_pandas_object(frame, index=False).to_numpy().tobytes()).hexdigest()
                entries[key] = dict(stamp=stamp, cutoff=cutoff, digest=digest, rows=len(frame))
    return entries


def assert_factor_prefix_unchanged(base_dir, factor_ids, through_date, previous):
    actual = factor_prefix_provenance(base_dir, factor_ids, through_date, previous)
    if (set(actual) != set(previous)
            or any(actual[key]["digest"] != previous[key]["digest"] for key in actual)):
        raise ValueError("独立因子缓存已消费的历史依赖发生修订，需核验并重建受影响状态")
    return actual


def market_input_prefixes(market_bases, adjustment_base, segments_path, through_date,
                          previous=None, turnover_base=None):
    """记录已消费行情/复权的逐分区、逐证券摘要，正常新增日期可继续。

    未改动分区只检查文件 stamp，不读取历史数据；分区改动后仅比较原
    截止日前的内容。新证券的历史不使其他证券的缓存失效。
    """
    import numpy as np
    target=pd.Timestamp(through_date).normalize()
    previous=previous or {};old=previous.get("entries",{});entries={}
    candidates=[]
    for base in market_bases:
        candidates.extend((p,"market") for p in Path(base).glob("year=*/month=*/merged.parquet"))
    candidates.extend((p,"adjustment") for p in Path(adjustment_base).glob("year=*/month=*/merged.parquet"))
    if turnover_base is not None:
        candidates.extend((p,"turnover") for p in Path(turnover_base).glob("year=*/month=*/merged.parquet"))
    if Path(segments_path).is_file():candidates.append((Path(segments_path),"segments"))
    with duckdb.connect(config={"threads":2}) as conn:
        for path,kind in sorted(candidates,key=lambda item:str(item[0])):
            cutoff=target
            match=re.search(r"year=(\d{4})[\\/]month=(\d{2})",str(path))
            if match:
                month=pd.Timestamp(year=int(match[1]),month=int(match[2]),day=1)
                if month>target:continue
                cutoff=min(target,month+pd.offsets.MonthEnd(0))
            key=str(path.resolve());stat=path.stat();stamp=[stat.st_size,stat.st_mtime_ns]
            cached=old.get(key);date=str(cutoff.date())
            if cached and cached.get("stamp")==stamp and cached.get("cutoff")==date:
                entries[key]=cached;continue
            if kind=="market":
                sql='''SELECT htsc_code,CAST(time AS TIMESTAMP_NS) AS time,
                    CAST(open AS DOUBLE) AS open,CAST(high AS DOUBLE) AS high,
                    CAST(low AS DOUBLE) AS low,CAST(close AS DOUBLE) AS close,
                    CAST(volume AS DOUBLE) AS volume FROM read_parquet(?)
                    WHERE time < ? ORDER BY htsc_code,time'''
            elif kind=="turnover":
                sql='''SELECT htsc_code,CAST(time AS TIMESTAMP_NS) AS time,
                    CAST(value AS DOUBLE) AS value,CAST(turnover_rate AS DOUBLE) AS turnover_rate
                    FROM read_parquet(?) WHERE time < ? ORDER BY htsc_code,time'''
            elif kind=="adjustment":
                sql='''SELECT htsc_code,CAST(time AS TIMESTAMP_NS) AS time,
                    CAST(adj_factor AS DOUBLE) AS adj_factor FROM read_parquet(?)
                    WHERE time < ? ORDER BY htsc_code,time'''
            else:
                sql='''SELECT htsc_code,CAST(begin_date AS TIMESTAMP_NS) AS time,
                    CAST(LEAST(end_date,?::DATE) AS TIMESTAMP_NS) AS end_date,
                    CAST(xdy AS DOUBLE) AS xdy FROM read_parquet(?)
                    WHERE begin_date < ? ORDER BY htsc_code,time'''
            # 分段末日为含当日边界，只摘要已消费日期；正常延长末段不属历史修订。
            params=([str(path),cutoff+pd.Timedelta(days=1)] if kind!="segments"
                    else [cutoff,str(path),cutoff+pd.Timedelta(days=1)])
            frame=conn.execute(sql,params).df();hashes={}
            if len(frame):
                for field in ["time","end_date"]:
                    if field in frame:frame[field]=pd.to_datetime(frame[field]).astype("datetime64[ns]")
                row_hash=pd.util.hash_pandas_object(frame.drop(columns="htsc_code"),index=False).to_numpy(np.uint64)
                for code,positions in frame.groupby("htsc_code",sort=False).indices.items():
                    hashes[str(code)]=[len(positions),hashlib.sha256(row_hash[positions].tobytes()).hexdigest()]
            entries[key]=dict(stamp=stamp,cutoff=date,code_hashes=hashes)
    return dict(through_date=str(target.date()),entries=entries)


def verify_market_input_prefixes(previous, *, market_bases, adjustment_base, segments_path,
                                  cached_codes, turnover_base=None):
    current=market_input_prefixes(market_bases,adjustment_base,segments_path,
        previous["through_date"],previous,turnover_base=turnover_base)
    old=previous["entries"];new=current["entries"];codes=set(cached_codes);changed=set()
    for key in set(old)|set(new):
        before=old.get(key,{}).get("code_hashes",{});after=new.get(key,{}).get("code_hashes",{})
        changed.update(code for code in codes & (set(before)|set(after)) if before.get(code)!=after.get(code))
    if changed:
        raise ValueError("已消费行情/复权发生历史修订，须从可信种子隔离重放: "+",".join(sorted(changed)))
    return current


def load_independent_input_contract(gate_path, *, market_bases, adjustment_base, segments_path, turnover_base=None):
    gate_path=Path(gate_path)
    gate=json.loads(gate_path.read_text(encoding="utf-8"))
    if gate.get("status")!="verified" or not gate.get("source_catalog") or not gate.get("codes"):
        raise ValueError(f"独立缓存启用清单未完成验收: {gate_path}")
    source_path=Path(gate["source_catalog"])
    encoded=source_path.read_bytes()
    if hashlib.sha256(encoded).hexdigest()!=gate.get("source_catalog_sha256"):
        raise ValueError(f"独立缓存来源清单指纹不匹配: {source_path}")
    source=json.loads(encoded.decode("utf-8"))
    return gate,verify_market_input_prefixes(source,market_bases=market_bases,
        adjustment_base=adjustment_base,segments_path=segments_path,cached_codes=gate["codes"],turnover_base=turnover_base)


def commit_independent_input_contract(gate_path,gate,source,*,market_bases,
                                      adjustment_base,segments_path,target_date,codes,turnover_base=None):
    if gate.get("state_date") and pd.Timestamp(target_date)<pd.Timestamp(gate["state_date"]):
        raise ValueError("拒绝独立缓存来源证据日期倒退")
    # 写结果期间若输入被别的更新修改，先拒绝提交递推状态。
    verify_market_input_prefixes(source,market_bases=market_bases,
        adjustment_base=adjustment_base,segments_path=segments_path,cached_codes=codes,turnover_base=turnover_base)
    current=market_input_prefixes(market_bases,adjustment_base,segments_path,target_date,source,turnover_base=turnover_base)
    gate_path=Path(gate_path)
    # 各入口的来源范围不同（例如普通因子还需换手率），不能相互覆盖。
    path=gate_path.parent/"source_prefixes"/gate_path.stem/f"source_{pd.Timestamp(target_date):%Y%m%d}.json"
    _atomic_json(path,current)
    updated={**gate,"source_catalog":str(path.resolve()),
        "source_catalog_sha256":hashlib.sha256(path.read_bytes()).hexdigest(),
        "codes":sorted(set(codes)),"state_date":str(pd.Timestamp(target_date).date())}
    _atomic_json(gate_path,updated)
    return updated


def _atomic_json(path: Path, payload: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    os.close(fd)
    tmp = Path(tmp_name)
    try:
        with tmp.open('w', encoding='utf-8') as stream:
            json.dump(payload, stream, ensure_ascii=False, indent=2)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def _factor_watermarks(base_dir: Path, factor_ids: set[str], allowed_codes=None) -> dict[str, str | None]:
    """每个因子只读取最新月份 merged 的 Parquet footer，不扫描历史数据行。"""
    result: dict[str, str | None] = {factor_id: None for factor_id in sorted(factor_ids)}
    latest_months: dict[str, tuple[int, int, Path]] = {}
    for path in base_dir.glob("factor=*/year=*/month=*/merged.parquet"):
        match = re.search(r"factor=([^\\/]+)[\\/]year=(\d{4})[\\/]month=(\d{2})", str(path))
        if not match:
            continue
        factor_id = match.group(1).strip()
        if factor_id not in result:
            continue
        key = (int(match.group(2)), int(match.group(3)))
        previous = latest_months.get(factor_id)
        if previous is None or key > previous[:2]:
            latest_months[factor_id] = (key[0], key[1], path.parent)
            continue
    paths: list[str] = []
    for _, _, month_dir in latest_months.values():
        merged = month_dir / "merged.parquet"
        candidates = ([merged] if merged.is_file() else []) + sorted(month_dir.glob("part_*.parquet"))
        paths.extend(str(path).replace("\\", "/") for path in candidates)
    if not paths:
        return result
    con = duckdb.connect(database=":memory:")
    try:
        if allowed_codes is not None:
            if not allowed_codes:
                raise ValueError("生产范围股票集合为空，不能验收水位")
            rows = con.execute(
                "SELECT factor, MAX(CAST(time AS DATE)) FROM read_parquet(?, "
                "hive_partitioning=true, union_by_name=true) WHERE htsc_code IN "
                "(SELECT UNNEST(?)) GROUP BY factor", [paths, sorted(allowed_codes)]).fetchall()
            for factor_id, day in rows:
                if factor_id in result and day is not None:
                    result[factor_id] = pd.Timestamp(day).strftime("%Y-%m-%d")
            return result
        rows = con.execute(
            """
            SELECT file_name, stats_max_value
            FROM parquet_metadata(?)
            WHERE path_in_schema = 'time'
            """,
            [paths],
        ).fetchall()
    finally:
        con.close()
    for file_name, max_dt in rows:
        match = re.search(r"[\\/]factor=([^\\/]+)[\\/]year=", str(file_name))
        factor_id = match.group(1).strip() if match else ""
        if factor_id not in result or max_dt is None:
            continue
        value = pd.Timestamp(max_dt).strftime("%Y-%m-%d")
        current = result[factor_id]
        result[factor_id] = max(current, value) if current is not None else value
    return result


def _month_starts(start: pd.Timestamp, end: pd.Timestamp) -> list[pd.Timestamp]:
    cursor = pd.Timestamp(year=start.year, month=start.month, day=1)
    end_month = pd.Timestamp(year=end.year, month=end.month, day=1)
    months: list[pd.Timestamp] = []
    while cursor <= end_month:
        months.append(cursor)
        cursor += pd.offsets.MonthBegin(1)
    return months


def _recent_factor_paths(
    base_dir: Path,
    factor_ids: set[str],
    start: pd.Timestamp,
    end: pd.Timestamp,
) -> list[str]:
    paths: list[str] = []
    months = _month_starts(start, end)
    for factor_id in sorted(factor_ids):
        factor_dir = base_dir / f"factor={factor_id}"
        for month in months:
            merged = (
                factor_dir
                / f"year={month.year:04d}"
                / f"month={month.month:02d}"
                / "merged.parquet"
            )
            if merged.is_file() and merged.stat().st_size >= 12:
                paths.append(str(merged).replace("\\", "/"))
    return paths


def _recent_factor_coverage_issues(
    base_dir: Path,
    factor_ids: set[str],
    target: pd.Timestamp,
    *,
    coverage_days: int = RECENT_COVERAGE_DAYS,
    min_previous_day_ratio: float = MIN_PREVIOUS_DAY_COVERAGE_RATIO,
    allowed_codes: set[str] | None = None,
) -> tuple[list[dict[str, object]], str]:
    """检查最近交易日的代码覆盖突降、整日缺失及主键质量。"""
    if not 0.0 < float(min_previous_day_ratio) <= 1.0:
        raise ValueError("min_previous_day_ratio 必须位于 (0, 1]")
    audit_start = target - pd.Timedelta(days=max(1, int(coverage_days)))
    paths = _recent_factor_paths(base_dir, factor_ids, audit_start, target)
    if not paths:
        return [], audit_start.strftime("%Y-%m-%d")

    con = duckdb.connect(database=":memory:")
    try:
        scope_filter = ""
        if allowed_codes is not None:
            if not allowed_codes:
                raise ValueError("生产范围股票集合为空，不能以空分母验收")
            con.register("factor_scope_codes", pd.DataFrame({"code": sorted(allowed_codes)}))
            scope_filter = (" AND (htsc_code IS NULL OR TRIM(CAST(htsc_code AS VARCHAR)) = '' "
                            "OR UPPER(TRIM(CAST(htsc_code AS VARCHAR))) IN "
                            "(SELECT code FROM factor_scope_codes))")
        rows = con.execute(
            """
            SELECT
                CAST(factor AS VARCHAR) AS factor_id,
                CAST(time AS DATE) AS trade_date,
                COUNT(*) AS row_count,
                COUNT(DISTINCT UPPER(TRIM(CAST(htsc_code AS VARCHAR)))) AS code_count,
                SUM(
                    CASE
                        WHEN htsc_code IS NULL
                          OR TRIM(CAST(htsc_code AS VARCHAR)) = ''
                          OR time IS NULL
                        THEN 1 ELSE 0
                    END
                ) AS null_key_count
            FROM read_parquet(?, hive_partitioning=true, union_by_name=true)
            WHERE (time IS NULL
               OR CAST(time AS DATE) BETWEEN ? AND ?)
            """ + scope_filter + """
            GROUP BY 1, 2
            """,
            [paths, audit_start.date(), target.date()],
        ).fetchall()
    finally:
        con.close()

    observations: dict[str, dict[pd.Timestamp, dict[str, int]]] = {}
    date_factor_counts: dict[pd.Timestamp, int] = {}
    issues: list[dict[str, object]] = []
    for factor_id, raw_date, row_count, code_count, null_key_count in rows:
        normalized_id = str(factor_id).strip()
        if normalized_id not in factor_ids:
            continue
        if raw_date is None:
            if int(null_key_count or 0) > 0:
                issues.append(
                    {
                        "factor_id": normalized_id,
                        "trade_date": None,
                        "issue": "null_primary_key",
                        "null_key_count": int(null_key_count or 0),
                    }
                )
            continue
        trade_date = pd.Timestamp(raw_date).floor("D")
        observations.setdefault(normalized_id, {})[trade_date] = {
            "row_count": int(row_count or 0),
            "code_count": int(code_count or 0),
            "null_key_count": int(null_key_count or 0),
        }
        date_factor_counts[trade_date] = date_factor_counts.get(trade_date, 0) + 1

    max_date_presence = max(date_factor_counts.values(), default=0)
    expected_date_threshold = max(1, math.ceil(max_date_presence * 0.50))
    expected_dates = sorted(
        trade_date
        for trade_date, presence in date_factor_counts.items()
        if presence >= expected_date_threshold
    )

    for factor_id in sorted(factor_ids):
        by_date = observations.get(factor_id, {})
        previous_count: int | None = None
        previous_date: pd.Timestamp | None = None
        for trade_date in expected_dates:
            item = by_date.get(trade_date)
            if item is None:
                issues.append(
                    {
                        "factor_id": factor_id,
                        "trade_date": trade_date.strftime("%Y-%m-%d"),
                        "issue": "missing_trade_date",
                    }
                )
                previous_count = None
                previous_date = None
                continue

            row_count = item["row_count"]
            code_count = item["code_count"]
            duplicate_rows = max(0, row_count - code_count)
            if duplicate_rows:
                issues.append(
                    {
                        "factor_id": factor_id,
                        "trade_date": trade_date.strftime("%Y-%m-%d"),
                        "issue": "duplicate_primary_key",
                        "duplicate_rows": duplicate_rows,
                    }
                )
            if item["null_key_count"]:
                issues.append(
                    {
                        "factor_id": factor_id,
                        "trade_date": trade_date.strftime("%Y-%m-%d"),
                        "issue": "null_primary_key",
                        "null_key_count": item["null_key_count"],
                    }
                )
            if previous_count and code_count < previous_count * float(min_previous_day_ratio):
                issues.append(
                    {
                        "factor_id": factor_id,
                        "trade_date": trade_date.strftime("%Y-%m-%d"),
                        "issue": "code_coverage_drop",
                        "previous_trade_date": previous_date.strftime("%Y-%m-%d") if previous_date is not None else None,
                        "previous_code_count": previous_count,
                        "code_count": code_count,
                        "coverage_ratio": round(code_count / previous_count, 6),
                    }
                )
            previous_count = code_count
            previous_date = trade_date

    issues.sort(
        key=lambda item: (
            str(item.get("factor_id", "")),
            str(item.get("trade_date") or ""),
            str(item.get("issue", "")),
        )
    )
    return issues, audit_start.strftime("%Y-%m-%d")


def _state_last_date(path: Path) -> str | None:
    """读取状态文件的日期列；状态文件不存在或格式异常时返回 null。"""
    if not path.is_file():
        return None
    try:
        columns = pd.read_parquet(path, columns=["last_dt"])
        value = pd.to_datetime(columns["last_dt"], errors="coerce").max()
    except Exception:
        return None
    return pd.Timestamp(value).strftime("%Y-%m-%d") if pd.notna(value) else None


def _cache_entry(states: Path, source_name: str, target_text: str) -> dict[str, object]:
    source = states / source_name
    latest_last_dt = _state_last_date(source)
    if not source.is_file():
        cache_status = "missing"
    elif latest_last_dt is None:
        cache_status = "invalid"
    elif latest_last_dt < target_text:
        cache_status = "stale"
    else:
        cache_status = "ready"
    return {
        "latest_file": source_name,
        "status": cache_status,
        "latest_exists": source.is_file(),
        "latest_last_dt": latest_last_dt,
        "snapshot_eligible": latest_last_dt == target_text,
    }


def _snapshot_sort_key(path: Path) -> tuple[str, float]:
    match = re.search(r"_(\d{8})\.parquet$", path.name)
    return (match.group(1) if match else "00000000", path.stat().st_mtime)


def update_factor_cache_manifest(
    *,
    factor_base_dir: str | Path,
    target_date: str | pd.Timestamp,
    factor_ids: Mapping[str, str] | set[str],
    state_dir: str | Path,
    state_files: tuple[str, ...] = (
        "ama_latest_state.parquet",
        "chip_structure_latest_state.parquet",
        "sector_aggregate_latest_state.parquet",
        "bottom_fishing_history_latest_state.parquet",
    ),
    retired_factor_ids: set[str] | None = None,
    updated_factor_ids: Iterable[str] | Mapping[str, str] | None = None,
    rotate_snapshots: bool = True,
    recent_coverage_days: int = RECENT_COVERAGE_DAYS,
    min_previous_day_coverage_ratio: float = MIN_PREVIOUS_DAY_COVERAGE_RATIO,
    production_scope: dict | None = None,
) -> Path:
    """记录所有受管因子水位，并在完整时保存当日状态快照。

    ``updated_factors`` 表示本次运行实际产出或水位发生变化的因子，
    不再把所有已经覆盖目标日的因子误记为“本次更新”。
    """
    base = Path(factor_base_dir)
    states = Path(state_dir)
    target = pd.Timestamp(target_date).floor("D")
    # 主流程传入中文显示名 -> 稳定英文目录名；清单统一使用英文 ID。
    all_ids = {
        str(factor_id).strip()
        for factor_id in (factor_ids.values() if isinstance(factor_ids, Mapping) else factor_ids)
        if str(factor_id).strip()
    }
    retired = {
        str(factor_id).strip()
        for factor_id in (retired_factor_ids or set())
        if str(factor_id).strip()
    }
    # 退役因子可能仍存在于历史身份目录，但不再属于当前计算契约，
    # 不应阻塞完整水位，也不应触发伪造数据的补写。
    ids = all_ids.difference(retired)
    watermarks = _factor_watermarks(base, ids,
        allowed_codes=set(production_scope["stock_codes"]) if production_scope else None)
    target_text = target.strftime("%Y-%m-%d")
    manifest_path = states / "factor_cache_manifest.json"
    previous_watermarks: dict[str, str | None] = {}
    previous_manifest_exists = manifest_path.is_file()
    if previous_manifest_exists:
        try:
            previous_payload = json.loads(manifest_path.read_text(encoding="utf-8"))
            previous_values = previous_payload.get("factors", {})
            if isinstance(previous_values, dict):
                previous_watermarks = {
                    str(factor_id).strip(): (
                        str(value).strip() if value is not None and str(value).strip() else None
                    )
                    for factor_id, value in previous_values.items()
                    if str(factor_id).strip()
                }
        except (OSError, json.JSONDecodeError, TypeError):
            # 损坏的旧清单不能阻止当前水位重建；当前文件仍会原子替换。
            previous_watermarks = {}

    changed_by_watermark = {
        factor_id
        for factor_id, value in watermarks.items()
        if value is not None and value != previous_watermarks.get(factor_id)
    }
    if updated_factor_ids is None:
        explicit_updated: set[str] = set()
    else:
        raw_updated = (
            updated_factor_ids.values()
            if isinstance(updated_factor_ids, Mapping)
            else updated_factor_ids
        )
        explicit_updated = {
            str(factor_id).strip()
            for factor_id in raw_updated
            if str(factor_id).strip()
        }
    inferred_updated = changed_by_watermark if previous_manifest_exists else set()
    if updated_factor_ids is None and not previous_manifest_exists:
        # 首次建立清单时没有历史基线；兼容旧调用，已存在水位的因子视为
        # 初始快照的一部分。主生成器会显式传入本次实际产出因子集合。
        inferred_updated = {
            factor_id for factor_id, value in watermarks.items() if value is not None
        }
    updated_factors = sorted(
        (inferred_updated | explicit_updated).intersection(ids)
        - {factor_id for factor_id, value in watermarks.items() if value is None}
    )
    watermark_incomplete = {
        factor_id
        for factor_id, value in watermarks.items()
        if value is None or value < target_text
    }
    recent_coverage_issues, recent_coverage_start = _recent_factor_coverage_issues(
        base,
        ids,
        target,
        coverage_days=recent_coverage_days,
        min_previous_day_ratio=min_previous_day_coverage_ratio,
        allowed_codes=set(production_scope["stock_codes"]) if production_scope else None,
    )
    coverage_incomplete = {
        str(item.get("factor_id", "")).strip()
        for item in recent_coverage_issues
        if str(item.get("factor_id", "")).strip()
    }
    # 完整性同时要求水位到达目标日，且最近 45 天没有整日缺失、
    # 代码覆盖突降、重复键或空主键；与本次是否更新完全解耦。
    incomplete_factors = sorted(watermark_incomplete | coverage_incomplete)
    complete = bool(ids) and not incomplete_factors
    status = "complete" if complete else "incomplete"
    manifest = {
        "schema_version": CACHE_SCHEMA_VERSION,
        "status": status,
        "asof_date": target.strftime("%Y-%m-%d"),
        "updated_at": datetime.now().isoformat(timespec="seconds"),
        "factor_count": len(ids),
        "updated_factor_count": len(updated_factors),
        "retired_factor_count": len(retired),
        "retired_factors": sorted(retired),
        "updated_factors": updated_factors,
        "incomplete_factors": incomplete_factors,
        "recent_coverage": {
            "start_date": recent_coverage_start,
            "end_date": target_text,
            "days": max(1, int(recent_coverage_days)),
            "min_previous_day_ratio": float(min_previous_day_coverage_ratio),
        },
        "recent_coverage_issues": recent_coverage_issues,
        "factors": watermarks,
        "caches": {source_name: _cache_entry(states, source_name, target_text) for source_name in state_files},
        "snapshot_policy": {"max_snapshots": MAX_SNAPSHOTS, "delete_only_after_complete": True},
    }
    if production_scope:
        manifest["production_scope"] = factor_production_scope_summary(production_scope)
        if "sector_aggregate_latest_state.parquet" in manifest["caches"]:
            manifest["caches"]["sector_aggregate_latest_state.parquet"]["active_in_production_scope"] = False
            manifest["caches"]["sector_aggregate_latest_state.parquet"]["snapshot_eligible"] = False
    # 独立因子缓存由自身提交协议轮转；这里仅如实登记实际缓存水位。
    for independent_path in sorted((states / "independent").rglob("latest.parquet")):
        relative = str(independent_path.relative_to(states)).replace("\\", "/")
        manifest["caches"][relative] = _cache_entry(states, relative, target_text)
        manifest["caches"][relative]["factor_id"] = independent_path.relative_to(states / "independent").parts[0]
        manifest["caches"][relative]["independent_state"] = True
    _atomic_json(manifest_path, manifest)
    if not complete or not rotate_snapshots:
        return manifest_path

    states.mkdir(parents=True, exist_ok=True)
    stamp = target.strftime("%Y%m%d")
    for source_name in state_files:
        source = states / source_name
        cache_entry = manifest["caches"][source_name]
        if not source.is_file() or not cache_entry.get("snapshot_eligible", False):
            continue
        snapshot = states / f"{source.stem}_{stamp}{source.suffix}"
        fd, tmp_name = tempfile.mkstemp(prefix=f".{snapshot.name}.", suffix=".tmp", dir=states)
        os.close(fd)
        tmp = Path(tmp_name)
        try:
            shutil.copy2(source, tmp)
            os.replace(tmp, snapshot)
        finally:
            tmp.unlink(missing_ok=True)

    for source_name in state_files:
        pattern = f"{Path(source_name).stem}_????????{Path(source_name).suffix}"
        snapshots = sorted(states.glob(pattern), key=_snapshot_sort_key, reverse=True)
        for old in snapshots[MAX_SNAPSHOTS:]:
            old.unlink(missing_ok=True)
    return manifest_path


# 通用数值运算状态，不保存或共用不同因子的业务状态文件。
def numeric_checkpoint_signature():
    names = {"compute_numerical_checkpoint", "NumericCheckpointFrame",
             "_rolling_numeric_checkpoint", "_NumericCheckpointRolling", "_NumericCheckpointEWM"}
    tree = ast.parse(Path(__file__).read_text(encoding="utf-8-sig"))
    source = "\n".join(ast.dump(node, include_attributes=False) for node in tree.body
                       if isinstance(node, (ast.FunctionDef, ast.ClassDef)) and node.name in names)
    return hashlib.sha256(source.encode("utf-8")).hexdigest()


def compute_numerical_checkpoint(builder, inputs, *, initial_states=None, valid_bar=None,
                                 window=384, context_bars=32, owner, operator_scope=None):
    """在原公式上继续数值检查点；调用方独立保存每个输出因子的状态。

    bootstrap 由调用方显式提供该证券完整历史。常规续算只接受已核验的
    read_start 尾部，按逐股真实 K 线压紧。窗口并非递推公式重新初始化点。
    """
    initial = dict(initial_states or {})
    reference = inputs["C"]
    valid = (valid_bar.reindex_like(reference).fillna(False).astype(bool)
             if valid_bar is not None else pd.DataFrame(True,index=reference.index,columns=reference.columns))
    dates, raw, counts, anchors = {}, {}, {}, {}
    fields = tuple(inputs)

    def digest(index, values):
        result = hashlib.sha256(pd.DatetimeIndex(index).as_unit("ns").asi8.tobytes())
        array = np.asarray(values, dtype="<f8").copy()
        array[np.isnan(array)] = np.nan
        result.update(array.tobytes())
        return result.hexdigest()

    for code in reference.columns:
        rows = reference.index[valid[code].to_numpy()]
        old = initial.get(code)
        if old:
            if old.get("owner") != owner or tuple(old.get("fields",[])) != fields:
                raise ValueError(f"数值缓存归属或输入字段不一致: {owner}/{code}")
            rows = rows[rows >= pd.Timestamp(old["read_start"])]
            if not len(rows) or rows[0] != pd.Timestamp(old["read_start"]):
                raise ValueError(f"数值缓存原始窗口缺失: {owner}/{code}")
            if rows[-1] < pd.Timestamp(old["last_date"]):
                raise ValueError(f"数值缓存不得倒退: {owner}/{code}")
        if not len(rows):
            continue
        data = np.column_stack([inputs[key].loc[rows,code].to_numpy(float) for key in fields])
        if old:
            mask = rows <= pd.Timestamp(old["last_date"])
            if digest(rows[mask], data[mask]) != old["input_digest"]:
                raise ValueError(f"数值缓存已消费输入发生修订，须隔离重放: {owner}/{code}")
        dates[code],raw[code],counts[code] = rows,data,len(rows)
        anchors[code] = max(0,len(rows)-int(window)-1)
    if not counts:
        return {"factor_dfs":{},"factor_name_map":{}},{}
    index = pd.RangeIndex(max(counts.values()))
    columns = pd.Index(list(counts))
    context = dict(initial=initial,counts=counts,dates=dates,anchors=anchors,ewm=[],rolling=[],operators=[])
    packed = {}
    for position,field in enumerate(fields):
        data = np.full((len(index),len(columns)),np.nan)
        for j,code in enumerate(columns):
            data[:counts[code],j] = raw[code][:,position]
        frame = NumericCheckpointFrame(data,index=index,columns=columns)
        frame._checkpoint_context = context
        packed[field] = frame
    from contextlib import nullcontext
    with operator_scope(context) if operator_scope else nullcontext():
        result = builder(**packed)
    restored = {}
    for key,frame in result["factor_dfs"].items():
        output = pd.DataFrame(np.nan,index=reference.index,columns=reference.columns.intersection(frame.columns))
        for code in columns.intersection(output.columns):
            output.loc[dates[code],code] = frame[code].iloc[:counts[code]].to_numpy(float)
        restored[key] = output
    next_states = {}
    for code in columns:
        start = max(0,anchors[code]-int(context_bars))
        old = initial.get(code,{})
        before = int(old.get("count_before_read",0))
        state = dict(owner=owner,fields=list(fields),last_date=str(dates[code][-1].date()),
                     read_start=str(dates[code][start].date()),anchor_date=str(dates[code][anchors[code]].date()),
                     count_before_read=before+start,history_count=before+counts[code],
                     input_digest=digest(dates[code][start:],raw[code][start:]),
                     ewm=[slot.get(code) for slot in context["ewm"]],
                     rolling=[slot.get(code) for slot in context["rolling"]])
        if operator_scope is not None:
            state["operators"] = [slot[code] for slot in context["operators"]]
            if old and len(old.get("operators",[])) != len(state["operators"]):
                raise ValueError(f"动态算子结构变化: {owner}/{code}")
        tail_dates=dates[code][-5:]
        state["output_tail"]={key:{str(day.date()):float(frame.at[day,code]) if np.isfinite(frame.at[day,code]) else None
                                   for day in tail_dates}
                              for key,frame in restored.items() if code in frame.columns}
        if old and (len(old["ewm"]) != len(state["ewm"]) or len(old["rolling"]) != len(state["rolling"])):
            raise ValueError(f"数值缓存运算结构变化: {owner}/{code}")
        next_states[code] = state
    return {**result,"factor_dfs":restored},next_states


class NumericCheckpointFrame(pd.DataFrame):
    """仅显式增量调用使用；不修改 pandas 全局方法或原公式。"""
    _metadata = ["_checkpoint_context"]

    @property
    def _constructor(self):
        return NumericCheckpointFrame

    def ewm(self, *args, **kwargs):
        context = getattr(self, "_checkpoint_context", None)
        if context is None:
            return super().ewm(*args, **kwargs)
        if args or kwargs.get("adjust", True) or kwargs.get("times") is not None:
            raise ValueError("纯技术检查点只接受已核验的 adjust=False EWM")
        return _NumericCheckpointEWM(self, context, kwargs)

    def rolling(self, *args, **kwargs):
        context = getattr(self,"_checkpoint_context",None)
        if context is None:
            return super().rolling(*args,**kwargs)
        return _NumericCheckpointRolling(self,context,args,kwargs)


@njit(cache=True, fastmath=False)
def _rolling_numeric_checkpoint(values, window, minimum, kind, ddof, initial, buffer,
                       old_anchor, new_anchor):
    """定长滚动的 Kahan/Welford 运算状态，保留增删顺序与补偿项。"""
    # state: count, sum/mean, squared deviations, add/remove compensation,
    # negative count, equal-value run length, previous value, last output.
    state = initial.copy()
    queue = np.full(window,np.nan)
    size = len(buffer)
    queue[:size] = buffer
    head = size % window
    result = np.full(len(values),np.nan)
    if old_anchor >= 0:
        result[old_anchor] = state[8]
    checkpoint = initial.copy()
    retained = buffer.copy()
    for pos in range(old_anchor+1,len(values)):
        if window == 1:
            state[:7] = 0.0
            state[7] = values[pos]
            size = 0
        if size == window:
            removed = queue[head]
            if not np.isnan(removed):
                state[0] -= 1
                if kind < 2:
                    y = -removed - state[4]
                    total = state[1] + y
                    state[4] = total - state[1] - y
                    state[1] = total
                    if np.signbit(removed): state[5] -= 1
                elif state[0] != 0:
                    prior = state[1] - state[4]
                    y = removed - state[4]
                    delta = y - state[1]
                    state[4] = delta + state[1] - y
                    state[1] = state[1] - delta / state[0]
                    state[2] = state[2] - (removed-prior)*(removed-state[1])
                else:
                    state[1],state[2] = 0.0,0.0
        else:
            size += 1
        current = values[pos]
        queue[head] = current
        head = (head+1) % window
        if not np.isnan(current):
            state[0] += 1
            state[6] = state[6]+1 if current == state[7] else 1
            state[7] = current
            if kind < 2:
                y = current-state[3]
                total = state[1]+y
                state[3] = total-state[1]-y
                state[1] = total
                if np.signbit(current): state[5] += 1
            else:
                prior = state[1]-state[3]
                y = current-state[3]
                delta = y-state[1]
                state[3] = delta+state[1]-y
                state[1] = state[1]+delta/state[0]
                state[2] = state[2]+(current-prior)*(current-state[1])
        value = np.nan
        count = state[0]
        if kind == 0 and count >= minimum:
            value = (0.0 if count == 0 else state[7]*count if state[6] >= count else state[1])
        elif kind == 1 and count >= minimum and count > 0:
            value = state[1]/count
            if state[6] >= count: value = state[7]
            elif state[5] == 0 and value < 0: value = 0.0
            elif state[5] == count and value > 0: value = 0.0
        elif kind >= 2 and count >= max(minimum,1) and count > ddof:
            value = 0.0 if count == 1 or state[6] >= count else state[2]/(count-ddof)
            if kind == 3: value = np.sqrt(max(value,0.0))
        result[pos] = value
        state[8] = value
        if pos == new_anchor:
            checkpoint = state.copy()
            retained = np.empty(size)
            begin = head if size == window else 0
            for j in range(size): retained[j] = queue[(begin+j)%window]
    return result,checkpoint,retained


class _NumericCheckpointRolling:
    def __init__(self,frame,context,args,kwargs):
        self.frame,self.context,self.args,self.kwargs = frame,context,args,kwargs

    def __getattr__(self,name):
        def execute(*args,**kwargs):
            if name in {"mean","sum","var","std"}:
                return self._stateful(name,args,kwargs)
            result = getattr(pd.DataFrame(self.frame).rolling(*self.args,**self.kwargs),name)(*args,**kwargs)
            if isinstance(result,pd.DataFrame):
                result = NumericCheckpointFrame(result)
                result._checkpoint_context = self.context
            return result
        return execute

    def _stateful(self,name,args,kwargs):
        options = dict(self.kwargs)
        if len(self.args)>1:
            raise ValueError("滚动检查点需要显式窗口参数")
        window = options.pop("window",self.args[0] if self.args else None)
        minimum = options.pop("min_periods",None)
        if options or not isinstance(window,(int,np.integer)) or window<=0:
            raise ValueError(f"未验收的滚动参数: {self.args}/{self.kwargs}")
        minimum = int(window if minimum is None else minimum)
        ddof = int(kwargs.pop("ddof", args[0] if args else 1))
        if kwargs or (args and name not in {"std","var"}) or len(args)>1:
            raise ValueError("未验收的滚动聚合参数")
        parameters = dict(name=name,window=int(window),minimum=minimum,ddof=ddof)
        context=self.context; slot=len(context["rolling"])
        result=pd.DataFrame(np.nan,index=self.frame.index,columns=self.frame.columns)
        captures={}
        kind={"sum":0,"mean":1,"var":2,"std":3}[name]
        for code in self.frame.columns:
            n=context["counts"][code]
            previous=context["initial"].get(code)
            old=previous.get("rolling",[]) if previous else []
            if previous and slot>=len(old):
                raise ValueError(f"滚动状态调用数不匹配: {code}/{slot}")
            if old:
                state=old[slot]
                if state["parameters"]!=parameters:
                    raise ValueError(f"滚动参数与种子不一致: {code}/{slot}")
                seed=np.array([np.nan if v is None else v for v in state["state"]],float)
                buffer=np.array([np.nan if v is None else v for v in state["buffer"]],float)
                anchor=context["dates"][code].get_indexer([pd.Timestamp(previous["anchor_date"])])[0]
            else:
                seed=np.zeros(9);seed[7:]=np.nan;buffer=np.array([],float);anchor=-1
            raw=self.frame[code].iloc[:n].to_numpy(float).copy()
            raw[~np.isfinite(raw)]=np.nan
            values,checkpoint,retained=_rolling_numeric_checkpoint(raw,int(window),minimum,kind,ddof,
                seed,buffer,anchor,context["anchors"][code])
            result.loc[self.frame.index[:n],code]=values
            encode=lambda array:[float(x) if np.isfinite(x) else None for x in array]
            captures[code]=dict(parameters=parameters,state=encode(checkpoint),buffer=encode(retained))
        context["rolling"].append(captures)
        wrapped=NumericCheckpointFrame(result);wrapped._checkpoint_context=context
        return wrapped


class _NumericCheckpointEWM:
    def __init__(self, frame, context, kwargs):
        self.frame, self.context, self.kwargs = frame, context, kwargs

    def mean(self, *args, **kwargs):
        if args or kwargs:
            raise ValueError("纯技术检查点不支持改变 EWM mean 执行参数")
        context = self.context
        slot = len(context["ewm"])
        data = pd.DataFrame(self.frame)
        result = pd.DataFrame(np.nan, index=data.index, columns=data.columns)
        captures = {}
        for code in data.columns:
            n = context["counts"][code]
            values = data[code].iloc[:n]
            previous = context["initial"].get(code)
            old = previous.get("ewm", []) if previous else []
            if previous and slot >= len(old):
                raise ValueError(f"EWM 检查点调用数变化: {code}/{slot}")
            if old:
                state = old[slot]
                if state["parameters"] != self.kwargs:
                    raise ValueError(f"EWM 参数与种子不一致: {code}/{slot}")
                dates = context["dates"][code]
                anchor = dates.get_indexer([pd.Timestamp(previous["anchor_date"])])[0]
                if anchor < 0:
                    raise ValueError(f"EWM 缺少种子对应的真实 K 线: {code}")
                weighted = state["weighted"]
                gap = int(state["gap"])
                # pandas adjust=False/ignore_na=False 的衰减必须包含 NaN
                # 间隔。以同一 pandas 内核续算，保留相同运算顺序和舍入。
                prefix = [weighted] + [np.nan] * gap if weighted is not None else []
                tail = values.iloc[anchor + 1:].to_numpy(dtype=float)
                replay = pd.Series(np.concatenate([np.asarray(prefix, dtype=float), tail]))
                continued = replay.ewm(**self.kwargs).mean().to_numpy()
                out = np.full(n, np.nan)
                out[anchor] = np.nan if weighted is None else weighted
                out[anchor + 1:] = continued[len(prefix):]
            else:
                anchor = -1
                out = values.ewm(**self.kwargs).mean().to_numpy()
            result.loc[data.index[:n], code] = out
            new_anchor = context["anchors"][code]
            if new_anchor < anchor:
                raise ValueError(f"EWM 检查点不可倒退: {code}")
            end_value = out[new_anchor]
            raw = values.to_numpy(dtype=float)
            gap_new = 0
            j = new_anchor
            while j > anchor and not np.isfinite(raw[j]):
                gap_new += 1
                j -= 1
            if old and j == anchor:
                gap_new += int(old[slot]["gap"])
            captures[code] = {"parameters": dict(self.kwargs),
                "weighted": float(end_value) if np.isfinite(end_value) else None,
                "gap": gap_new}
        context["ewm"].append(captures)
        wrapped = NumericCheckpointFrame(result)
        wrapped._checkpoint_context = context
        return wrapped
