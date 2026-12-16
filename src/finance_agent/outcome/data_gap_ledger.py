"""数据缺口申诉账本（fix-analysis-pipeline-gaps 12.x）。

对每条落库决策的 ``inaction_reason`` / ``reasoning``，以确定性规则抽取命中申诉
标记的分句，归集入账本 {session_id, 标的, 决策日期, 申诉子句原文}——只做归集，
MUST NOT 猜测缺失字段名；抽取异常 fail-open（不落账、记日志），MUST NOT 阻断落库。

账本行支持追加人工分桶标签（append-only：只 INSERT，最新标签为当前口径，历史
可查）；聚合端点输出窗口内命中申诉的决策占比 + 按标签的频次排行（无标签行汇总
为「未分桶」）。数据面新增字段以人工分桶结果为立项依据。
"""

from __future__ import annotations

import logging
import re
import sqlite3
from datetime import date, timedelta
from pathlib import Path
from typing import Any

logger = logging.getLogger("finance_agent.outcome.data_gap_ledger")

CLAIM_MARKERS: tuple[str, ...] = (
    "数据缺失",
    "数据不足",
    "缺席",
    "未披露",
    "无法核验",
    "无法获取",
    "无派生指标",
)
UNBUCKETED = "未分桶"
_CLAUSE_SPLIT_RE = re.compile(r"[。；;\n！!？?]")
_CLAUSE_MAX_LEN = 300

_LEDGER_DDL = """
CREATE TABLE IF NOT EXISTS data_gap_ledger (
  ledger_id     INTEGER PRIMARY KEY AUTOINCREMENT,
  session_id    TEXT,
  symbol        TEXT,
  decision_date TEXT NOT NULL,
  clause        TEXT NOT NULL,
  created_at    TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS data_gap_ledger_labels (
  label_id   INTEGER PRIMARY KEY AUTOINCREMENT,
  ledger_id  INTEGER NOT NULL,
  label      TEXT NOT NULL,
  created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_dgl_session ON data_gap_ledger(session_id);
CREATE INDEX IF NOT EXISTS idx_dgll_ledger ON data_gap_ledger_labels(ledger_id);
"""


def _db_path(db_path: str | Path | None) -> Path:
    if db_path is not None:
        return Path(db_path)
    from finance_agent.outcome.track_record.model import _default_db_path

    return _default_db_path()


def _connect(db_path: str | Path | None = None) -> sqlite3.Connection:
    path = _db_path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, check_same_thread=False, timeout=15.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=15000")
    return conn


def init_data_gap_ledger(db_path: str | Path | None = None) -> None:
    conn = _connect(db_path)
    try:
        conn.executescript(_LEDGER_DDL)
        conn.commit()
    finally:
        conn.close()


def extract_claim_clauses(text: object) -> list[str]:
    """确定性抽取命中申诉标记的分句（按句末标点切分；不猜字段名）。"""
    if not isinstance(text, str) or not text.strip():
        return []
    clauses: list[str] = []
    for part in _CLAUSE_SPLIT_RE.split(text):
        clause = part.strip()
        if not clause:
            continue
        if any(marker in clause for marker in CLAIM_MARKERS):
            clauses.append(clause[:_CLAUSE_MAX_LEN])
    return clauses


def record_data_gap_claims(
    *,
    session_id: str | None,
    symbol: str | None,
    decision_date: str,
    inaction_reason: object = None,
    reasoning: object = None,
    db_path: str | Path | None = None,
) -> int:
    """抽取并落账申诉分句；返回新增行数。异常由调用方 fail-open 包裹。"""
    clauses: list[str] = []
    for source in (inaction_reason, reasoning):
        for clause in extract_claim_clauses(source):
            if clause not in clauses:
                clauses.append(clause)
    if not clauses:
        return 0
    init_data_gap_ledger(db_path)
    now = date.today().isoformat()
    conn = _connect(db_path)
    try:
        conn.executemany(
            "INSERT INTO data_gap_ledger (session_id, symbol, decision_date, clause, created_at)"
            " VALUES (?, ?, ?, ?, ?)",
            [(session_id, symbol, decision_date, clause, f"{now}T00:00:00") for clause in clauses],
        )
        conn.commit()
    finally:
        conn.close()
    return len(clauses)


