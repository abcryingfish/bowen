"""按当日盘前种子和本地收盘行情重算；默认隔离，--publish 才发布。

范围仅九个实盘信号和 MAC bundle，不推进全量水位，不修改全局状态。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sqlite3
import sys
import time
import uuid
from pathlib import Path

import numpy as np
import pandas as pd
import pyarrow.parquet as pq

ROOT = Path(__file__).resolve().parents[1]
sys.path.append(str(ROOT / "实盘环境/实时因子"))
from realtime_factor_core import load_close_factor_bundle, TRACKABLE_SIGNAL_NAMES


def sha(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def compare_snapshot(date, factors, snapshot_dir):
    path = snapshot_dir / f"factor_snapshot_{date}.sqlite"
    result = {"available": path.exists(), "factors": {}, "mismatches": []}
    if not path.exists():
        return result
    with sqlite3.connect(path.as_uri() + "?mode=ro", uri=True) as conn:
        fields = {r[1] for r in conn.execute("pragma table_info(stock_snapshots)")}
        metadata = "factor_meta_json" if "factor_meta_json" in fields else "'{}'"
        rows = conn.execute(f"select htsc_code,quote_at,factors_json,{metadata} from stock_snapshots").fetchall()
    for code, quote_at, raw_values, raw_meta in rows:
        values, meta = json.loads(raw_values), json.loads(raw_meta)
        for name, old in values.items():
            if name not in factors or code not in factors[name].columns:
                continue
            timestamp = meta.get(name, {}).get("quote_at", quote_at)
            if not f"{date} 15:00:00" <= timestamp <= f"{date} 15:05:59":
                continue
            new = float(factors[name].iloc[0][code])
            stats = result["factors"].setdefault(name, {"evaluated": 0, "unknown": 0, "mismatches": 0})
            stats["unknown" if old is None else "evaluated"] += 1
            equal = pd.isna(new) if old is None else np.isfinite(new) and float(old) == new
            if not equal:
                stats["mismatches"] += 1
                result["mismatches"].append({"htsc_code": code, "factor": name,
                    "snapshot": old, "recomputed": None if pd.isna(new) else new})
    result["no_saved_close_snapshot"] = sorted(set(TRACKABLE_SIGNAL_NAMES) - set(result["factors"]))
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--date", required=True)
    parser.add_argument("--output-dir", required=True)
    parser.add_argument("--publish", action="store_true")
    parser.add_argument("--state-db", default="D:/database/realtime_factor_state/factor_state.sqlite",
                        help="盘前版本主库；历史修复可指定已独立核验的隔离库")
    args = parser.parse_args()
    date = pd.Timestamp(args.date).normalize()
    day = str(date.date())
    out = Path(args.output_dir).resolve()
    out.mkdir(parents=True, exist_ok=True)
    base = Path("D:/database/signal_daily")
    started = time.perf_counter()
    protected = [base / "_state/chip_structure_latest_state.parquet",
                 base / "_state/ama_latest_state.parquet", base / "_meta/factor_batch_watermark.json",
                 base / "_state/factor_cache_manifest.json",
                 Path("D:/database/realtime_factor_state/factor_state.sqlite")]
    before = {str(p): sha(p) for p in protected if p.exists()}
    bundle = load_close_factor_bundle(day, state_db=args.state_db, verify_saved_snapshot=False)
    frames = bundle["factor_dfs"]
    computed = pd.concat([frame.T.iloc[:, 0].rename(name) for name, frame in frames.items()], axis=1)
    computed.index.name = "htsc_code"
    if np.isinf(computed.to_numpy(dtype=float)).any():
        raise FloatingPointError("收盘计算出现无穷值，停止发布")
    computed.insert(0, "time", date)
    computed.reset_index().to_parquet(out / f"recomputed_{date:%Y%m%d}.parquet", index=False)
    comparison = compare_snapshot(day, frames, Path("D:/database/intraday_signal_web/factor_snapshots"))
    report = {"date": day, "provenance": bundle["provenance"], "comparison": comparison,
              "published": False, "partitions": [], "protected_sha256": before}
    def save_report():
        report["elapsed_seconds"] = round(time.perf_counter() - started, 3)
        (out / "verification.json").write_text(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")
    save_report()
    if comparison["mismatches"]:
        raise RuntimeError(f"收盘快照仍有 {len(comparison['mismatches'])} 项差异，未发布，详见 verification.json")
    if day == "2026-11-13":
        for code, buy, tdx in [("000012.SZ", 1, 0), ("001221.SZ", 1, 1), ("605337.SH", 0, 1)]:
            assert computed.at[code, "total_buy_signal"] == buy
            assert computed.at[code, "tdx_five_day_level6_no_concentration"] == tdx
    # 先生成并读回所有候选分区；通过后才开始逐文件原子发布。
    staged = []
    for name in sorted(frames):
        path = base / f"factor={name}/year={date.year}/month={date.month:02d}/merged.parquet"
        if not path.exists():
            raise FileNotFoundError(f"正式因子分区缺失: {path}")
        original_hash = sha(path)
        old = pq.ParquetFile(path).read().to_pandas()
        if old.duplicated(["htsc_code", "time"]).any():
            raise ValueError(f"正式分区主键重复: {path}")
        target = pd.to_datetime(old.time).eq(date) & old.htsc_code.isin(computed.index)
        if int(target.sum()) != len(computed):
            raise ValueError(f"{name} 目标日股票覆盖不完整，停止发布")
        new = old.copy()
        raw_replacement = new.loc[target, "htsc_code"].map(computed[name])
        replacement = raw_replacement.astype(old.value.dtype)
        if np.any(np.isfinite(raw_replacement.to_numpy(dtype=float)) & ~np.isfinite(replacement.to_numpy(dtype=float))):
            raise FloatingPointError(f"{name} 转换正式存储类型溢出，停止发布")
        new.loc[target, "value"] = replacement.to_numpy()
        changed = ~(old.value.eq(new.value) | (old.value.isna() & new.value.isna()))
        candidate = out / "staged" / name / "merged.parquet"
        candidate.parent.mkdir(parents=True, exist_ok=True)
        new.to_parquet(candidate, index=False)
        readback = pq.ParquetFile(candidate).read().to_pandas()
        pd.testing.assert_frame_equal(new, readback)
        pd.testing.assert_frame_equal(old.loc[~target], readback.loc[~target])
        staged.append((path, candidate, original_hash, int(changed.sum())))
        report["partitions"].append({"factor": name, "changed_rows": int(changed.sum()),
                                      "target_rows": int(target.sum()), "original_sha256": original_hash})
    if before != {str(p): sha(p) for p in protected if p.exists()}:
        raise RuntimeError("计算期间全局状态或水位变化，停止发布")
    if args.publish:
        # 没有实测快照覆盖不能自动冒充一次已核验的历史修复。
        if not comparison["available"] or not comparison["factors"]:
            raise RuntimeError("目标日没有可核验的收盘快照，仅保留隔离结果")
        for path, candidate, original_hash, count in staged:
            if sha(path) != original_hash:
                raise RuntimeError(f"正式分区被其他任务修改，停止发布: {path}")
        published = []
        try:
            for path, candidate, original_hash, count in staged:
                if not count:
                    continue
                backup = out / "backup" / path.relative_to(base)
                backup.parent.mkdir(parents=True, exist_ok=True)
                if backup.exists() and sha(backup) != original_hash:
                    raise RuntimeError(f"已有备份不同，使用新的 output-dir: {backup}")
                if not backup.exists():
                    shutil.copy2(path, backup)
                temporary = path.with_name(f".close_repair_{uuid.uuid4().hex}.tmp")
                try:
                    shutil.copy2(candidate, temporary)
                    if sha(path) != original_hash:
                        raise RuntimeError(f"正式分区在备份期间变化: {path}")
                    os.replace(temporary, path)
                finally:
                    temporary.unlink(missing_ok=True)
                published.append((path, backup))
                assert sha(path) == sha(candidate)
            report["published"] = True
        except Exception:
            for path, backup in reversed(published):
                temporary = path.with_name(f".close_rollback_{uuid.uuid4().hex}.tmp")
                shutil.copy2(backup, temporary)
                os.replace(temporary, path)
            raise
        finally:
            save_report()
    assert before == {str(p): sha(p) for p in protected if p.exists()}
    report["protected_files_unchanged"] = True
    save_report()
    print(json.dumps({"date": day, "codes": len(computed), "factors": len(frames),
        "snapshot_mismatches": len(comparison["mismatches"]), "published": report["published"],
        "changed_rows": sum(item[3] for item in staged), "report": str(out / "verification.json")}, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main()
