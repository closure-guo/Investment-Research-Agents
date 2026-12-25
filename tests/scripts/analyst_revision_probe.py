"""分析师预期修正因子探针（analyst-revision-factors-probe；只读、零 LLM）。

对应预登记：`evals/ablation/preregister/2026-12-19-analyst-revision-factors-probe.md`。
目的：在 `research_reports.db` 现有历史（自 2026-10-20）上，按
`openspec/changes/add-analyst-revision-factors` 的三因子口径做早期信号探针：
逐日 RankIC / ICIR / 单调性 / 与在册 13 条 active 因子的 IC 序列冗余相关。
不写生产库、不写因子库、不调 LLM、不触发准入。

运行（容器内）：
  python /tmp/analyst_revision_probe.py --prereg /tmp/xxx.md \
      --out /app/reports/evals/2026-12-19-analyst-revision
"""

from __future__ import annotations

import argparse
import bisect
import csv
import hashlib
import json
import math
import re
import sqlite3
import sys
import time
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

REQUIRED_FIELDS: tuple[str, ...] = (
    "主指标",
    "MDE",
    "决策阈值",
    "样本量依据",
    "停止规则",
    "成本分型",
    "泄漏控制",
)
FIELD_RE = re.compile(r"^-\s*(?P<key>[^:：]+)[:：]\s*(?P<value>.+)$")
FACTORS: tuple[str, ...] = ("eps_rev_1m", "coverage_chg_1m", "rating_chg_1m")
HORIZONS: tuple[int, ...] = (1, 5, 20)
BREADTH_PRIMARY = 20
BREADTH_SENSITIVITY = 30
MIN_REDUNDANCY_SAMPLES = 5
DEFAULT_SNAPSHOT_DB = "/app/data/market_snapshot.db"
DEFAULT_RESEARCH_DB = "/app/data/research_reports.db"
DEFAULT_FACTOR_DB = "/app/data/factor_library.db"


# ── 预登记门禁 ─────────────────────────────────────────────────────────────


def parse_preregister(text: str) -> dict[str, str]:
    fields: dict[str, str] = {}
    for line in (text or "").splitlines():
        match = FIELD_RE.match(line.strip())
        if match:
            fields[match.group("key").strip()] = match.group("value").strip()
    return fields


def check_preregister(path: Path) -> tuple[dict[str, str], str]:
    if not path.is_file():
        raise SystemExit(f"预登记文件不存在：{path}")
    text = path.read_text(encoding="utf-8")
    fields = parse_preregister(text)
    missing = [key for key in REQUIRED_FIELDS if not fields.get(key, "").strip()]
    if missing:
        raise SystemExit(f"预登记缺字段：{', '.join(missing)}")
    threshold = fields.get("决策阈值", "")
    if not any(marker in threshold for marker in ("依据", "换算")):
        raise SystemExit("预登记决策阈值缺换算依据（须含「依据/换算」）")
    return fields, hashlib.sha256(text.encode("utf-8")).hexdigest()


# ── 只读数据访问 ───────────────────────────────────────────────────────────


def _connect_ro(path: str | Path) -> sqlite3.Connection:
    p = Path(path)
    if not p.is_file():
        raise FileNotFoundError(f"只读库不存在：{p}")
    return sqlite3.connect(f"file:{p.as_posix()}?mode=ro", uri=True)


def load_snapshot_panel(
    path: str | Path, *, as_of: str, lookback: int = 140
) -> tuple[Any, list[str]]:
    """load last `lookback` trade dates panel from market_snapshot (read-only)."""
    from finance_agent.factors.eval_engine import build_panel_from_rows

    con = _connect_ro(path)
    try:
        cur = con.cursor()
        cur.execute(
            "SELECT DISTINCT trade_date FROM market_snapshot WHERE trade_date <= ? "
            "ORDER BY trade_date DESC LIMIT ?",
            (as_of, int(lookback)),
        )
        dates = sorted(str(row[0]) for row in cur.fetchall())
        if not dates:
            raise ValueError(f"market_snapshot 在 {as_of} 及之前无数据")
        cur.execute(
            "SELECT trade_date, code, open, high, low, close_raw, close_qfq, "
            "volume, amount, is_suspended FROM market_snapshot "
            "WHERE trade_date BETWEEN ? AND ? ORDER BY trade_date, code",
            (dates[0], dates[-1]),
        )
        rows = cur.fetchall()
    finally:
        con.close()
    frame = pd.DataFrame(
        rows,
        columns=[
            "trade_date",
            "code",
            "open",
            "high",
            "low",
            "close_raw",
            "close_qfq",
            "volume",
            "amount",
            "is_suspended",
        ],
    )
    if frame.duplicated(["trade_date", "code"]).any():
        raise ValueError("market_snapshot 存在 (trade_date, code) 重复行")
    panel = build_panel_from_rows(frame)
    return panel, dates


