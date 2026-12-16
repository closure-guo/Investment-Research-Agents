"""池分析裁决前向记账（fix-analysis-pipeline-gaps 13.x）。

纯观测工具：为「LLM 否决对因子池有没有增值」提供前向读数。

- **落账**：每条完成的自动池分析把终稿裁决记入 ``pool_verdict_forward``（键
  ``(trade_date, symbol)``，幂等 upsert，以最新完成会话为准）：pool、rank、
  consecutive_days、action、llm_verdict（终稿为 buy → ``pass``；其余 → ``reject``）、
  session_id。
- **补算**：日批为已记账行补算 ``fwd_t1`` / ``fwd_t5`` / ``fwd_t20``（池批次日收盘
  至 T+n 收盘的标的收益，与 L2 前向记账同源同口径 close_qfq）；未到期保持 NULL。
- **聚合**：按 {池档位, horizon} 返回 pass / reject 两组的样本数、前向收益均值、
  相对全池基准超额（基准 = 同批次同口径的 L2 前向 ``universe_mean``）与 pass−reject
  差值；任一组样本 < 门槛（默认 30）→ 差值 null + ``insufficient_sample``。

本模块 MUST NOT 改变选样、裁决或结算行为。
"""

from __future__ import annotations

import logging
import os
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from finance_agent.data.snapshot import read_close_qfq_map, read_trade_date_axis

logger = logging.getLogger(__name__)

VERDICT_HORIZONS: tuple[int, ...] = (1, 5, 20)
_BUY_ACTION = "buy"
_TZ = ZoneInfo("Asia/Shanghai")

_DDL = """
CREATE TABLE IF NOT EXISTS pool_verdict_forward (
  trade_date        TEXT NOT NULL,
  symbol            TEXT NOT NULL,
  pool              TEXT NOT NULL DEFAULT 'main',
  rank              INTEGER,
  consecutive_days  INTEGER,
  action            TEXT,
  llm_verdict       TEXT NOT NULL,
  session_id        TEXT,
  fwd_t1            REAL,
  fwd_t5            REAL,
  fwd_t20           REAL,
  computed_at       TEXT,
  PRIMARY KEY (trade_date, symbol)
);
CREATE INDEX IF NOT EXISTS idx_pvf_pool ON pool_verdict_forward(pool, trade_date);
"""


def _db_path(db_path: str | Path | None) -> Path:
    return (
        Path(db_path)
        if db_path is not None
        else Path(os.getenv("SCREENING_DB_PATH", "data/screening.db"))
    )


def _connect(db_path: str | Path | None = None) -> sqlite3.Connection:
    path = _db_path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, check_same_thread=False, timeout=15.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=15000")
    return conn


def init_verdict_forward(db_path: str | Path | None = None) -> None:
    conn = _connect(db_path)
    try:
        conn.executescript(_DDL)
        conn.commit()
    finally:
        conn.close()


def verdict_for_action(action: str) -> str:
    """终稿动作 → llm_verdict：buy → pass；其余 → reject。"""
    return "pass" if str(action or "").strip().lower() == _BUY_ACTION else "reject"


def record_verdict_forward(
    trade_date: str,
    symbol: str,
    *,
    pool: str,
    rank: int | None,
    consecutive_days: int | None,
    action: str,
    session_id: str | None,
    db_path: str | Path | None = None,
) -> None:
    """落账一条（幂等 upsert；保留已补算的前向收益列）。"""
    init_verdict_forward(db_path)
    conn = _connect(db_path)
    try:
        conn.execute(
            """INSERT INTO pool_verdict_forward (
                 trade_date, symbol, pool, rank, consecutive_days, action, llm_verdict, session_id
               ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(trade_date, symbol) DO UPDATE SET
                 pool=excluded.pool,
                 rank=excluded.rank,
                 consecutive_days=excluded.consecutive_days,
                 action=excluded.action,
                 llm_verdict=excluded.llm_verdict,
                 session_id=excluded.session_id""",
            (
                str(trade_date),
                str(symbol),
                str(pool or "main"),
                rank,
                consecutive_days,
                str(action),
                verdict_for_action(action),
                session_id,
            ),
        )
        conn.commit()
    finally:
        conn.close()


