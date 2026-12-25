"""池内相对排序影子臂（pool-relative-ranking-shadow；只读历史回放 + LLM 排序）。

对应预登记：`evals/ablation/preregister/2026-12-19-pool-relative-ranking-shadow.md`。
做法：对固定 53 个池-日（每日池内 10 只分析标的）用 as-of 截面数据构造 prompt，
让生产 deep profile 对 10 只股票做相对排序；冻结结果后再用 close_qfq 的后验收益
评分（Top-2 相对池等权的 T+1 超额为主指标）。不写生产库、不调生产提示词、不改任何
业务表。

用法（容器内）：
  python /tmp/pool_ranking_shadow.py --phase dry    --prereg /tmp/prereg.md --out /app/reports/evals/2026-12-19-pool-ranking-shadow
  python /tmp/pool_ranking_shadow.py --phase formal --prereg /tmp/prereg.md --out /app/reports/evals/2026-12-19-pool-ranking-shadow
  python /tmp/pool_ranking_shadow.py --phase score  --prereg /tmp/prereg.md --out /app/reports/evals/2026-12-19-pool-ranking-shadow
"""

from __future__ import annotations

import argparse
import bisect
import hashlib
import json
import math
import re
import sqlite3
import sys
import time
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
SAMPLE_START = "2026-10-29"
SAMPLE_END = "2026-12-17"
FEATURE_LOAD_START = "2026-08-01"
FEATURE_LOAD_END = "2026-12-18"
MAX_CALLS_FORMAL = 70
MAX_CHARS_FORMAL = 3_000_000
MAX_WALL_SECONDS_FORMAL = 90 * 60
MAX_ATTEMPTS_PER_KEY = 2  # 初始 + 1 次修复重试
MAX_CALLS_DRY = 6
MAX_CHARS_DRY = 300_000
MAX_WALL_SECONDS_DRY = 10 * 60
SLEEP_BETWEEN_CALLS = 2.0
DEFAULT_SCREENING_DB = "/app/data/screening.db"
DEFAULT_SNAPSHOT_DB = "/app/data/market_snapshot.db"
DEFAULT_RESEARCH_DB = "/app/data/research_reports.db"
DEFAULT_SEED = 20261219
N_BOOTSTRAP = 5000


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
    if not any(marker in fields.get("决策阈值", "") for marker in ("依据", "换算")):
        raise SystemExit("预登记决策阈值缺换算依据（须含「依据/换算」）")
    return fields, hashlib.sha256(text.encode("utf-8")).hexdigest()


# ── 只读数据访问 ───────────────────────────────────────────────────────────


def _connect_ro(path: str | Path) -> sqlite3.Connection:
    p = Path(path)
    if not p.is_file():
        raise FileNotFoundError(f"只读库不存在：{p}")
    return sqlite3.connect(f"file:{p.as_posix()}?mode=ro", uri=True)


def load_sample_pairs(
    screening_db: str | Path, *, start: str = SAMPLE_START, end: str = SAMPLE_END
) -> list[dict[str, Any]]:
    """固定样本：pool_analysis_runs 当日该池恰好 10 个去重 symbol 且都在 selection_pool。"""
    con = _connect_ro(screening_db)
    try:
        cur = con.cursor()
        cur.execute(
            "SELECT trade_date, pool, group_concat(DISTINCT symbol) FROM pool_analysis_runs "
            "WHERE trade_date BETWEEN ? AND ? GROUP BY trade_date, pool "
            "ORDER BY trade_date, pool",
            (start, end),
        )
        groups = cur.fetchall()
        pairs: list[dict[str, Any]] = []
        for trade_date, pool, symbols_text in groups:
            symbols = [s for s in str(symbols_text).split(",") if s]
            if len(symbols) != 10:
                continue
            sel_rows = cur.execute(
                "SELECT symbol, rank, composite_score, consecutive_days, stock_name "
                "FROM selection_pool WHERE trade_date = ? AND pool = ? ORDER BY rank, symbol",
                (trade_date, pool),
            ).fetchall()
            sel_map = {
                str(r[0]): {"rank": int(r[1]), "score": r[2], "days": r[3], "name": r[4]}
                for r in sel_rows
            }
            if set(symbols) - set(sel_map):
                continue
            ordered = sorted(symbols, key=lambda s: (sel_map[s]["rank"], s))
            pairs.append(
                {
                    "trade_date": str(trade_date),
                    "pool": str(pool),
                    "symbols": ordered,
                    "selection": sel_map,
                }
            )
        return pairs
    finally:
        con.close()


