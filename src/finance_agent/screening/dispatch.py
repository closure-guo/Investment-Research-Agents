"""分析派发台账 seam（候选 2）：单候选 primitive + 两表 adapter + 超时/宽限桥接。

- ``dispatch_candidate``：唯一「幂等判定 → 建会话（``lifecycle.begin_analysis``）→
  落派发状态 → 调 ``enqueue`` → 回写结果」实现，返回类型化 ``DispatchOutcome``；
- ``DispatchLedger``：池分析（``pool_analysis_runs``）与研报触发
  （``report_analysis_runs``）两套 adapter，各自保留既有跳过策略与 upsert/COALESCE；
- ``run_dispatch_on_loop``：调度线程到主事件循环的交付等待 + 宽限窗口桥接；
- 池运行行的存储/对账与 daily_brief 读投影（queued→enqueued）也归此模块。
"""

from __future__ import annotations

import asyncio
import logging
import os
import sqlite3
from collections.abc import Callable, Coroutine, Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Literal, Protocol

from finance_agent import session_store
from finance_agent.screening.store import POOL_MAIN
from finance_agent.screening.store import POOL_MICROCAP as POOL_MICROCAP
from finance_agent.sessions import lifecycle

logger = logging.getLogger("finance_agent.screening.dispatch")

DispatchOutcome = Literal["queued", "skipped", "session_failed", "dispatch_failed"]


@dataclass(frozen=True)
class DispatchCandidate:
    """单个待派发标的；池账本只用 symbol，研报账本另用 doc_key。"""

    symbol: str
    display_name: str
    source: str | None = None
    doc_key: str | None = None


@dataclass(frozen=True)
class DispatchResult:
    outcome: DispatchOutcome
    session_id: str = ""
    error: str | None = None


class DispatchLedger(Protocol):
    """派发台账 adapter 接口（池/研报各一实现）。"""

    def lookup(self, candidate: DispatchCandidate) -> dict[str, Any] | None: ...

    def allows_dispatch(self, existing: dict[str, Any] | None) -> bool: ...

    def mark_queued(self, candidate: DispatchCandidate, session_id: str) -> None: ...

    def mark_session_failed(self, candidate: DispatchCandidate, error: str) -> None: ...

    def mark_dispatch_failed(
        self, candidate: DispatchCandidate, session_id: str, error: str
    ) -> None: ...


# ── 池分析运行行（原 pool_analysis 台账，存储/对账归此）──────────────────────

_POOL_SCHEMA = """
CREATE TABLE IF NOT EXISTS pool_analysis_runs (
  trade_date TEXT NOT NULL,
  symbol TEXT NOT NULL,
  session_id TEXT NOT NULL,
  status TEXT NOT NULL,
  error TEXT,
  pool TEXT NOT NULL DEFAULT 'main',
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  PRIMARY KEY (trade_date, symbol)
)
"""

_POOL_RUNS_COLUMN_MIGRATIONS: tuple[tuple[str, str], ...] = (
    ("pool", "ALTER TABLE pool_analysis_runs ADD COLUMN pool TEXT NOT NULL DEFAULT 'main'"),
)


def _screening_db_path(db_path: str | Path | None = None) -> Path:
    return Path(db_path) if db_path else Path(os.getenv("SCREENING_DB_PATH", "data/screening.db"))


def open_screening_db(db_path: str | Path | None = None) -> sqlite3.Connection:
    path = _screening_db_path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, check_same_thread=False, timeout=15.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=15000")
    return conn


def _now_iso() -> str:
    return datetime.now().isoformat()


def _now_seconds() -> str:
    return datetime.now().isoformat(timespec="seconds")


def init_pool_analysis_runs(db_path: str | Path | None = None) -> None:
    conn = open_screening_db(db_path)
    try:
        conn.execute("PRAGMA journal_mode=WAL")  # 连接纪律：journal 只在 init 设置（#515）
        conn.execute(_POOL_SCHEMA)
        columns = {row[1] for row in conn.execute("PRAGMA table_info(pool_analysis_runs)")}
        for name, ddl in _POOL_RUNS_COLUMN_MIGRATIONS:
            if name not in columns:
                conn.execute(ddl)
        conn.commit()
    finally:
        conn.close()