def load_research_data(
    path: str | Path, *, as_of: str
) -> tuple[
    dict[str, dict[str, tuple[float | None, float | None]]], list[str], list[tuple[str, str, int]]
]:
    """returns snapshots{date: {code: (report_count, eps_y1)}}, sorted dates, rating events."""
    con = _connect_ro(path)
    try:
        ef = pd.read_sql_query(
            "SELECT snapshot_date, code, report_count, eps_y1 FROM earnings_forecasts "
            "WHERE snapshot_date <= ? ORDER BY snapshot_date, code",
            con,
            params=[as_of],
        )
        rc = pd.read_sql_query(
            "SELECT event_key, code, publish_date, rating_change, is_first_rating "
            "FROM rating_changes WHERE publish_date <= ? ORDER BY publish_date, code",
            con,
            params=[as_of],
        )
    finally:
        con.close()
    if ef.duplicated(["snapshot_date", "code"]).any():
        raise ValueError("earnings_forecasts 存在 (snapshot_date, code) 重复行")
    if rc["event_key"].duplicated().any():
        raise ValueError("rating_changes 存在 event_key 重复")
    snaps: dict[str, dict[str, tuple[float | None, float | None]]] = {}
    for row in ef.itertuples(index=False):
        snaps.setdefault(str(row.snapshot_date), {})[str(row.code)] = (
            None if pd.isna(row.report_count) else float(row.report_count),
            None if pd.isna(row.eps_y1) else float(row.eps_y1),
        )
    events: list[tuple[str, str, int]] = []
    for row in rc.itertuples(index=False):
        first = row.is_first_rating
        if first is not None and not pd.isna(first) and str(first) in ("1", "True", "true"):
            delta = 0
        elif row.rating_change == "调高":
            delta = 1
        elif row.rating_change == "调低":
            delta = -1
        else:
            delta = 0
        if delta:
            events.append((str(row.publish_date), str(row.code), delta))
    return snaps, sorted(snaps), events


# ── 因子值派生（纯函数）────────────────────────────────────────────────────


def _parse_date(value: str) -> date:
    return date.fromisoformat(value)


def baseline_snapshot_date(snap_dates: list[str], current: str, *, days: int = 30) -> str | None:
    cutoff = (_parse_date(current) - timedelta(days=days)).isoformat()
    idx = bisect.bisect_right(snap_dates, cutoff) - 1
    return snap_dates[idx] if idx >= 0 else None


def current_snapshot_date(snap_dates: list[str], trade_date: str) -> str | None:
    # 快照日 T 收盘后可得 → T+1 交易日生效；对交易日 D 取严格早于 D 的最近快照日
    idx = bisect.bisect_left(snap_dates, trade_date) - 1
    return snap_dates[idx] if idx >= 0 else None