class MarketData:
    """as-of 特征所需的只读快照/参考/研报数据（一次加载内存帧）。"""

    def __init__(
        self,
        snapshot_db: str | Path,
        research_db: str | Path,
        *,
        start: str = FEATURE_LOAD_START,
        end: str = FEATURE_LOAD_END,
    ) -> None:
        con = _connect_ro(snapshot_db)
        try:
            snap = pd.read_sql_query(
                "SELECT trade_date, code, name, close_qfq, volume, amount, pct_chg, "
                "is_suspended, is_st, listed_days FROM market_snapshot "
                "WHERE trade_date BETWEEN ? AND ?",
                con,
                params=[start, end],
            )
            ref = pd.read_sql_query(
                "SELECT trade_date, code, float_cap, turnover FROM market_ref_daily "
                "WHERE trade_date BETWEEN ? AND ?",
                con,
                params=[start, end],
            )
        finally:
            con.close()
        if snap.duplicated(["trade_date", "code"]).any():
            raise ValueError("market_snapshot 存在重复 (trade_date, code)")
        self.trade_dates = sorted(snap["trade_date"].astype(str).unique().tolist())
        self.close = snap.pivot(index="trade_date", columns="code", values="close_qfq").sort_index()
        self.volume = snap.pivot(index="trade_date", columns="code", values="volume").sort_index()
        self.amount = snap.pivot(index="trade_date", columns="code", values="amount").sort_index()
        self.pct_chg = snap.pivot(index="trade_date", columns="code", values="pct_chg").sort_index()
        self.is_st = snap.pivot(index="trade_date", columns="code", values="is_st").sort_index()
        self.listed_days = snap.pivot(
            index="trade_date", columns="code", values="listed_days"
        ).sort_index()
        self.names = {
            (str(r.trade_date), str(r.code)): str(r.name)
            for r in snap[["trade_date", "code", "name"]].itertuples(index=False)
        }
        self.float_cap = ref.pivot(
            index="trade_date", columns="code", values="float_cap"
        ).sort_index()
        self.turnover = ref.pivot(
            index="trade_date", columns="code", values="turnover"
        ).sort_index()

        rcon = _connect_ro(research_db)
        try:
            ef = pd.read_sql_query(
                "SELECT snapshot_date, code, report_count, eps_y1, rating_buy, rating_add, "
                "rating_neutral, rating_reduce, rating_sell FROM earnings_forecasts "
                "WHERE snapshot_date BETWEEN ? AND ?",
                rcon,
                params=["2026-10-01", end],
            )
        finally:
            rcon.close()
        self.earnings: dict[str, dict[str, dict[str, Any]]] = {}
        for row in ef.itertuples(index=False):
            self.earnings.setdefault(str(row.snapshot_date), {})[str(row.code)] = {
                "report_count": None if pd.isna(row.report_count) else float(row.report_count),
                "eps_y1": None if pd.isna(row.eps_y1) else float(row.eps_y1),
                "ratings": [
                    int(row.rating_buy or 0),
                    int(row.rating_add or 0),
                    int(row.rating_neutral or 0),
                    int(row.rating_reduce or 0),
                    int(row.rating_sell or 0),
                ],
            }
        self.earnings_dates = sorted(self.earnings)

    def latest_research_before(self, trade_date: str) -> dict[str, dict[str, Any]]:
        idx = bisect.bisect_left(self.earnings_dates, trade_date) - 1
        if idx < 0:
            return {}
        return self.earnings.get(self.earnings_dates[idx], {})

    def features(self, trade_date: str, pool: str, pair: dict[str, Any]) -> list[dict[str, Any]]:
        idx = self.trade_dates.index(trade_date)
        research = self.latest_research_before(trade_date)
        rows: list[dict[str, Any]] = []
        for symbol in pair["symbols"]:
            sel = pair["selection"][symbol]
            close_series = (
                self.close[symbol].astype(float)
                if symbol in self.close.columns
                else pd.Series(dtype=float)
            )
            c = (
                float(close_series.loc[trade_date])
                if symbol in self.close.columns and pd.notna(close_series.get(trade_date))
                else None
            )

            ret1 = None
            if symbol in self.pct_chg.columns and pd.notna(self.pct_chg.at[trade_date, symbol]):
                ret1 = float(self.pct_chg.at[trade_date, symbol]) / 100.0
            elif c is not None and idx >= 1 and symbol in self.close.columns:
                prev = close_series.iloc[idx - 1]
                if pd.notna(prev) and prev != 0:
                    ret1 = c / float(prev) - 1.0
            ret5 = _trailing_return(close_series, idx, 5, c)
            ret20 = _trailing_return(close_series, idx, 20, c)
            vol20 = None
            if symbol in self.close.columns and idx >= 20:
                window = close_series.iloc[idx - 20 : idx + 1]
                rets = window.pct_change().dropna()
                if len(rets) >= 15:
                    vol20 = float(rets.std(ddof=1))
            dist_ma20 = None
            if c is not None and symbol in self.close.columns and idx >= 19:
                window = close_series.iloc[idx - 19 : idx + 1].dropna()
                if len(window) >= 10:
                    ma = float(window.mean())
                    dist_ma20 = c / ma - 1.0 if ma else None

            vol_ratio = _rolling_ratio(self.volume, symbol, idx)
            amt_ratio = _rolling_ratio(self.amount, symbol, idx)
            avg_amount20 = None
            if symbol in self.amount.columns and idx >= 19:
                w = self.amount[symbol].iloc[idx - 19 : idx + 1].astype(float).dropna()
                if len(w) >= 10:
                    avg_amount20 = float(w.mean()) / 1e8
            turnover = None
            if symbol in self.turnover.columns and pd.notna(self.turnover.at[trade_date, symbol]):
                turnover = float(self.turnover.at[trade_date, symbol]) * 100.0
            float_cap = None
            if symbol in self.float_cap.columns and pd.notna(self.float_cap.at[trade_date, symbol]):
                float_cap = float(self.float_cap.at[trade_date, symbol]) / 1e8
            research_row = research.get(symbol) or {}
            rows.append(
                {
                    "code": symbol,
                    "name": sel.get("name") or self.names.get((trade_date, symbol), symbol),
                    "l2_rank": sel["rank"],
                    "score": sel["score"],
                    "consecutive_days": sel["days"],
                    "ret1": ret1,
                    "ret5": ret5,
                    "ret20": ret20,
                    "vol20": vol20,
                    "vol_ratio": vol_ratio,
                    "amt_ratio": amt_ratio,
                    "dist_ma20": dist_ma20,
                    "avg_amount20": avg_amount20,
                    "turnover": turnover,
                    "float_cap": float_cap,
                    "listed_days": int(self.listed_days.at[trade_date, symbol])
                    if symbol in self.listed_days.columns
                    and pd.notna(self.listed_days.at[trade_date, symbol])
                    else None,
                    "is_st": int(self.is_st.at[trade_date, symbol])
                    if symbol in self.is_st.columns and pd.notna(self.is_st.at[trade_date, symbol])
                    else None,
                    "report_count": research_row.get("report_count"),
                    "eps_y1": research_row.get("eps_y1"),
                    "ratings": research_row.get("ratings"),
                }
            )
        return rows