def record_pool_analysis_run(
    trade_date: str,
    symbol: str,
    session_id: str,
    status: str = "queued",
    error: str | None = None,
    *,
    pool: str = POOL_MAIN,
    db_path: str | Path | None = None,
) -> None:
    """写入/更新一条自动分析运行行（同 (trade_date, symbol) 幂等 upsert）。

    ON CONFLICT 更新不含 ``pool``——首次写入后归属不变，防重派改池。
    """
    init_pool_analysis_runs(db_path)
    now = _now_iso()
    conn = open_screening_db(db_path)
    try:
        conn.execute(
            """
            INSERT INTO pool_analysis_runs
                (trade_date, symbol, session_id, status, error, pool, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(trade_date, symbol) DO UPDATE SET
                session_id = excluded.session_id,
                status = excluded.status,
                error = excluded.error,
                updated_at = excluded.updated_at
            """,
            (trade_date, symbol, session_id, status, error, pool, now, now),
        )
        conn.commit()
    finally:
        conn.close()


def get_pool_analysis_run(
    trade_date: str, symbol: str, *, db_path: str | Path | None = None
) -> dict[str, Any] | None:
    init_pool_analysis_runs(db_path)
    conn = open_screening_db(db_path)
    try:
        row = conn.execute(
            "SELECT trade_date, symbol, session_id, status, error, pool, created_at, updated_at "
            "FROM pool_analysis_runs WHERE trade_date = ? AND symbol = ?",
            (trade_date, symbol),
        ).fetchone()
    finally:
        conn.close()
    return dict(row) if row else None


def get_pool_by_session(session_id: str, *, db_path: str | Path | None = None) -> str | None:
    """按会话 id 反查运行行池归属（add-microcap-lane-analysis T2）。"""
    init_pool_analysis_runs(db_path)
    conn = open_screening_db(db_path)
    try:
        row = conn.execute(
            "SELECT pool FROM pool_analysis_runs WHERE session_id = ? "
            "ORDER BY updated_at DESC LIMIT 1",
            (str(session_id or "").strip(),),
        ).fetchone()
    finally:
        conn.close()
    return str(row["pool"]) if row else None


def list_pool_analysis_runs(
    trade_date: str,
    *,
    pool: str | None = None,
    db_path: str | Path | None = None,
) -> list[dict[str, Any]]:
    init_pool_analysis_runs(db_path)
    sql = (
        "SELECT trade_date, symbol, session_id, status, error, pool, created_at, updated_at "
        "FROM pool_analysis_runs WHERE trade_date = ?"
    )
    params: list[str] = [trade_date]
    if pool is not None:
        sql += " AND pool = ?"
        params.append(pool)
    sql += " ORDER BY symbol"
    conn = open_screening_db(db_path)
    try:
        rows = conn.execute(sql, tuple(params)).fetchall()
    finally:
        conn.close()
    return [dict(row) for row in rows]


# 会话终态 → 运行行状态的映射（对账用；在跑态不在映射内、保持原行状态）
_SESSION_TERMINAL_STATUS: dict[str, str] = {
    "completed": "completed",
    "failed": "failed",
    "interrupted": "failed",
}


def reconcile_pool_analysis_runs(
    trade_date: str | None = None,
    *,
    db_path: str | Path | None = None,
    get_session_fn: Callable[[str], dict[str, Any] | None] | None = None,
) -> int:
    """把已终结会话的终态回写到 ``pool_analysis_runs`` 行，返回回写行数。"""
    session_reader = get_session_fn or session_store.get_session
    healed = 0
    try:
        if trade_date is None:
            init_pool_analysis_runs(db_path)
            conn = open_screening_db(db_path)
            try:
                rows = [
                    dict(r)
                    for r in conn.execute(
                        "SELECT trade_date, symbol, session_id, status, pool"
                        " FROM pool_analysis_runs"
                    ).fetchall()
                ]
            finally:
                conn.close()
        else:
            rows = list_pool_analysis_runs(trade_date, db_path=db_path)
        for row in rows:
            if row["status"] not in ("queued", "dispatch_failed"):
                continue
            session_id = str(row["session_id"] or "")
            if not session_id:
                continue
            session = session_reader(session_id)
            if session is None:
                continue
            mapped = _SESSION_TERMINAL_STATUS.get(str(session.get("status") or ""))
            if mapped is None:
                continue
            error = str(session.get("failure_reason") or "") or None if mapped == "failed" else None
            run_day = str(row["trade_date"])
            record_pool_analysis_run(
                run_day, row["symbol"], session_id, mapped, error, db_path=db_path
            )
            if mapped == "completed":
                try:
                    _record_completed_verdict(
                        run_day,
                        str(row["symbol"]),
                        session_id,
                        session=session,
                        pool=str(row.get("pool") or "main"),
                        db_path=db_path,
                    )
                except Exception:  # noqa: BLE001 - 前向记账失败不阻断对账
                    logger.warning("池分析裁决前向记账失败（忽略）", exc_info=True)
            healed += 1
    except Exception:  # noqa: BLE001 - 对账失败不阻断编排
        logger.exception("池分析运行行对账失败（忽略）")
        return healed
    if healed:
        logger.warning("池分析运行行对账回写 %d 条（%s）", healed, trade_date)
    return healed