def run_pool_verdict_forward(
    *,
    db_path: str | Path | None = None,
    snapshot_db_path: str | Path | None = None,
    as_of: str | None = None,
) -> dict[str, Any]:
    """为已记账行补算前向收益（close_qfq，与 L2 前向记账同源同口径）；幂等。"""
    init_verdict_forward(db_path)
    conn = _connect(db_path)
    try:
        rows = [dict(r) for r in conn.execute("SELECT * FROM pool_verdict_forward")]
    finally:
        conn.close()
    if not rows:
        return {"rows_scanned": 0, "rows_updated": 0}
    end = as_of or datetime.now(_TZ).date().isoformat()
    first_day = min(str(r["trade_date"]) for r in rows)
    axis = read_trade_date_axis(first_day, end, db_path=snapshot_db_path)
    if not axis:
        return {"rows_scanned": len(rows), "rows_updated": 0}
    closes = read_close_qfq_map(axis, db_path=snapshot_db_path)
    index_by_day = {str(d): i for i, d in enumerate(axis)}
    computed_at = datetime.now(_TZ).replace(microsecond=0).isoformat()
    updates: list[tuple[float | None, float | None, float | None, str, str, str]] = []
    updated_rows = 0
    for row in rows:
        day = str(row["trade_date"])
        if day not in index_by_day:
            continue
        anchor_idx = index_by_day[day]
        symbol = str(row["symbol"])
        anchor_close = (closes.get(day) or {}).get(symbol)
        values: dict[str, float | None] = {}
        any_value = False
        for horizon in VERDICT_HORIZONS:
            exit_idx = anchor_idx + horizon
            value: float | None = None
            if exit_idx < len(axis) and anchor_close is not None and float(anchor_close) > 0:
                exit_close = (closes.get(str(axis[exit_idx])) or {}).get(symbol)
                if exit_close is not None and float(exit_close) > 0:
                    value = round(float(exit_close) / float(anchor_close) - 1.0, 6)
            values[f"t{horizon}"] = value
            if value is not None:
                any_value = True
        if any_value:
            updates.append((values["t1"], values["t5"], values["t20"], computed_at, day, symbol))
            updated_rows += 1
    if updates:
        conn = _connect(db_path)
        try:
            conn.executemany(
                """UPDATE pool_verdict_forward
                   SET fwd_t1=COALESCE(?, fwd_t1),
                       fwd_t5=COALESCE(?, fwd_t5),
                       fwd_t20=COALESCE(?, fwd_t20),
                       computed_at=?
                   WHERE trade_date=? AND symbol=?""",
                updates,
            )
            conn.commit()
        finally:
            conn.close()
    return {"rows_scanned": len(rows), "rows_updated": updated_rows}


def aggregate_pool_verdict_forward(
    pool: str = "main",
    horizon: int = 1,
    *,
    db_path: str | Path | None = None,
    min_samples: int = 30,
) -> dict[str, Any]:
    """只读聚合：pass / reject 两组前向读数与差值（样本不足 → 差值 null）。"""
    if horizon not in VERDICT_HORIZONS:
        raise ValueError(f"horizon 必须是 {VERDICT_HORIZONS}")
    col = f"fwd_t{int(horizon)}"
    init_verdict_forward(db_path)
    conn = _connect(db_path)
    try:
        rows = conn.execute(
            f"SELECT trade_date, llm_verdict, {col} AS fwd FROM pool_verdict_forward"  # noqa: S608
            " WHERE pool = ?",
            (str(pool),),
        ).fetchall()
        try:
            base_rows = conn.execute(
                "SELECT trade_date, universe_mean FROM l2_forward_scorecard"
                " WHERE pool = ? AND horizon = ?",
                (str(pool), int(horizon)),
            ).fetchall()
            baseline = {str(r["trade_date"]): r["universe_mean"] for r in base_rows}
        except sqlite3.OperationalError:
            baseline = {}
    finally:
        conn.close()
    groups: dict[str, dict[str, Any]] = {}
    for verdict in ("pass", "reject"):
        values: list[float] = []
        excesses: list[float] = []
        for row in rows:
            if str(row["llm_verdict"]) != verdict or row["fwd"] is None:
                continue
            value = float(row["fwd"])
            values.append(value)
            base = baseline.get(str(row["trade_date"]))
            if base is not None:
                excesses.append(value - float(base))
        groups[verdict] = {
            "n": len(values),
            "mean": round(sum(values) / len(values), 6) if values else None,
            "mean_excess": round(sum(excesses) / len(excesses), 6) if excesses else None,
        }
    enough = (
        groups["pass"]["n"] >= min_samples
        and groups["reject"]["n"] >= min_samples
        and groups["pass"]["mean"] is not None
        and groups["reject"]["mean"] is not None
    )
    diff = round(groups["pass"]["mean"] - groups["reject"]["mean"], 6) if enough else None
    return {
        "pool": str(pool),
        "horizon": int(horizon),
        "pass": groups["pass"],
        "reject": groups["reject"],
        "pass_minus_reject": diff,
        "insufficient_sample": not enough,
        "min_samples": int(min_samples),
    }