def append_data_gap_label(
    ledger_id: int, label: str, *, db_path: str | Path | None = None
) -> dict[str, Any]:
    """追加人工分桶标签（append-only：只 INSERT，不 UPDATE/DELETE 历史行）。"""
    text = str(label or "").strip()
    if not text:
        raise ValueError("label 不能为空")
    init_data_gap_ledger(db_path)
    conn = _connect(db_path)
    try:
        conn.execute(
            "INSERT INTO data_gap_ledger_labels (ledger_id, label, created_at) VALUES (?, ?, ?)",
            (int(ledger_id), text, date.today().isoformat()),
        )
        conn.commit()
    finally:
        conn.close()
    return {"ledger_id": int(ledger_id), "label": text}


def list_labels(ledger_id: int, *, db_path: str | Path | None = None) -> list[dict[str, Any]]:
    """某行的全部标签历史（按追加顺序，最后一条为当前口径）。"""
    init_data_gap_ledger(db_path)
    conn = _connect(db_path)
    try:
        rows = conn.execute(
            "SELECT label_id, label, created_at FROM data_gap_ledger_labels"
            " WHERE ledger_id = ? ORDER BY label_id ASC",
            (int(ledger_id),),
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def aggregate_data_gap_ledger(
    days: int = 14,
    *,
    db_path: str | Path | None = None,
    today: str | None = None,
) -> dict[str, Any]:
    """窗口内命中申诉的决策占比 + 按人工分桶标签的频次排行（只读聚合）。"""
    since: str | None = None
    if days and days > 0:
        ref = date.fromisoformat(today) if today else date.today()
        since = (ref - timedelta(days=days - 1)).isoformat()
    init_data_gap_ledger(db_path)
    conn = _connect(db_path)
    try:
        sql = "SELECT ledger_id, session_id, decision_date FROM data_gap_ledger"
        params: tuple[Any, ...] = ()
        if since:
            sql += " WHERE decision_date >= ?"
            params = (since,)
        rows = conn.execute(sql, params).fetchall()
        ledger_ids = [int(r["ledger_id"]) for r in rows]
        sessions_with_claims = {
            str(r["session_id"]) for r in rows if r["session_id"] not in (None, "")
        }
        latest_label: dict[int, str] = {}
        if ledger_ids:
            placeholders = ",".join("?" for _ in ledger_ids)
            for lab in conn.execute(
                f"SELECT ledger_id, label FROM data_gap_ledger_labels"  # noqa: S608
                f" WHERE ledger_id IN ({placeholders}) ORDER BY label_id ASC",
                ledger_ids,
            ).fetchall():
                latest_label[int(lab["ledger_id"])] = str(lab["label"])
        try:
            pred_sql = "SELECT COUNT(*) FROM predictions"
            pred_params: tuple[Any, ...] = ()
            if since:
                pred_sql += " WHERE substr(created_at, 1, 10) >= ?"
                pred_params = (since,)
            decisions_total = int(conn.execute(pred_sql, pred_params).fetchone()[0])
        except sqlite3.OperationalError:
            decisions_total = 0
        by_label_counts: dict[str, int] = {}
        for lid in ledger_ids:
            label = latest_label.get(lid, UNBUCKETED)
            by_label_counts[label] = by_label_counts.get(label, 0) + 1
        by_label = [
            {"label": label, "count": count}
            for label, count in sorted(by_label_counts.items(), key=lambda kv: (-kv[1], kv[0]))
        ]
        with_claims = len(sessions_with_claims)
        return {
            "window_days": days,
            "since": since,
            "decisions_total": decisions_total,
            "decisions_with_claims": with_claims,
            "claim_share": (round(with_claims / decisions_total, 4) if decisions_total else None),
            "ledger_rows": len(ledger_ids),
            "by_label": by_label,
        }
    finally:
        conn.close()