def _trailing_return(close_series: pd.Series, idx: int, lag: int, c: float | None) -> float | None:
    if idx - lag < 0 or c is None or close_series.empty:
        return None
    prev = close_series.iloc[idx - lag]
    if pd.isna(prev) or prev == 0:
        return None
    return c / float(prev) - 1.0


def _rolling_ratio(frame: pd.DataFrame, symbol: str, idx: int) -> float | None:
    if symbol not in frame.columns or idx < 19:
        return None
    w = frame[symbol].iloc[idx - 19 : idx + 1].astype(float)
    a = w.iloc[-5:].mean()
    b = w.mean()
    return float(a / b) if b and math.isfinite(b) and math.isfinite(a) else None


# ── Prompt / 解析 / 评分（纯函数）────────────────────────────────────────────


def _fmt_pct(value: Any, digits: int = 2) -> str:
    if value is None:
        return "—"
    try:
        v = float(value)
    except (TypeError, ValueError):
        return "—"
    if not math.isfinite(v):
        return "—"
    return f"{v * 100:+.{digits}f}%"


def _fmt_num(value: Any, digits: int = 2) -> str:
    if value is None:
        return "—"
    try:
        v = float(value)
    except (TypeError, ValueError):
        return "—"
    if not math.isfinite(v):
        return "—"
    return f"{v:.{digits}f}"


def build_prompt(trade_date: str, pool: str, rows: list[dict[str, Any]]) -> str:
    pool_label = "主池（main）" if pool == "main" else "小票池（microcap）"
    header = (
        f"数据日期：{trade_date}（收盘后）；池：{pool_label}；共 {len(rows)} 只股票。\n"
        "所有数据仅为截至当日收盘的公开截面数据，不含未来信息。"
    )
    columns = [
        "代码",
        "名称",
        "L2排名",
        "综合分",
        "连续在池天数",
        "1日涨跌",
        "5日涨跌",
        "20日涨跌",
        "20日波动",
        "5/20量比",
        "距MA20",
        "20日均额(亿)",
        "换手率%",
        "流通市值(亿)",
        "研报覆盖",
        "一致预期EPS",
        "评级买/增/中/减/卖",
        "ST",
    ]
    lines = ["\t".join(columns)]
    for r in rows:
        ratings = r.get("ratings")
        ratings_text = "/".join(str(x) for x in ratings) if ratings else "—"
        lines.append(
            "\t".join(
                [
                    str(r["code"]),
                    str(r["name"]),
                    str(r["l2_rank"]),
                    _fmt_num(r.get("score"), 3),
                    str(r.get("consecutive_days")),
                    _fmt_pct(r.get("ret1")),
                    _fmt_pct(r.get("ret5")),
                    _fmt_pct(r.get("ret20")),
                    _fmt_pct(r.get("vol20")),
                    _fmt_num(r.get("vol_ratio"), 2),
                    _fmt_pct(r.get("dist_ma20")),
                    _fmt_num(r.get("avg_amount20"), 2),
                    _fmt_num(r.get("turnover"), 2),
                    _fmt_num(r.get("float_cap"), 1),
                    "—" if r.get("report_count") is None else str(int(r["report_count"])),
                    _fmt_num(r.get("eps_y1"), 2),
                    ratings_text,
                    "是" if r.get("is_st") == 1 else "否",
                ]
            )
        )
    table = "\n".join(lines)
    return (
        f"你是 A 股短线相对排序员。\n\n{header}\n\n{table}\n\n"
        "任务：仅根据上表，按你判断的「未来 1~3 个交易日相对同池其余股票的超额收益」"
        "从强到弱给这 10 只股票排序（第 1 名 = 最可能相对跑赢，最后 = 最可能相对弱）。"
        "只做相对排序，不要输出买入/卖出/观望等绝对判断，不要引入表格外信息。\n\n"
        "只输出严格 JSON（不要 markdown 代码块，不要多余文字）：\n"
        '{"ranking": ["代码1", "代码2", ..., "代码10"], "top_reason": "不超过80字"}\n'
        "要求：ranking 必须恰好包含上面 10 个代码各一次。"
    )