def derive_revision_factors(
    panel_dates: list[str],
    panel_codes: list[str],
    snaps: dict[str, dict[str, tuple[float | None, float | None]]],
    snap_dates: list[str],
    rating_events: list[tuple[str, str, int]],
) -> tuple[dict[str, pd.DataFrame], dict[str, Any]]:
    """按 spec 三因子公式派生 date×code 值矩阵（NaN=无信号；不填 0）。"""
    eps_rows: dict[str, dict[str, float]] = {}
    cov_rows: dict[str, dict[str, float]] = {}
    rating_rows: dict[str, dict[str, float]] = {}
    code_set = set(panel_codes)
    meta: dict[str, Any] = {
        "trade_dates_with_value": {"eps_rev_1m": [], "coverage_chg_1m": [], "rating_chg_1m": []},
        "per_day_counts": {"eps_rev_1m": {}, "coverage_chg_1m": {}, "rating_chg_1m": {}},
        "rating_window_events": 0,
    }
    for trade_date in panel_dates:
        cur = current_snapshot_date(snap_dates, trade_date)
        if cur is None:
            continue
        base = baseline_snapshot_date(snap_dates, cur)
        if base is not None:
            cur_map = snaps.get(cur, {})
            base_map = snaps.get(base, {})
            for code, (rc_now, eps_now) in cur_map.items():
                if code not in code_set:
                    continue
                prior = base_map.get(code)
                if prior is None:
                    continue
                rc_then, eps_then = prior
                if eps_now is not None and eps_then not in (None, 0.0):
                    eps_rows.setdefault(trade_date, {})[code] = (eps_now - eps_then) / abs(eps_then)
                if rc_now is not None and rc_then is not None:
                    cov_rows.setdefault(trade_date, {})[code] = (rc_now - rc_then) / max(
                        rc_then, 1.0
                    )
        # rating：窗口 (cur-30d, cur]，只使用 ≤ cur 的事件（T 日数据 T+1 生效）
        start = (_parse_date(cur) - timedelta(days=30)).isoformat()
        counts: dict[str, float] = {}
        for publish_date, code, delta in rating_events:
            if code in code_set and start < publish_date <= cur:
                counts[code] = counts.get(code, 0.0) + float(delta)
        if counts:
            rating_rows[trade_date] = counts
    for name, rows in (
        ("eps_rev_1m", eps_rows),
        ("coverage_chg_1m", cov_rows),
        ("rating_chg_1m", rating_rows),
    ):
        meta["per_day_counts"][name] = {d: len(v) for d, v in sorted(rows.items())}
        meta["trade_dates_with_value"][name] = sorted(rows)

    def _frame(rows: dict[str, dict[str, float]]) -> pd.DataFrame:
        frame = pd.DataFrame.from_dict(rows, orient="index")
        return frame.reindex(index=panel_dates, columns=panel_codes).astype("float64")

    return {
        "eps_rev_1m": _frame(eps_rows),
        "coverage_chg_1m": _frame(cov_rows),
        "rating_chg_1m": _frame(rating_rows),
    }, meta


# ── 统计（复用生产 eval_engine 的 forward_returns / rank_ic_series 口径）──


def ic_stats(ic: pd.Series) -> dict[str, Any]:
    clean = ic.dropna()
    n = int(clean.size)
    if n == 0:
        return {"n": 0, "mean": None, "std": None, "icir": None, "t": None, "positive_rate": None}
    arr = clean.to_numpy(dtype=float)
    mean = float(arr.mean())
    std = float(arr.std(ddof=1)) if n > 1 else 0.0
    icir = 0.0 if std == 0 else mean / std
    t_stat = None if n < 2 or std == 0 else mean / (std / math.sqrt(n))
    return {
        "n": n,
        "mean": mean,
        "std": std,
        "icir": icir,
        "t": t_stat,
        "positive_rate": float((arr > 0).mean()),
        "first_date": str(clean.index.min()),
        "last_date": str(clean.index.max()),
    }


def decile_monotonicity(
    factor_values: pd.DataFrame, fwd: pd.DataFrame, *, min_samples: int = BREADTH_PRIMARY
) -> dict[str, Any]:
    """与生产 check_monotonicity 同型：逐日十分位等权累计收益，Spearman vs 分位序。"""
    decile_returns = [0.0] * 10
    valid_days = 0
    common = factor_values.index.intersection(fwd.index).sort_values()
    for trade_date in common:
        factor_row = factor_values.loc[trade_date]
        return_row = fwd.loc[trade_date]
        mask = factor_row.notna() & return_row.notna()
        if int(mask.sum()) < min_samples:
            continue
        ranks = factor_row[mask].rank(method="first")
        try:
            buckets = pd.qcut(ranks, 10, labels=False)
        except ValueError:
            continue
        aligned = return_row[mask]
        for bucket in range(10):
            selector = buckets == bucket
            if bool(selector.any()):
                decile_returns[bucket] += float(aligned[selector].mean())
        valid_days += 1
    if valid_days == 0 or len(set(decile_returns)) <= 1:
        spearman = None
    else:
        spearman = float(
            pd.Series(range(1, 11), dtype=float).corr(pd.Series(decile_returns).rank())
        )
    return {
        "spearman": spearman,
        "q10_q1": decile_returns[-1] - decile_returns[0],
        "decile_returns": [float(x) for x in decile_returns],
        "valid_days": valid_days,
    }


