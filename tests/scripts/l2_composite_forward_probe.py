"""L2 综合分前向排序测量（Step 0；只读、零 LLM）。

目的：回答「当前 13 条 active 因子按生产 L2 口径合成的综合分，到底会不会给未来收益排序」。

as-if-live 重建（贴近生产 pipeline，但 IC/权重在面板上重算）：
- 池：因子库副本里的 13 条 active；
- 每日权重：该因子截至 t-1 的近 60 条有效 RankIC（t-1 的 IC 只用到 close[t]，决策时已知）：
  方向=IC 均值符号；幅度=样本 ≥30 用 |IC 均值|，否则等幅 1.0；|均值|<1e-12 → 0；
  样本 <10 → 该因子不参与；权重 = 方向×幅度 / Σ幅度（ranker.factor_weights 口径）；
- 每日 z 分：L1 近似候选集上的截面 z（ddof=1；因子值 NaN → 0；±inf 按缺失；有效 <2 或 std=0 → 全 0）；
- 综合分 = Σ w_i z_i；Top-100 = 综合分降序、代码升序。

L1 近似（生产 filters.py 的可得子集）：上市交易天数 ≥60（用面板内非空 close 的累计交易日近似）
+ 近 20 日日均成交额 ≥5000 万。未应用：ST / 停牌 / 一字板（面板未暴露状态位）。
前向收益：close（前复权）T+1/T+5/T+20，t 收盘入场（= 因子 IC 口径；非结算口径）。

输出：$OUT 下 summary.json + summary.md。
用法（容器内）：docker compose exec -T backend sh -c 'python - /app/reports/evals/2026-12-08-l2-composite-forward' < tests/scripts/l2_composite_forward_probe.py
"""

from __future__ import annotations

import json
import math
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd

SNAP = Path("/tmp/factor_refinement_pilot/market_snapshot.db")  # noqa: S108 -- 只读冻结副本约定路径
LIB = Path("/tmp/factor_refinement_pilot/factor_library.db")  # noqa: S108 -- 只读冻结副本约定路径
OUT = (
    Path(sys.argv[1])
    if len(sys.argv) > 1
    else Path("/app/reports/evals/2026-12-08-l2-composite-forward")
)
MIN_IC_SAMPLES = 10
PROPORTIONAL_SAMPLES = 30
MIN_TRADING_DAYS = 60
MIN_AVG_AMOUNT_20D = 50_000_000.0
IC_WINDOW = 60
TOP_N = 100
SEED = 20261208


def _rank(series: pd.Series) -> pd.Series:
    return series.rank(method="average")


def _spearman(left: pd.Series, right: pd.Series, *, min_n: int = 30) -> float:
    aligned = pd.concat([left.rename("l"), right.rename("r")], axis=1).dropna()
    if len(aligned) < min_n:
        return float("nan")
    return float(_rank(aligned["l"]).corr(_rank(aligned["r"])))


def _tstat(values: list[float]) -> float:
    clean = [v for v in values if math.isfinite(v)]
    if len(clean) < 2:
        return float("nan")
    arr = np.asarray(clean, dtype=float)
    std = float(arr.std(ddof=1))
    if std == 0:
        return float("nan")
    return float(arr.mean() / (std / math.sqrt(len(arr))))


