from __future__ import annotations

import argparse
import json
from pathlib import Path
import random
import joblib
import numpy as np
import pandas as pd

from .config import SIGNAL_COLUMNS, BanditConstraints
from .config import INITIAL_CASH, COMMISSION_RATE, SLIPPAGE_RATE
from .data import OUTPUT_ROOT, build_dataset
from .linucb import LinUCBPolicy


SEEDS = (42, 123, 2024, 3407, 8888)


def _context(row: pd.Series, current_weight: float, drawdown: float) -> np.ndarray:
    values = [float(row[c]) for c in SIGNAL_COLUMNS]
    values.extend([float(row["current_return_1d"]), current_weight, drawdown])
    return np.asarray(values, dtype=float)


def _dates(frame: pd.DataFrame) -> list[pd.Timestamp]:
    return sorted(pd.to_datetime(frame["time"]).dt.floor("D").unique())


def run_seed(frame: pd.DataFrame, seed: int, train_end: str, test_start: str) -> dict[str, object]:
    random.seed(seed)
    np.random.seed(seed)
    policy = LinUCBPolicy(seed=seed)
    constraints = BanditConstraints()
    train_end_dt = pd.Timestamp(train_end)
    test_start_dt = pd.Timestamp(test_start)
    weights = {code: 0.0 for code in sorted(frame["htsc_code"].unique())}
    nav = 1.0
    peak = nav
    records: list[dict[str, float | str]] = []
    trade_records: list[dict[str, float | str]] = []
    for date, day in frame.groupby("time", sort=True):
        date = pd.Timestamp(date)
        if date >= test_start_dt:
            phase = "test"
        elif date > train_end_dt:
            phase = "validation"
        else:
            phase = "train"
        indexed_day = day.set_index("htsc_code")
        codes = list(indexed_day.index)
        current = np.array([weights[code] for code in codes], dtype=float)
        contexts = {
            code: _context(row, weights[code], 1.0 - nav / peak)
            for code, row in indexed_day.iterrows()
        }
        raw_deltas = {
            code: policy.select_delta(code, contexts[code], explore=(phase == "train"))
            for code in codes
        }
        # 组合级横截面分配：用最佳动作相对“持有动作”的价值排序，
        # 让高价值板块获得目标仓位、低价值板块释放仓位，避免测试期固化为静态持仓。
        gains = {
            code: max(policy.action_scores(code, contexts[code]).values())
            - policy.action_scores(code, contexts[code]).get(0.0, 0.0)
            for code in codes
        }
        rank_order = sorted(codes, key=lambda code: gains[code], reverse=True)
        desired = np.array([max(0.0, current[i] + raw_deltas[code]) for i, code in enumerate(codes)], dtype=float)
        for code in rank_order[:18]:
            i = codes.index(code)
            desired[i] = max(desired[i], constraints.max_single_weight)
        for code in rank_order[18:]:
            i = codes.index(code)
            # 候选集之外的已有持仓逐步释放，给横截面轮动和新信号留出资金。
            desired[i] = min(desired[i], max(0.0, current[i] - 0.025))
        from .portfolio import project_target_weights
        target = project_target_weights(current, desired, constraints, first_day=(not records), drawdown=1.0 - nav / peak)
        returns = day["next_close_return"].to_numpy(dtype=float)
        delta = target - current
        turnover = float(np.abs(delta).sum())
        reward = float(np.dot(target, returns) - COMMISSION_RATE * turnover)
        portfolio_before = nav
        cash_before = max(0.0, 1.0 - float(current.sum())) * portfolio_before
        traded_value = turnover * portfolio_before
        cash_after = max(0.0, 1.0 - float(target.sum())) * portfolio_before
        for (code, row), old, new in zip(indexed_day.iterrows(), current, target):
            price = float(row.get("close", 1.0))
            if price <= 0 or not np.isfinite(price):
                raise ValueError(f"{code} {date.date()} 收盘价无效")
            delta_weight = float(new - old)
            trade_value = abs(delta_weight) * portfolio_before
            quantity = trade_value / price if price > 0 else 0.0
            trade_records.append({
                "time": date.strftime("%Y-%m-%d"), "phase": phase, "htsc_code": code,
                "current_weight": float(old), "target_weight": float(new),
                "weight_delta": delta_weight, "action": "buy" if delta_weight > 1e-12 else ("sell" if delta_weight < -1e-12 else "hold"),
                "buy_quantity": quantity if delta_weight > 1e-12 else 0.0,
                "sell_quantity": quantity if delta_weight < -1e-12 else 0.0,
                "execution_price": price, "trade_value": trade_value,
                "cash_before_ratio": float(1.0 - current.sum()), "cash_after_ratio": float(1.0 - target.sum()),
                "portfolio_value_before": portfolio_before, "portfolio_value_after": portfolio_before * (1.0 + reward),
                "commission": COMMISSION_RATE * trade_value,
            })
        nav *= 1.0 + reward
        peak = max(peak, nav)
        for (code, row), old, new in zip(indexed_day.iterrows(), current, target):
            weights[code] = float(new)
            if phase == "train":
                policy.update(code, _context(row, float(old), 1.0 - (nav / peak)), float(new - old), reward)
        records.append({"time": date.strftime("%Y-%m-%d"), "phase": phase, "nav": nav, "reward": reward, "turnover": turnover})
    return {"seed": seed, "records": records, "trade_records": trade_records, "final_nav": nav, "policy": policy}


def main() -> None:
    parser = argparse.ArgumentParser(description="881板块LinUCB滚动训练（测试期只推理）")
    parser.add_argument("--train-end", default="2022-12-31")
    parser.add_argument("--test-start", default="2024-01-01")
    parser.add_argument("--output-root", type=Path, default=OUTPUT_ROOT)
    args = parser.parse_args()
    frame = build_dataset(output_path=args.output_root / "bandit_dataset.parquet")
    args.output_root.mkdir(parents=True, exist_ok=True)
    summaries = []
    for seed in SEEDS:
        result = run_seed(frame, seed, args.train_end, args.test_start)
        model_path = args.output_root / f"linucb_seed_{seed}.joblib"
        joblib.dump(result["policy"], model_path)
        records = pd.DataFrame(result["records"])
        trade_records = pd.DataFrame(result["trade_records"])
        test_records = records.loc[records["phase"].eq("test")]
        if len(test_records) >= 2 and float(test_records["turnover"].sum()) <= 1e-12:
            raise RuntimeError(f"seed={seed} 测试期总换手为0，拒绝生成无效策略结果")
        records.to_parquet(args.output_root / f"daily_seed_{seed}.parquet", index=False)
        trade_records.to_parquet(args.output_root / f"trade_daily_seed_{seed}.parquet", index=False)
        summaries.append({"seed": seed, "final_nav": result["final_nav"], "model": str(model_path)})
    (args.output_root / "training_summary.json").write_text(json.dumps({"seeds": summaries, "training_or_tuning": True, "initial_cash": INITIAL_CASH, "commission_rate": COMMISSION_RATE, "slippage_rate": SLIPPAGE_RATE, "execution": "T日收盘成交，持有至T+1收盘"}, ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