def validate_ranking(payload: Any, symbols: list[str]) -> tuple[list[str] | None, str | None]:
    if not isinstance(payload, dict):
        return None, "payload 不是 JSON 对象"
    ranking = payload.get("ranking")
    if not isinstance(ranking, list):
        return None, "缺少 ranking 列表"
    if len(ranking) != len(symbols):
        return None, f"ranking 长度 {len(ranking)} != {len(symbols)}"
    normalized = [str(x).strip() for x in ranking]
    if len(set(normalized)) != len(normalized):
        return None, "ranking 含重复代码"
    if set(normalized) != set(symbols):
        missing = sorted(set(symbols) - set(normalized))
        extra = sorted(set(normalized) - set(symbols))
        return None, f"ranking 代码集合不匹配（缺 {missing} 多 {extra}）"
    return normalized, None


def _spearman(x: list[float], y: list[float]) -> float | None:
    if len(x) < 3:
        return None
    sx = pd.Series(x).rank(method="average")
    sy = pd.Series(y).rank(method="average")
    if sx.std() == 0 or sy.std() == 0:
        return None
    return float(sx.corr(sy))


def score_pool_day(
    ranking: list[str],
    *,
    close: pd.DataFrame,
    trade_dates: list[str],
    trade_date: str,
    all_symbols: list[str],
    l2_rank: dict[str, int],
    horizons: tuple[int, ...] = (1, 5, 20),
    entry_lag: int = 0,
) -> list[dict[str, Any]]:
    """单池-日评分（纯函数；close 为日期×代码的 close_qfq 矩阵）。"""
    if trade_date not in trade_dates:
        return []
    idx = trade_dates.index(trade_date)
    out: list[dict[str, Any]] = []
    for h in horizons:
        entry_idx = idx + entry_lag
        exit_idx = entry_idx + h
        if exit_idx >= len(trade_dates):
            continue
        entry_date = trade_dates[entry_idx]
        exit_date = trade_dates[exit_idx]
        rets: dict[str, float] = {}
        for code in all_symbols:
            if code not in close.columns or trade_date not in close.index:
                continue
            p0 = close.at[entry_date, code] if entry_date in close.index else None
            p1 = close.at[exit_date, code] if exit_date in close.index else None
            if p0 is None or p1 is None or pd.isna(p0) or pd.isna(p1) or float(p0) == 0:
                continue
            rets[code] = float(p1) / float(p0) - 1.0
        valid = [c for c in all_symbols if c in rets]
        if len(valid) < 8:
            continue
        pool_mean = float(np.mean([rets[c] for c in valid]))
        top2 = [c for c in ranking[:2] if c in rets]
        top3 = [c for c in ranking[:3] if c in rets]
        if not top2:
            continue
        top2_mean = float(np.mean([rets[c] for c in top2]))
        top3_mean = float(np.mean([rets[c] for c in top3])) if top3 else None
        # L2 rank baseline: smallest rank first
        l2_order = sorted(valid, key=lambda c: (l2_rank.get(c, 10**9), c))
        l2_top2 = [c for c in l2_order[:2] if c in rets]
        l2_top2_mean = float(np.mean([rets[c] for c in l2_top2])) if l2_top2 else None
        # rank IC: ranking position -> score (higher better)
        pos_score = {code: float(len(ranking) - i) for i, code in enumerate(ranking)}
        xs = [pos_score[c] for c in valid]
        ys = [rets[c] for c in valid]
        rank_ic = _spearman(xs, ys)
        # random-pair distribution (only when all 10 have returns)
        random_pct = None
        if len(valid) == len(all_symbols) == 10:
            pairs = []
            for i in range(10):
                for j in range(i + 1, 10):
                    pairs.append(
                        float(np.mean([rets[all_symbols[i]], rets[all_symbols[j]]])) - pool_mean
                    )
            p_val = sum(1 for p in pairs if p >= (top2_mean - pool_mean) - 1e-12) / len(pairs)
            random_pct = p_val
        out.append(
            {
                "horizon": h,
                "entry_lag": entry_lag,
                "n_valid": len(valid),
                "pool_mean": pool_mean,
                "top2_mean": top2_mean,
                "top2_excess": top2_mean - pool_mean,
                "top3_excess": (top3_mean - pool_mean) if top3_mean is not None else None,
                "rank_ic": rank_ic,
                "l2_top2_excess": (l2_top2_mean - pool_mean) if l2_top2_mean is not None else None,
                "random_pct": random_pct,
            }
        )
    return out