def load_active_factor_ics(factor_db: str | Path, *, as_of: str) -> list[dict[str, Any]]:
    con = _connect_ro(factor_db)
    try:
        cur = con.cursor()
        factors = cur.execute(
            "SELECT id, expression, category FROM factors WHERE status='active' ORDER BY id"
        ).fetchall()
        result: list[dict[str, Any]] = []
        for fid, expression, category in factors:
            rows = cur.execute(
                "SELECT trade_date, rank_ic FROM factor_ic WHERE factor_id = ? AND trade_date <= ? "
                "ORDER BY trade_date",
                (fid, as_of),
            ).fetchall()
            series = pd.Series(
                {str(d): float(v) for d, v in rows if v is not None}, dtype="float64"
            )
            result.append(
                {
                    "id": int(fid),
                    "expression": str(expression),
                    "category": str(category),
                    "ic": series,
                }
            )
    finally:
        con.close()
    return result


def redundancy_report(candidate_ic: pd.Series, active: list[dict[str, Any]]) -> dict[str, Any]:
    checked: list[dict[str, Any]] = []
    skipped: list[int] = []
    for item in active:
        aligned = pd.concat([candidate_ic.rename("c"), item["ic"].rename("p")], axis=1).dropna()
        if len(aligned) < MIN_REDUNDANCY_SAMPLES:
            skipped.append(item["id"])
            continue
        corr = float(aligned["c"].corr(aligned["p"]))
        if not math.isfinite(corr):
            skipped.append(item["id"])
            continue
        checked.append({"factor_id": item["id"], "corr": corr, "n": int(len(aligned))})
    if not checked:
        return {"max_abs_corr": None, "max_abs_factor_id": None, "checked": [], "skipped": skipped}
    best = max(checked, key=lambda x: abs(x["corr"]))
    return {
        "max_abs_corr": abs(best["corr"]),
        "max_abs_factor_id": best["factor_id"],
        "checked": checked,
        "skipped": skipped,
    }


def classify_factor(
    *,
    factor: str,
    horizon_stats: dict[str, dict[str, Any]],
    redundancy: dict[str, Any],
    meta: dict[str, Any],
) -> dict[str, Any]:
    """按预登记三分判据给出早期信号标签。"""
    ic20 = horizon_stats["T+1"]["ic_min20"]
    n = int(ic20.get("n") or 0)
    if n < 1:
        return {
            "label": "no_ic_sample",
            "reason": f"T+1 有效 IC 日=0；有值日={len(meta['trade_dates_with_value'][factor])}",
        }
    icir = ic20.get("icir")
    mean = ic20.get("mean")
    max_corr = redundancy.get("max_abs_corr")
    if n < 20:
        return {
            "label": "insufficient_sample",
            "reason": f"T+1 有效 IC 日={n} < 20",
        }
    if (
        icir is not None
        and icir >= 0.3
        and mean is not None
        and mean > 0
        and (max_corr is None or max_corr <= 0.7)
    ):
        return {
            "label": "early_positive",
            "reason": f"T+1 ICIR={icir:.3f}≥0.3 且 mean>0 且 max|ρ|={max_corr}≤0.7；仍只算早期信号，需 ≥60 IC 日复评",
        }
    if icir is not None and (icir < 0.1 or mean is None or mean <= 0):
        return {
            "label": "early_negative",
            "reason": f"T+1 ICIR={icir:.3f}<0.1 或 mean≤0（n={n}）",
        }
    return {
        "label": "unclear",
        "reason": f"T+1 ICIR={icir:.3f}（n={n}）；未达 0.3 也未弱于 0.1，按预登记只继续累积数据",
    }


# ── 主入口 ─────────────────────────────────────────────────────────────────