def main() -> None:
    from finance_agent.factors.dsl import parse
    from finance_agent.factors.eval_engine import evaluate, forward_returns, rank_ic_series
    from finance_agent.factors.library import list_active_factors
    from finance_agent.factors.monthly import _panel_from_snapshot

    t0 = time.time()
    panel = _panel_from_snapshot(SNAP)
    close = panel.fields["close"]
    dates = list(close.index)
    codes = list(close.columns)
    fwd = {h: forward_returns(close, h) for h in (1, 5, 20)}
    print(f"[panel] {close.shape} {dates[0]}..{dates[-1]} {time.time() - t0:.1f}s", flush=True)

    pool = list(list_active_factors(db_path=LIB))
    print(f"[pool] n={len(pool)} ids={[int(r['id']) for r in pool]}", flush=True)

    # 因子值 + 日 IC（权重用）
    values: dict[int, pd.DataFrame] = {}
    ic1: dict[int, pd.Series] = {}
    for row in pool:
        fid = int(row["id"])
        frame = evaluate(parse(str(row["expression"])), panel)
        values[fid] = frame.replace([np.inf, -np.inf], np.nan)
        ic1[fid] = rank_ic_series(frame, fwd[1])
    print(f"[factors] evaluated + IC in {time.time() - t0:.1f}s", flush=True)

    # L1 近似
    listed_tr = close.notna().cumsum()
    amt20 = panel.fields["amount"].rolling(20, min_periods=20).mean()
    l1 = (listed_tr >= MIN_TRADING_DAYS) & (amt20 >= MIN_AVG_AMOUNT_20D) & close.notna()
    print(f"[L1] avg codes/day={float(l1.sum(axis=1).mean()):.0f}", flush=True)

    # 逐因子截面 z（在 L1 集上；NaN→0；有效<2 或 std=0 → 0）
    zframes: dict[int, pd.DataFrame] = {}
    for fid, frame in values.items():
        masked = frame.where(l1)
        valid = masked.notna().sum(axis=1)
        mu = masked.mean(axis=1)
        sd = masked.std(axis=1, ddof=1)
        z = masked.sub(mu, axis=0).div(sd.where((sd > 0) & (valid >= 2)), axis=0)
        zframes[fid] = z.fillna(0.0).astype("float32")
    print(f"[z] built in {time.time() - t0:.1f}s", flush=True)

    rng_master = np.random.default_rng(SEED)
    daily: list[dict] = []
    weight_sums: dict[int, float] = {int(r["id"]): 0.0 for r in pool}
    for t in range(IC_WINDOW, len(dates)):
        day = dates[t]
        weights: dict[int, float] = {}
        magnitudes: dict[int, float] = {}
        for row in pool:
            fid = int(row["id"])
            window = ic1[fid].iloc[max(0, t - IC_WINDOW) : t].dropna()
            n = int(window.size)
            if n < MIN_IC_SAMPLES:
                continue
            mean = float(window.mean())
            if abs(mean) < 1e-12:
                continue
            sign = 1.0 if mean > 0 else -1.0
            magnitude = abs(mean) if n >= PROPORTIONAL_SAMPLES else 1.0
            weights[fid] = sign
            magnitudes[fid] = magnitude
        total = float(sum(magnitudes.values()))
        if total < 1e-12 or not weights:
            continue
        w = {fid: weights[fid] * magnitudes[fid] / total for fid in weights}
        for fid, value in w.items():
            weight_sums[fid] += abs(value)

        comp = pd.Series(0.0, index=codes, dtype="float64")
        for fid, value in w.items():
            comp = comp + float(value) * zframes[fid].loc[day]
        comp = comp.where(l1.loc[day]).replace([np.inf, -np.inf], np.nan).dropna()
        if comp.size < 200:
            continue

        ordered = sorted(comp.items(), key=lambda kv: (-kv[1], kv[0]))
        top = [code for code, _ in ordered[:TOP_N]]
        bottom = [code for code, _ in ordered[-TOP_N:]]
        universe = list(comp.index)
        rng = np.random.default_rng([SEED, t])
        random100 = list(rng.choice(universe, size=min(TOP_N, len(universe)), replace=False))

        record: dict = {
            "date": str(day),
            "n_codes": int(comp.size),
            "weights": {str(k): round(v, 4) for k, v in w.items()},
        }
        for h in (1, 5, 20):
            f = fwd[h].loc[day]
            top_mean = float(f[top].mean())
            uni_mean = float(f[universe].mean())
            rand_mean = float(f[random100].mean())
            bottom_mean = float(f[bottom].mean())
            record[f"h{h}"] = {
                "top": top_mean,
                "uni": uni_mean,
                "rand": rand_mean,
                "bottom": bottom_mean,
                "top_minus_uni": top_mean - uni_mean,
                "top_minus_rand": top_mean - rand_mean,
                "top_minus_bottom": top_mean - bottom_mean,
                "ic": _spearman(comp, f.reindex(comp.index)),
            }
        # 十分位（h=1/5/20 各取一次）
        for h in (1, 5, 20):
            f = fwd[h].loc[day].reindex(universe)
            try:
                buckets = pd.qcut(comp, 10, labels=False, duplicates="drop")
            except ValueError:
                buckets = None
            if buckets is not None and buckets.nunique() >= 5:
                means = f.groupby(buckets).mean()
                record[f"decile_h{h}"] = {str(int(k)): float(v) for k, v in means.items()}
        daily.append(record)

    print(f"[daily] valid days={len(daily)} {time.time() - t0:.1f}s", flush=True)

    def agg(key: str, sub: str | None = None) -> dict:
        if sub:
            vals = [d[key][sub] for d in daily if key in d and math.isfinite(d[key][sub])]
        else:
            vals = [d[key] for d in daily if key in d and math.isfinite(d[key])]
        arr = np.asarray(vals, dtype=float)
        return {
            "n": int(arr.size),
            "mean": float(arr.mean()) if arr.size else float("nan"),
            "t": _tstat(vals),
            "win_rate": float((arr > 0).mean()) if arr.size else float("nan"),
        }

    summary: dict = {"n_days": len(daily), "top_n": TOP_N, "seed": SEED, "horizons": {}}
    for h in (1, 5, 20):
        ic_series = [d[f"h{h}"]["ic"] for d in daily if math.isfinite(d[f"h{h}"]["ic"])]
        ic_mean = float(np.mean(ic_series)) if ic_series else float("nan")
        ic_std = float(np.std(ic_series, ddof=1)) if len(ic_series) > 1 else float("nan")
        summary["horizons"][f"T+{h}"] = {
            "composite_ic": {
                "mean": ic_mean,
                "icir": ic_mean / ic_std if ic_std else float("nan"),
                "t": _tstat(ic_series),
                "n": len(ic_series),
            },
            "top_minus_uni": agg(f"h{h}", "top_minus_uni"),
            "top_minus_rand": agg(f"h{h}", "top_minus_rand"),
            "top_minus_bottom": agg(f"h{h}", "top_minus_bottom"),
            "top": agg(f"h{h}", "top"),
            "uni": agg(f"h{h}", "uni"),
        }
        deciles = {}
        for d in daily:
            for k, v in d.get(f"decile_h{h}", {}).items():
                if math.isfinite(v):
                    deciles.setdefault(k, []).append(v)
        if deciles:
            means = {k: float(np.mean(v)) for k, v in deciles.items() if v}
            idx = sorted(means, key=int)
            if len(idx) >= 5:
                mono = _spearman(
                    pd.Series([means[k] for k in idx]),
                    pd.Series(list(range(len(idx)))),
                    min_n=8,
                )
                summary["horizons"][f"T+{h}"]["deciles"] = {k: round(means[k], 6) for k in idx}
                summary["horizons"][f"T+{h}"]["decile_monotonicity"] = mono

    # 前后半段（按有效日序切）
    mid = len(daily) // 2
    for label, subset in (("first_half", daily[:mid]), ("second_half", daily[mid:])):
        block = {}
        for h in (1, 20):
            vals = [
                d[f"h{h}"]["top_minus_uni"]
                for d in subset
                if math.isfinite(d[f"h{h}"]["top_minus_uni"])
            ]
            ics = [d[f"h{h}"]["ic"] for d in subset if math.isfinite(d[f"h{h}"]["ic"])]
            block[f"T+{h}"] = {
                "top_minus_uni_mean": float(np.mean(vals)) if vals else float("nan"),
                "composite_ic_mean": float(np.mean(ics)) if ics else float("nan"),
                "n": len(subset),
            }
        summary[label] = block

    summary["weights_mean_abs"] = {
        str(fid): round(weight_sums[fid] / max(len(daily), 1), 4) for fid in weight_sums
    }
    summary["caveats"] = [
        "L1 approximated: trading days>=60 (panel-derived) + 20d avg amount>=50M; ST/suspended/limit-locked not applied",
        "weights recomputed on the panel (as-if-live, last 60 valid ICs before t); production reads stored 60 IC records",
        "survivorship: codes without forward returns drop out; no costs; T+1 close entry (factor-IC caliber, not settlement caliber)",
        "selection contamination: the 13 active factors were admitted using 500-day panels that overlap this evaluation window -> this is an IN-SAMPLE sorting read, not out-of-sample evidence",
    ]
    summary["elapsed_s"] = round(time.time() - t0, 1)

    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    h1 = summary["horizons"]["T+1"]
    lines = [
        "# L2 综合分前向排序读数（2026-12-08）",
        "",
        f"一句话：用当前 13 条 active 按生产 L2 口径 as-if-live 合成，{len(daily)} 个交易日里，"
        f"Top-100 相对全市场 T+1 日均超额 {h1['top_minus_uni']['mean'] * 100:+.3f}%（t={h1['top_minus_uni']['t']:.2f}）、"
        f"相对同日随机 100 只 {h1['top_minus_rand']['mean'] * 100:+.3f}%（t={h1['top_minus_rand']['t']:.2f}）；"
        f"综合分 RankIC {h1['composite_ic']['mean']:.4f}（t={h1['composite_ic']['t']:.2f}）。",
        "",
        "| 口径 | 数值 |",
        "|---|---|",
        f"| 有效交易日 | {summary['n_days']} |",
        "| 池 | 13 条 active |",
        "| 前向口径 | T+1 / T+5 / T+20，t 收盘入场，等权均值 |",
        "",
        "## 分 horizon",
        "",
        "| horizon | 综合分 RankIC（t） | Top−全市场（t） | Top−随机100（t） | Top−底部100（t） | 十分位单调性 |",
        "|---|---|---|---|---|---|",
    ]
    for h in (1, 5, 20):
        block = summary["horizons"][f"T+{h}"]
        lines.append(
            f"| T+{h} | {block['composite_ic']['mean']:.4f}（t={block['composite_ic']['t']:.2f}） | "
            f"{block['top_minus_uni']['mean'] * 100:+.3f}%（t={block['top_minus_uni']['t']:.2f}） | "
            f"{block['top_minus_rand']['mean'] * 100:+.3f}%（t={block['top_minus_rand']['t']:.2f}） | "
            f"{block['top_minus_bottom']['mean'] * 100:+.3f}%（t={block['top_minus_bottom']['t']:.2f}） | "
            f"{block.get('decile_monotonicity', float('nan')):.2f} |"
        )
    lines += [
        "",
        "## 前后半段",
        "",
        f"- 前半：T+1 Top−全市场 {summary['first_half']['T+1']['top_minus_uni_mean'] * 100:+.3f}%、"
        f"T+20 {summary['first_half']['T+20']['top_minus_uni_mean'] * 100:+.3f}%",
        f"- 后半：T+1 Top−全市场 {summary['second_half']['T+1']['top_minus_uni_mean'] * 100:+.3f}%、"
        f"T+20 {summary['second_half']['T+20']['top_minus_uni_mean'] * 100:+.3f}%",
        "",
        "## 局限（读前必读）",
        "",
        "- L1 为近似：上市交易日 ≥60（面板派生）+ 20 日均成交额 ≥5000 万；ST/停牌/一字板未剔除。",
        "- 权重为 as-if-live 重算（t 前 60 条有效 IC），生产读库内最近 60 条 IC；口径同源但数值可能有差。",
        "- 存在幸存者偏差（无前向收益的代码会掉出）；未计交易成本；T+1 收盘入场为因子 IC 口径，非结算口径。",
        "- **选择偏差（最重要）**：13 条 active 当初就是用与本次评估窗重叠的 500 日面板选出来的 → 这是 in-sample 排序，不等于样本外有效；样本外证据只能靠前向记账或 as-of 重选。",
        "",
        f"（耗时 {summary['elapsed_s']}s；明细 `summary.json`。）",
    ]
    (OUT / "summary.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(json.dumps({"out": str(OUT), "n_days": len(daily)}, ensure_ascii=False))


if __name__ == "__main__":
    main()