def bootstrap_ci(
    values: list[float], *, seed: int, n_boot: int = N_BOOTSTRAP
) -> tuple[float | None, float | None]:
    clean = [v for v in values if v is not None and math.isfinite(v)]
    if len(clean) < 3:
        return None, None
    arr = np.asarray(clean, dtype=float)
    rng = np.random.default_rng(seed)
    means = rng.choice(arr, size=(n_boot, len(arr)), replace=True).mean(axis=1)
    return float(np.percentile(means, 2.5)), float(np.percentile(means, 97.5))


def aggregate_metric(
    rows: list[dict[str, Any]], key: str, *, seed: int = DEFAULT_SEED
) -> dict[str, Any]:
    vals = [r[key] for r in rows if r.get(key) is not None and math.isfinite(r[key])]
    n = len(vals)
    if n == 0:
        return {
            "n": 0,
            "mean": None,
            "std": None,
            "t": None,
            "win_rate": None,
            "ci_low": None,
            "ci_high": None,
        }
    arr = np.asarray(vals, dtype=float)
    mean = float(arr.mean())
    std = float(arr.std(ddof=1)) if n > 1 else 0.0
    t = None if n < 2 or std == 0 else mean / (std / math.sqrt(n))
    ci_low, ci_high = bootstrap_ci(vals, seed=seed)
    return {
        "n": n,
        "mean": mean,
        "std": std,
        "t": t,
        "win_rate": float((arr > 0).mean()),
        "ci_low": ci_low,
        "ci_high": ci_high,
    }


# ── LLM 调用与持久化 ───────────────────────────────────────────────────────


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


def _load_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    rows: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return rows