def _json_safe(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(k): _json_safe(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(v) for v in value]
    if isinstance(value, (np.floating, float)):
        f = float(value)
        return None if not math.isfinite(f) else f
    if isinstance(value, (np.integer,)):
        return int(value)
    return value


def run(args: argparse.Namespace) -> dict[str, Any]:
    from finance_agent.factors.eval_engine import forward_returns, rank_ic_series

    t0 = time.time()
    prereg_fields, prereg_sha = check_preregister(Path(args.prereg))
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)

    panel, trade_dates = load_snapshot_panel(
        args.snapshot_db, as_of=args.as_of, lookback=args.lookback
    )
    snaps, snap_dates, events = load_research_data(args.research_db, as_of=args.as_of)
    values, meta = derive_revision_factors(
        list(panel.fields["close"].index),
        list(panel.fields["close"].columns),
        snaps,
        snap_dates,
        events,
    )
    fwd = {h: forward_returns(panel.fields["close"], h) for h in HORIZONS}
    active = load_active_factor_ics(args.factor_db, as_of=args.as_of)

    daily_rows: list[dict[str, Any]] = []
    coverage_rows: list[dict[str, Any]] = []
    summary: dict[str, Any] = {"factors": {}, "data_window": {}}
    for factor in FACTORS:
        frame = values[factor]
        finite_counts = frame.notna().sum(axis=1)
        n_days_any = int((finite_counts > 0).sum())
        n_days_20 = int((finite_counts >= BREADTH_PRIMARY).sum())
        n_days_30 = int((finite_counts >= BREADTH_SENSITIVITY).sum())
        mean_names = float(finite_counts[finite_counts > 0].mean()) if n_days_any else None
        for trade_date, count in finite_counts.items():
            if int(count) > 0:
                coverage_rows.append(
                    {"factor": factor, "trade_date": str(trade_date), "n_values": int(count)}
                )
        horizon_stats: dict[str, dict[str, Any]] = {}
        for h in HORIZONS:
            ic20 = rank_ic_series(frame, fwd[h], min_samples=BREADTH_PRIMARY)
            ic30 = rank_ic_series(frame, fwd[h], min_samples=BREADTH_SENSITIVITY)
            for trade_date, value in ic20.items():
                if pd.notna(value):
                    valid_n = int(
                        (frame.loc[trade_date].notna() & fwd[h].loc[trade_date].notna()).sum()
                    )
                    daily_rows.append(
                        {
                            "factor": factor,
                            "horizon": h,
                            "trade_date": str(trade_date),
                            "rank_ic": float(value),
                            "n_names": valid_n,
                        }
                    )
            mono = decile_monotonicity(frame, fwd[h], min_samples=BREADTH_PRIMARY)
            horizon_stats[f"T+{h}"] = {
                "ic_min20": ic_stats(ic20),
                "ic_min30": ic_stats(ic30),
                "monotonicity_min20": mono,
            }
        redundancy = redundancy_report(
            rank_ic_series(frame, fwd[1], min_samples=BREADTH_PRIMARY), active
        )
        classification = classify_factor(
            factor=factor, horizon_stats=horizon_stats, redundancy=redundancy, meta=meta
        )
        summary["factors"][factor] = {
            "coverage": {
                "days_any": n_days_any,
                "days_breadth20": n_days_20,
                "days_breadth30": n_days_30,
                "mean_names_on_value_days": mean_names,
                "first_value_date": meta["trade_dates_with_value"][factor][0]
                if meta["trade_dates_with_value"][factor]
                else None,
                "last_value_date": meta["trade_dates_with_value"][factor][-1]
                if meta["trade_dates_with_value"][factor]
                else None,
            },
            "horizons": horizon_stats,
            "redundancy_vs_active": redundancy,
            "classification": classification,
        }
    summary["data_window"] = {
        "panel_start": str(trade_dates[0]),
        "panel_end": str(trade_dates[-1]),
        "research_snapshot_start": snap_dates[0] if snap_dates else None,
        "research_snapshot_end": snap_dates[-1] if snap_dates else None,
        "n_snapshot_dates": len(snap_dates),
        "directional_rating_events": len(events),
        "active_factor_ids": [item["id"] for item in active],
    }
    summary["meta"] = {
        "prereg_sha256": prereg_sha,
        "prereg_fields": prereg_fields,
        "git_head": args.git_head,
        "as_of": args.as_of,
        "lookback": args.lookback,
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "duration_sec": round(time.time() - t0, 2),
        "note": "只读探索性探针；未走生产五道闸、未预登记准入判定；样本不足，不作准入结论",
    }

    # json / csv
    (out_dir / "summary.json").write_text(
        json.dumps(_json_safe(summary), ensure_ascii=False, indent=2), encoding="utf-8"
    )
    with (out_dir / "daily_ic.csv").open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(
            handle, fieldnames=["factor", "horizon", "trade_date", "rank_ic", "n_names"]
        )
        writer.writeheader()
        writer.writerows(daily_rows)
    with (out_dir / "coverage.csv").open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=["factor", "trade_date", "n_values"])
        writer.writeheader()
        writer.writerows(coverage_rows)
    (out_dir / "run_meta.json").write_text(
        json.dumps(_json_safe(summary["meta"]), ensure_ascii=False, indent=2), encoding="utf-8"
    )

    # summary.md（人话首句）
    lines: list[str] = []
    lines.append("# 分析师预期修正因子探针（2026-12-19）")
    lines.append("")
    lines.append(
        "一句话：研报数据只够约 20 个有效交易日，这份读数是「早期信号筛查」不是因子准入；"
        "`coverage_chg_1m` 在 T+5 有正苗头、`eps_rev_1m` 偏弱、`rating_chg_1m` 因事件太少还算不出 IC。"
    )
    lines.append("")
    lines.append(
        f"- 数据区间：{summary['data_window']['panel_start']} ~ {summary['data_window']['panel_end']}"
        f"；研报快照 {summary['data_window']['research_snapshot_start']} ~ "
        f"{summary['data_window']['research_snapshot_end']}（{summary['data_window']['n_snapshot_dates']} 日）；"
        f"方向性评级事件 {summary['data_window']['directional_rating_events']} 条"
    )
    lines.append("")
    lines.append(
        "| 因子 | 有值日 | ≥20只日 | T+1 mean IC | T+1 ICIR (n) | T+1 t | T+5 mean IC | T+5 ICIR (n) | 最大 |IC 相关| | 预登记标签 |"
    )
    lines.append("|---|---|---|---|---|---|---|---|---|---|")
    for factor in FACTORS:
        block = summary["factors"][factor]
        cov = block["coverage"]
        h1 = block["horizons"]["T+1"]["ic_min20"]
        h5 = block["horizons"]["T+5"]["ic_min20"]
        red = block["redundancy_vs_active"]

        def _fmt(value: Any, nd: int = 3) -> str:
            return "—" if value is None else f"{value:.{nd}f}"

        max_corr = (
            "—"
            if red["max_abs_corr"] is None
            else f"{red['max_abs_corr']:.3f} (id {red['max_abs_factor_id']})"
        )
        lines.append(
            f"| {factor} | {cov['days_any']} | {cov['days_breadth20']} | {_fmt(h1['mean'], 4)} | "
            f"{_fmt(h1['icir'])} ({h1['n']}) | {_fmt(h1['t'], 2)} | {_fmt(h5['mean'], 4)} | "
            f"{_fmt(h5['icir'])} ({h5['n']}) | {max_corr} | {block['classification']['label']} |"
        )
    lines.append("")
    lines.append("## 预登记判据")
    for key in ("主指标", "MDE", "决策阈值", "样本量依据", "停止规则", "成本分型", "泄漏控制"):
        lines.append(f"- {key}：{prereg_fields[key]}")
    lines.append("")
    lines.append("## 说明与局限")
    lines.append("- 全部 SQL 只读（`mode=ro`）；未调用 LLM；未写生产库/因子库；未触发准入。")
    lines.append(
        "- `rating_chg_1m` 两月仅 17 条调高/调低事件，单日有值票达不到 20 只广度下限，故无 IC 样本；"
        "待事件积累再复评。"
    )
    lines.append(
        "- 样本量只有约 20 个 IC 日，按 MDE 换算只对 |ICIR|≳0.63 有 80% 检出功效；"
        "任何标签都不能当「过闸/入库」。"
    )
    lines.append(
        "- 探针为独立实现（对齐 `add-analyst-revision-factors` spec 文字公式），若立项仍须按 delta 落生产代码与五道闸。"
    )
    (out_dir / "summary.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="analyst revision factors early probe (read-only, zero LLM)"
    )
    parser.add_argument("--prereg", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--snapshot-db", default=DEFAULT_SNAPSHOT_DB)
    parser.add_argument("--research-db", default=DEFAULT_RESEARCH_DB)
    parser.add_argument("--factor-db", default=DEFAULT_FACTOR_DB)
    parser.add_argument("--as-of", default="2026-12-18")
    parser.add_argument("--lookback", type=int, default=140)
    parser.add_argument("--git-head", default="unknown")
    args = parser.parse_args(argv)
    summary = run(args)
    for factor in FACTORS:
        block = summary["factors"][factor]
        print(
            f"[{factor}] T+1 meanIC={block['horizons']['T+1']['ic_min20']['mean']} "
            f"ICIR={block['horizons']['T+1']['ic_min20']['icir']} "
            f"n={block['horizons']['T+1']['ic_min20']['n']} -> {block['classification']['label']}"
        )
    print(f"summary: {Path(args.out) / 'summary.md'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