def _record_completed_verdict(
    run_day: str,
    symbol: str,
    session_id: str,
    *,
    session: dict[str, Any],
    pool: str,
    db_path: str | Path | None,
) -> None:
    """已完成池分析会话 → 前向记账行（终稿 buy → pass；其余 → reject）。"""
    import json

    raw = session.get("final_trade_decision")
    decision = (json.loads(raw) if raw.strip() else None) if isinstance(raw, str) else raw
    if not isinstance(decision, dict) or not decision.get("action"):
        return
    from finance_agent.screening.store import list_selection_pool
    from finance_agent.screening.verdict_forward import record_verdict_forward

    meta: dict[str, Any] = {}
    try:
        pool_rows = list_selection_pool(run_day, db_path=db_path, pool=pool)
        meta = next((r for r in pool_rows if str(r.get("symbol")) == str(symbol)), {})
    except Exception:  # noqa: BLE001 - 池行不可得：rank/在榜天数留空不阻断
        meta = {}
    record_verdict_forward(
        run_day,
        symbol,
        pool=pool,
        rank=meta.get("rank"),
        consecutive_days=meta.get("consecutive_days"),
        action=str(decision["action"]),
        session_id=session_id,
        db_path=db_path,
    )


def project_pool_dispatch_rows(
    raw_rows: Iterable[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    """daily_brief 读投影：库内 ``queued`` 是派发状态，对外命名 ``enqueued``。"""
    return [
        {
            "symbol": row.get("symbol"),
            "session_id": row.get("session_id"),
            "dispatch_status": ("enqueued" if row.get("status") == "queued" else row.get("status")),
            "error": row.get("error"),
        }
        for row in raw_rows
    ]


class PoolDispatchLedger:
    """池分析运行台账 adapter：queued/completed 跳过，其余（含失败行）允许重派。"""

    def __init__(
        self,
        trade_date: str,
        pool: str = POOL_MAIN,
        *,
        db_path: str | Path | None = None,
    ) -> None:
        self.trade_date = trade_date
        self.pool = pool
        self.db_path = db_path

    def lookup(self, candidate: DispatchCandidate) -> dict[str, Any] | None:
        return get_pool_analysis_run(self.trade_date, candidate.symbol, db_path=self.db_path)

    def allows_dispatch(self, existing: dict[str, Any] | None) -> bool:
        return not (existing is not None and existing.get("status") in ("queued", "completed"))

    def mark_queued(self, candidate: DispatchCandidate, session_id: str) -> None:
        record_pool_analysis_run(
            self.trade_date,
            candidate.symbol,
            session_id,
            "queued",
            None,
            pool=self.pool,
            db_path=self.db_path,
        )

    def mark_session_failed(self, candidate: DispatchCandidate, error: str) -> None:
        record_pool_analysis_run(
            self.trade_date,
            candidate.symbol,
            "",
            "session_failed",
            error,
            pool=self.pool,
            db_path=self.db_path,
        )

    def mark_dispatch_failed(
        self, candidate: DispatchCandidate, session_id: str, error: str
    ) -> None:
        record_pool_analysis_run(
            self.trade_date,
            candidate.symbol,
            session_id,
            "dispatch_failed",
            error,
            pool=self.pool,
            db_path=self.db_path,
        )


# ── 研报触发台账（原 report_trigger 两函数，保留 upsert / COALESCE）──────────

_REPORT_SCHEMA = """
CREATE TABLE IF NOT EXISTS report_analysis_runs (
  doc_key    TEXT NOT NULL,
  symbol     TEXT NOT NULL,
  session_id TEXT,
  status     TEXT NOT NULL,
  reason     TEXT,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  PRIMARY KEY (doc_key, symbol)
)
"""


def init_report_analysis_runs(db_path: str | Path | None = None) -> None:
    conn = open_screening_db(db_path)
    try:
        conn.execute("PRAGMA journal_mode=WAL")  # 连接纪律：journal 只在 init 设置（#515）
        conn.execute(_REPORT_SCHEMA)
        conn.commit()
    finally:
        conn.close()


def record_report_analysis_run(
    doc_key: str,
    symbol: str,
    session_id: str | None,
    status: str,
    reason: str | None,
    *,
    db_path: str | Path | None = None,
) -> None:
    init_report_analysis_runs(db_path)
    now = _now_seconds()
    conn = open_screening_db(db_path)
    try:
        conn.execute(
            """
            INSERT INTO report_analysis_runs (
              doc_key, symbol, session_id, status, reason, created_at, updated_at
            ) VALUES (?,?,?,?,?,?,?)
            ON CONFLICT(doc_key, symbol) DO UPDATE SET
              session_id=COALESCE(excluded.session_id, report_analysis_runs.session_id),
              status=excluded.status,
              reason=excluded.reason,
              updated_at=excluded.updated_at
            """,
            (doc_key, symbol, session_id, status, reason, now, now),
        )
        conn.commit()
    finally:
        conn.close()


def get_report_analysis_run(
    doc_key: str, symbol: str, *, db_path: str | Path | None = None
) -> dict[str, Any] | None:
    init_report_analysis_runs(db_path)
    conn = open_screening_db(db_path)
    try:
        row = conn.execute(
            "SELECT * FROM report_analysis_runs WHERE doc_key=? AND symbol=?",
            (doc_key, symbol),
        ).fetchone()
    finally:
        conn.close()
    return dict(row) if row else None


def report_dispatch_snapshot(
    day: str,
    *,
    doc_keys: list[str] | None = None,
    db_path: str | Path | None = None,
) -> dict[str, int]:
    """超时回退快照：当日研报触发表的已落库条数与 queued 数（可按 doc_keys 过滤）。"""
    init_report_analysis_runs(db_path)
    conn = open_screening_db(db_path)
    try:
        sql = "SELECT status FROM report_analysis_runs WHERE substr(created_at, 1, 10) = ?"
        params: list[Any] = [day]
        if doc_keys:
            placeholders = ",".join("?" for _ in doc_keys)
            sql += f" AND doc_key IN ({placeholders})"
            params.extend(doc_keys)
        rows = conn.execute(sql, tuple(params)).fetchall()
    finally:
        conn.close()
    queued = sum(1 for row in rows if row[0] == "queued")
    return {"dispatched_so_far": len(rows), "queued": queued}


class ReportDispatchLedger:
    """研报触发表 adapter：仅 ``dispatch_failed``（或新行）放行，其余跳过。"""

    def __init__(
        self,
        *,
        db_path: str | Path | None = None,
        screening_db_path: str | Path | None = None,
    ) -> None:
        self.db_path = db_path if db_path is not None else screening_db_path
        # 兼容调用方 naming（与 ReportDispatchLedger(screening_db_path=...) 两写法）
        self.screening_db_path = self.db_path

    def lookup(self, candidate: DispatchCandidate) -> dict[str, Any] | None:
        return get_report_analysis_run(
            candidate.doc_key or "", candidate.symbol, db_path=self.db_path
        )

    def allows_dispatch(self, existing: dict[str, Any] | None) -> bool:
        return existing is None or existing.get("status") == "dispatch_failed"

    def mark_queued(self, candidate: DispatchCandidate, session_id: str) -> None:
        record_report_analysis_run(
            candidate.doc_key or "",
            candidate.symbol,
            session_id,
            "queued",
            None,
            db_path=self.db_path,
        )

    def mark_session_failed(self, candidate: DispatchCandidate, error: str) -> None:
        record_report_analysis_run(
            candidate.doc_key or "",
            candidate.symbol,
            "",
            "session_failed",
            error,
            db_path=self.db_path,
        )

    def mark_dispatch_failed(
        self, candidate: DispatchCandidate, session_id: str, error: str
    ) -> None:
        record_report_analysis_run(
            candidate.doc_key or "",
            candidate.symbol,
            session_id,
            "dispatch_failed",
            error,
            db_path=self.db_path,
        )


# ── 单候选派发 primitive ─────────────────────────────────────────────────────


def dispatch_candidate(
    candidate: DispatchCandidate,
    ledger: DispatchLedger,
    *,
    enqueue: Callable[[str, str], bool] | None,
) -> DispatchResult:
    """单标的一次派发：跳过去重 → begin_analysis → 落状态 → enqueue → 回写结果。"""
    existing = ledger.lookup(candidate)
    if not ledger.allows_dispatch(existing):
        return DispatchResult(
            outcome="skipped",
            session_id=str(existing.get("session_id") or "") if existing else "",
        )
    try:
        session_id = lifecycle.begin_analysis(
            display_name=candidate.display_name,
            user_message=f"对 {candidate.symbol} 进行深度分析",
            stock_code=candidate.symbol,
            source=candidate.source,
        )
    except Exception as exc:  # noqa: BLE001 - 单标的建会话失败不阻断整批
        logger.exception("自动分析建会话失败 %s", candidate.symbol)
        ledger.mark_session_failed(candidate, str(exc))
        return DispatchResult(outcome="session_failed", error=str(exc))

    # 建会话即占位（queued）；失败路径再覆写为 dispatch_failed，
    # 保留 report_trigger 既有「先 queued 后投递」不留空窗的语义。
    ledger.mark_queued(candidate, session_id)
    if enqueue is None:
        error = "enqueue unavailable"
        ledger.mark_dispatch_failed(candidate, session_id, error)
        return DispatchResult(outcome="dispatch_failed", session_id=session_id, error=error)
    try:
        dispatched = bool(enqueue(candidate.symbol, session_id))
    except Exception as exc:  # noqa: BLE001 - 入队失败留痕，补跑重派走全新会话
        logger.exception("自动分析入队失败 %s", candidate.symbol)
        ledger.mark_dispatch_failed(candidate, session_id, str(exc))
        return DispatchResult(outcome="dispatch_failed", session_id=session_id, error=str(exc))
    if not dispatched:
        error = "enqueue returned false"
        ledger.mark_dispatch_failed(candidate, session_id, error)
        return DispatchResult(outcome="dispatch_failed", session_id=session_id, error=error)
    return DispatchResult(outcome="queued", session_id=session_id)


# ── 调度线程 → 主循环 超时/宽限桥接 ───────────────────────────────────────────

DISPATCH_GRACE_DEFAULT_SECONDS = 120.0
POOL_DISPATCH_GRACE_ENV = "AUTO_POOL_DISPATCH_GRACE_SECONDS"
REPORT_TRIGGER_DISPATCH_GRACE_ENV = "REPORT_TRIGGER_DISPATCH_GRACE_SECONDS"


def resolve_dispatch_grace(
    grace: float | None,
    *,
    env_name: str,
    default: float = DISPATCH_GRACE_DEFAULT_SECONDS,
) -> float:
    """宽限窗口秒数：显式参数优先；env 非数值/负数 WARN 回退默认。"""
    if grace is not None:
        return max(0.0, float(grace))
    raw = os.getenv(env_name)
    if raw is None:
        return default
    try:
        value = float(raw)
    except (TypeError, ValueError):
        logger.warning("%s 非法（%r），回退 %s", env_name, raw, default)
        return default
    if value < 0:
        logger.warning("%s<0，回退 %s", env_name, default)
        return default
    return value


@dataclass(frozen=True)
class DispatchBridgeResult:
    summary: dict[str, Any] | None
    grace_seconds: float


def run_dispatch_on_loop(
    loop: asyncio.AbstractEventLoop | None,
    coro_factory: Callable[[], Coroutine[Any, Any, dict[str, Any]]],
    *,
    timeout: float,
    grace: float | None,
    grace_env: str,
    grace_default: float,
    label: str,
) -> DispatchBridgeResult:
    """把派发协程投到主循环并等待交付；超时后先等宽限窗口取回真实摘要。

    超时 ≠ 派发失败：宽限窗口内完成 → 返回 prepare 真实摘要并标
    ``delivered_after_timeout``；仍取不到 → ``summary=None``，调用方查台账快照
    如实披露 ``timeout_partial``（不 cancel 丢结果；cancel 仅在所有等待耗尽后尽力）。
    """
    if loop is None or loop.is_closed():
        raise RuntimeError(f"主事件循环不可用：{label}只能在后端进程内触发")
    future = asyncio.run_coroutine_threadsafe(coro_factory(), loop)
    try:
        return DispatchBridgeResult(future.result(timeout=timeout), 0.0)
    except TimeoutError:
        pass
    grace_seconds = resolve_dispatch_grace(grace, env_name=grace_env, default=grace_default)
    if grace_seconds > 0:
        try:
            summary = future.result(timeout=grace_seconds)
        except TimeoutError:
            summary = None
        if summary is not None:
            summary["delivered_after_timeout"] = True
            logger.warning(
                "%s派发交付超时（%.0fs）后 %.0fs 内完成：status=%s started=%s；"
                "摘要按 prepare 真实结果披露",
                label,
                timeout,
                grace_seconds,
                summary.get("status"),
                summary.get("started"),
            )
            return DispatchBridgeResult(summary, grace_seconds)
    future.cancel()
    return DispatchBridgeResult(None, grace_seconds)