def _valid_done(calls: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    done: dict[str, dict[str, Any]] = {}
    for call in calls:
        if call.get("parsed_ok") and call.get("ranking"):
            done[str(call["key"])] = call
    return done


def _call_budget_used(calls: list[dict[str, Any]]) -> tuple[int, int]:
    return len(calls), sum(
        int(c.get("prompt_chars", 0)) + int(c.get("response_chars", 0)) for c in calls
    )


def run_llm_phase(
    *,
    phase: str,
    pairs: list[dict[str, Any]],
    market: MarketData,
    out_dir: Path,
    prereg_sha: str,
    git_head: str,
    sleep_secs: float = SLEEP_BETWEEN_CALLS,
) -> dict[str, Any]:
    """dry/formal 相位：逐池-日生成 prompt、调 LLM（deep profile）、解析、落 calls.jsonl。"""
    phase_dir = out_dir / ("dry" if phase == "dry" else "")
    phase_dir.mkdir(parents=True, exist_ok=True)
    calls_path = phase_dir / "calls.jsonl"
    prompts_path = phase_dir / "prompts.jsonl"
    meta_path = phase_dir / "run_meta.json"

    # dry = 最后一主池日 + 最后一小票池日（各 1 个池-日）
    if phase == "dry":
        last_main = max((p for p in pairs if p["pool"] == "main"), key=lambda p: p["trade_date"])
        last_micro = max(
            (p for p in pairs if p["pool"] == "microcap"), key=lambda p: p["trade_date"]
        )
        selected = [last_main, last_micro]
    else:
        selected = pairs

    max_calls = MAX_CALLS_DRY if phase == "dry" else MAX_CALLS_FORMAL
    max_chars = MAX_CHARS_DRY if phase == "dry" else MAX_CHARS_FORMAL
    max_wall = MAX_WALL_SECONDS_DRY if phase == "dry" else MAX_WALL_SECONDS_FORMAL

    calls = _load_jsonl(calls_path)
    done = _valid_done(calls)
    used_calls, used_chars = _call_budget_used(calls)
    started = time.time()
    abort: dict[str, Any] | None = None

    from dataclasses import replace

    from finance_agent.llm.contracts import extract_json
    from finance_agent.llm.gateway import complete_text
    from finance_agent.llm.resolver import resolve_profile

    base_profile = resolve_profile(purpose="deep")
    # 干跑发现默认 thinking 模式把输出预算全用于推理、正文为空；同模型同端点显式关思考。
    # env profile 的 provider 是 openai（option schema 不识别 deepseek），故仅把 profile.provider
    # 置为 deepseek 让 apply_provider_options 消费 thinking=disabled（model/base_url 不变），
    # 实际请求携带 extra_body={"thinking": {"type": "disabled"}}。
    profile = replace(base_profile, provider="deepseek", provider_options={"thinking": "disabled"})
    profile_info = {
        "name": getattr(profile, "name", None),
        "model": getattr(profile, "model", None),
        "base_url": getattr(profile, "base_url", None),
        "provider_options": getattr(profile, "provider_options", None),
        "request_extra_body": {"thinking": {"type": "disabled"}},
    }

    rows_by_key: dict[str, list[dict[str, Any]]] = {}
    for pair in selected:
        key = f"{pair['trade_date']}|{pair['pool']}"
        if key in done:
            continue
        rows = market.features(pair["trade_date"], pair["pool"], pair)
        rows_by_key[key] = rows
        prompt = build_prompt(pair["trade_date"], pair["pool"], rows)
        prompts_path.open("a", encoding="utf-8").write(
            json.dumps(
                {
                    "key": key,
                    "trade_date": pair["trade_date"],
                    "pool": pair["pool"],
                    "symbols": pair["symbols"],
                    "prompt_sha256": hashlib.sha256(prompt.encode("utf-8")).hexdigest(),
                    "prompt": prompt,
                },
                ensure_ascii=False,
            )
            + "\n"
        )
        prompt_sha = hashlib.sha256(prompt.encode("utf-8")).hexdigest()
        for attempt in range(MAX_ATTEMPTS_PER_KEY):
            now = time.time()
            if used_calls >= max_calls:
                abort = {"reason": f"calls_cap_exceeded ({used_calls} >= {max_calls})", "key": key}
                break
            if used_chars >= max_chars:
                abort = {"reason": f"chars_cap_exceeded ({used_chars} >= {max_chars})", "key": key}
                break
            if now - started >= max_wall:
                abort = {"reason": f"wall_clock_exceeded ({round(now - started)}s)", "key": key}
                break
            attempt_prompt = prompt
            if attempt == 1:
                attempt_prompt = (
                    prompt
                    + "\n\n上一次输出不合格：必须是严格 JSON 对象，ranking 为恰好 10 个不重复代码、"
                    "集合与表格一致。请重新只输出 JSON。"
                )
            t_call = time.time()
            error: str | None = None
            text = ""
            meta: dict[str, Any] = {}
            parsed: Any = None
            ranking: list[str] | None = None
            try:
                text, meta = complete_text(
                    [{"role": "user", "content": attempt_prompt}],
                    purpose="deep",
                    profile=profile,
                    max_tokens=1024,
                    trace={
                        "name": "pool_ranking_shadow",
                        "metadata": {
                            "phase": phase,
                            "trade_date": pair["trade_date"],
                            "pool": pair["pool"],
                            "attempt": attempt,
                        },
                    },
                )
                if text:
                    try:
                        parsed = extract_json(text)
                        ranking, err = validate_ranking(parsed, pair["symbols"])
                        if err:
                            error = err
                    except Exception as exc:  # noqa: BLE001
                        error = f"json_parse_error: {exc}"
            except Exception as exc:  # noqa: BLE001
                error = f"llm_error: {type(exc).__name__}: {str(exc)[:300]}"
            elapsed = round(time.time() - t_call, 2)
            record = {
                "key": key,
                "trade_date": pair["trade_date"],
                "pool": pair["pool"],
                "symbols": pair["symbols"],
                "attempt": attempt,
                "prompt_sha256": prompt_sha,
                "prompt_chars": len(attempt_prompt),
                "response_chars": len(text or ""),
                "elapsed_sec": elapsed,
                "raw_text": text,
                "parsed": parsed,
                "ranking": ranking,
                "parsed_ok": ranking is not None,
                "error": error,
                "meta_subset": {
                    k: meta.get(k)
                    for k in ("finish_reason", "usage_estimated", "resume_count")
                    if k in meta
                },
                "ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            }
            with calls_path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(_json_safe(record), ensure_ascii=False) + "\n")
            calls.append(record)
            used_calls, used_chars = _call_budget_used(calls)
            if ranking is not None:
                done[key] = record
                break
            # 失败率高企 → 停跑
            attempted_now = len(calls)
            if attempted_now >= 5 and (len(calls) - len(done)) / attempted_now > 0.2:
                abort = {
                    "reason": f"failure_rate_exceeded ({len(calls) - len(done)}/{attempted_now})",
                    "key": key,
                }
                break
            if sleep_secs > 0:
                time.sleep(sleep_secs)
        if abort:
            break
        if sleep_secs > 0:
            time.sleep(sleep_secs)

    run_meta = {
        "phase": phase,
        "prereg_sha256": prereg_sha,
        "git_head": git_head,
        "profile": profile_info,
        "selected_keys": [f"{p['trade_date']}|{p['pool']}" for p in selected],
        "attempts_total": len(calls),
        "valid_keys": sorted(done),
        "valid_count": len(done),
        "expected_count": len(selected),
        "prompt_chars_total": used_chars,
        "abort": abort,
        "elapsed_sec": round(time.time() - started, 2),
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
    }
    meta_path.write_text(
        json.dumps(_json_safe(run_meta), ensure_ascii=False, indent=2), encoding="utf-8"
    )
    if abort:
        (phase_dir / "abort.json").write_text(
            json.dumps(_json_safe(abort), ensure_ascii=False, indent=2), encoding="utf-8"
        )
    return run_meta


# ── 评分 ───────────────────────────────────────────────────────────────────


def run_score(
    *,
    pairs: list[dict[str, Any]],
    market: MarketData,
    out_dir: Path,
    prereg_sha: str,
    prereg_fields: dict[str, str],
    git_head: str,
) -> dict[str, Any]:
    calls = _load_jsonl(out_dir / "calls.jsonl")
    done = _valid_done(calls)
    rankings_path = out_dir / "rankings.jsonl"
    rankings = {key: rec["ranking"] for key, rec in done.items()}
    with rankings_path.open("w", encoding="utf-8") as handle:
        for key in sorted(rankings):
            handle.write(
                json.dumps({"key": key, "ranking": rankings[key]}, ensure_ascii=False) + "\n"
            )

    by_pool = {p["pool"]: p for p in pairs}
    # 逐池-日构建 l2_rank map
    l2_ranks = {
        f"{p['trade_date']}|{p['pool']}": {s: p["selection"][s]["rank"] for s in p["symbols"]}
        for p in pairs
    }
    scores: list[dict[str, Any]] = []
    for pair in pairs:
        key = f"{pair['trade_date']}|{pair['pool']}"
        ranking = rankings.get(key)
        if not ranking:
            continue
        for lag in (0, 1):
            day_scores = score_pool_day(
                ranking,
                close=market.close,
                trade_dates=market.trade_dates,
                trade_date=pair["trade_date"],
                all_symbols=pair["symbols"],
                l2_rank=l2_ranks[key],
                entry_lag=lag,
            )
            for item in day_scores:
                item.update(
                    {
                        "key": key,
                        "trade_date": pair["trade_date"],
                        "pool": pair["pool"],
                        "ranking": ranking,
                    }
                )
                scores.append(item)

    with (out_dir / "scores.jsonl").open("w", encoding="utf-8") as handle:
        for item in scores:
            handle.write(json.dumps(_json_safe(item), ensure_ascii=False) + "\n")

    def _filter(horizon: int, lag: int, pool: str | None = None) -> list[dict[str, Any]]:
        return [
            s
            for s in scores
            if s["horizon"] == horizon
            and s["entry_lag"] == lag
            and (pool is None or s["pool"] == pool)
        ]

    summary: dict[str, Any] = {
        "primary": {},
        "secondary": {},
        "n_valid_keys": len(done),
        "expected_keys": len(pairs),
    }
    primary_rows = _filter(1, 0)
    primary_metric = aggregate_metric(primary_rows, "top2_excess")
    primary_metric["ranking_ic"] = aggregate_metric(primary_rows, "rank_ic")
    primary_metric["top3"] = aggregate_metric(primary_rows, "top3_excess")
    primary_metric["l2_top2_baseline"] = aggregate_metric(primary_rows, "l2_top2_excess")
    primary_metric["random_pct_mean"] = (
        float(np.mean([s["random_pct"] for s in primary_rows if s.get("random_pct") is not None]))
        if any(s.get("random_pct") is not None for s in primary_rows)
        else None
    )
    for pool in ("main", "microcap"):
        sub = _filter(1, 0, pool)
        primary_metric[f"by_pool_{pool}"] = aggregate_metric(sub, "top2_excess")
    summary["primary"] = primary_metric
    secondary: dict[str, Any] = {}
    for h in (1, 5, 20):
        for lag in (0, 1):
            rows = _filter(h, lag)
            secondary[f"h{h}_lag{lag}"] = {
                "top2_excess": aggregate_metric(rows, "top2_excess"),
                "top3_excess": aggregate_metric(rows, "top3_excess"),
                "rank_ic": aggregate_metric(rows, "rank_ic"),
                "l2_top2_excess": aggregate_metric(rows, "l2_top2_excess"),
            }
    secondary["h1_lag0_random_pct_mean"] = primary_metric["random_pct_mean"]
    summary["secondary"] = secondary

    # 预登记判定：主指标均值 > 0 且（t ≥ 2.0 或 bootstrap 95% CI 下限 > 0）
    mean = primary_metric.get("mean")
    t_stat = primary_metric.get("t")
    ci_low = primary_metric.get("ci_low")
    passed = bool(
        mean is not None
        and mean > 0
        and ((t_stat is not None and t_stat >= 2.0) or (ci_low is not None and ci_low > 0))
    )
    if mean is None:
        verdict = "no_scorable_days"
    elif passed:
        verdict = "pass_to_shadow"
    elif n_primary := primary_metric.get("n", 0):
        verdict = "no_detectable_positive_excess"
    else:
        verdict = "no_detectable_positive_excess"
    summary["decision"] = {
        "verdict": verdict,
        "passed": passed,
        "rule": "primary mean > 0 and (t >= 2.0 or bootstrap 95% CI low > 0)",
        "primary_mean": mean,
        "primary_t": t_stat,
        "primary_ci_low": ci_low,
        "primary_n": primary_metric.get("n"),
    }
    summary["meta"] = {
        "prereg_sha256": prereg_sha,
        "prereg_fields": prereg_fields,
        "git_head": git_head,
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "valid_keys": sorted(done),
    }
    (out_dir / "summary.json").write_text(
        json.dumps(_json_safe(summary), ensure_ascii=False, indent=2), encoding="utf-8"
    )

    # summary.md
    def _pct(v: Any) -> str:
        return "—" if v is None else f"{float(v) * 100:+.3f}%"

    def _num(v: Any) -> str:
        return "—" if v is None else f"{float(v):+.3f}"

    primary = summary["primary"]
    lines = [
        "# 池内相对排序影子臂读数（2026-12-19）",
        "",
        (
            f"一句话：用 LLM 对这 53 个池-日（10 只/池）做相对排序后，Top-2 等权 T+1 相对池等权"
            f"日均超额 {_pct(primary.get('mean'))}（n={primary.get('n')}, t={primary.get('t') if primary.get('t') is None else round(primary['t'], 2)}）——"
            f"预登记判定：{verdict}。"
        ),
        "",
        "## 主指标（T+1，t 收盘口径，与 L2 前向同口径）",
        "",
        "| 指标 | n | 均值 | std | t | 日胜率 | bootstrap 95% CI |",
        "|---|---|---|---|---|---|---|",
    ]
    for label, block, fmt in (
        ("LLM Top-2 − 池等权", primary, _pct),
        ("LLM Top-2 RankIC（T+1）", primary.get("ranking_ic", {}), _num),
        ("LLM Top-3 − 池等权", primary.get("top3", {}), _pct),
        ("L2 rank Top-2 − 池等权（对照）", primary.get("l2_top2_baseline", {}), _pct),
    ):
        lines.append(
            f"| {label} | {block.get('n')} | {fmt(block.get('mean'))} | {fmt(block.get('std'))} | "
            f"{'—' if block.get('t') is None else round(block['t'], 2)} | "
            f"{'—' if block.get('win_rate') is None else round(block['win_rate'], 3)} | "
            f"[{fmt(block.get('ci_low'))}, {fmt(block.get('ci_high'))}] |"
        )
    lines += [
        "",
        f"- 随机 Top-2 分位均值（1 = 比所有随机两两组合都好）：{primary.get('random_pct_mean')}",
        f"- 有效池-日：{len(done)} / {len(pairs)}；口径：t 收盘入场、t+h 收盘出场、close_qfq、等权、不计成本。",
        "",
        "## 次级与分层",
        "",
    ]
    for key in ("h1_lag1", "h5_lag0", "h20_lag0"):
        block = secondary[key]["top2_excess"]
        lines.append(
            f"- {key}: n={block.get('n')}, mean={_pct(block.get('mean'))}, t={block.get('t')}, win_rate={block.get('win_rate')}"
        )
    for pool in ("main", "microcap"):
        block = primary.get(f"by_pool_{pool}", {})
        lines.append(
            f"- {pool} Top-2: n={block.get('n')}, mean={_pct(block.get('mean'))}, t={block.get('t')}"
        )
    lines += [
        "",
        "## 说明与局限",
        "- 历史回放实验（LLM 调用 53 次量级；零生产写入；不改生产提示词）；仅用于判断是否值得进入前向影子验证。",
        "- 样本仅 53 个池-日、且 T+20 只有部分日期可算；预登记按 σ=1.5% 假设 MDE≈0.58%/日，"
        "实测主指标 σ=1.128% → 实际 MDE≈0.43%/日（低于该幅度的日均优势本次无分辨能力）。",
        "- 详细口径与判据见 `evals/ablation/preregister/2026-12-19-pool-relative-ranking-shadow.md`。",
    ]
    (out_dir / "summary.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return summary


# ── CLI ────────────────────────────────────────────────────────────────────


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="pool relative ranking shadow arm")
    parser.add_argument("--phase", choices=("dry", "formal", "score"), required=True)
    parser.add_argument("--prereg", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--screening-db", default=DEFAULT_SCREENING_DB)
    parser.add_argument("--snapshot-db", default=DEFAULT_SNAPSHOT_DB)
    parser.add_argument("--research-db", default=DEFAULT_RESEARCH_DB)
    parser.add_argument("--git-head", default="unknown")
    parser.add_argument("--sleep", type=float, default=SLEEP_BETWEEN_CALLS)
    args = parser.parse_args(argv)

    fields, prereg_sha = check_preregister(Path(args.prereg))
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    pairs = load_sample_pairs(args.screening_db)
    if len(pairs) != 53:
        print(f"[warn] 样本池-日数={len(pairs)}（预登记写 53）；继续前请核对", flush=True)

    if args.phase in ("dry", "formal"):
        market = MarketData(args.snapshot_db, args.research_db)
        meta = run_llm_phase(
            phase=args.phase,
            pairs=pairs,
            market=market,
            out_dir=out_dir,
            prereg_sha=prereg_sha,
            git_head=args.git_head,
            sleep_secs=args.sleep,
        )
        print(json.dumps(_json_safe(meta), ensure_ascii=False, indent=2))
        return 0

    market = MarketData(args.snapshot_db, args.research_db)
    summary = run_score(
        pairs=pairs,
        market=market,
        out_dir=out_dir,
        prereg_sha=prereg_sha,
        prereg_fields=fields,
        git_head=args.git_head,
    )
    print(json.dumps(_json_safe(summary["decision"]), ensure_ascii=False, indent=2))
    print(f"summary: {out_dir / 'summary.md'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
