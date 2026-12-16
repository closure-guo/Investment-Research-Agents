"""predictions 数据模型(add-track-record):append-only + 冻结字段守卫 + decision_log 迁移。

与 outcome/store.py 同款 SQLite(WAL + busy_timeout 短连接),db_path 调用期注入。
冻结铁律:方向/入场价/快照/创建时间写入后不可改;判定结果只经 update_prediction_status
更新 status/resolved_at/exit_price/raw_return/excess_return/resolution_rule/
avoidance_status/settle_entry_price。
"""

from __future__ import annotations

import contextlib
import json
import math
import os
import sqlite3
import statistics
import uuid
from datetime import date, datetime
from pathlib import Path
from typing import Any

from finance_agent.outcome.track_record.judgment import (
    DEFAULT_HORIZON_DAYS,
    MAX_HORIZON_DAYS,
    direction_for_action,
)

PREDICTIONS_DDL = """
CREATE TABLE IF NOT EXISTS predictions (
  prediction_id     TEXT PRIMARY KEY,
  source_type       TEXT NOT NULL CHECK (source_type IN ('backtest','live')),
  symbol            TEXT NOT NULL,
  symbol_name       TEXT,
  direction         TEXT NOT NULL CHECK (direction IN ('long','short','neutral')),
  entry_price       REAL,
  target_price      REAL,
  horizon_days      INTEGER NOT NULL DEFAULT 20,
  confidence        REAL CHECK (confidence BETWEEN 0 AND 1),
  benchmark         TEXT NOT NULL DEFAULT '000300.SH',
  rationale_snapshot TEXT NOT NULL,
  langfuse_trace_id TEXT,
  status            TEXT NOT NULL DEFAULT 'open',
  created_at        TEXT NOT NULL,
  resolved_at       TEXT,
  exit_price        REAL,
  raw_return        REAL,
  excess_return     REAL,
  resolution_rule   TEXT,
  avoidance_status  TEXT,
  settle_entry_price REAL,
  neutral_band_used REAL,
  updated_at        TEXT NOT NULL,
  version_seq       INTEGER,
  snapshot_hash     TEXT,
  session_id        TEXT,
  lane              TEXT NOT NULL DEFAULT 'main',
  trigger_high      REAL,
  trigger_low       REAL,
  avoidance_basis   TEXT,
  analysis_track    TEXT,
  market_cap        REAL
);
CREATE INDEX IF NOT EXISTS idx_predictions_status ON predictions(status);
CREATE INDEX IF NOT EXISTS idx_predictions_symbol ON predictions(symbol);
"""

PREDICTIONS_STATUSES = (
    "open",
    "resolved_win",
    "resolved_loss",
    "resolved_neutral",
    # neutral 回避判定的生命周期终态（结果本身在 avoidance_status 列）
    "avoidance",
    "unresolvable",
    # 同日重复观点关闭终态（add-prediction-pool-integrity）：无结算读数、不计统计分母
    "duplicate_of_day",
    # fix-analysis-pipeline-gaps 2.x：零持仓 superseded 终态（入场日=退出日，无结算读数）
    "not_held",
)
# fix-analysis-pipeline-gaps 4.x：回避依据分桶的样本门槛（桶内已判定数 < 门槛 → 正确率 null）
AVOIDANCE_BASIS_MIN_SETTLED = int(__import__("os").getenv("AVOIDANCE_BASIS_MIN_SETTLED", "10"))

_FROZEN_FIELDS = (
    "direction",
    "entry_price",
    "target_price",
    "rationale_snapshot",
    "created_at",
    "source_type",
    "symbol",
    # add-watch-trigger-tracking：写入即冻结的快照字段（改 attempts → FrozenFieldError）
    "session_id",
    "trigger_high",
    "trigger_low",
    # fix-analysis-pipeline-gaps 4.x：回避依据入库即冻结
    "avoidance_basis",
    # fix-analysis-pipeline-gaps 5.x：分析轨道入库即冻结
    "analysis_track",
    # fix-analysis-pipeline-gaps 6.x：入库冻结市值（亿元）
    "market_cap",
)
_MUTABLE_FIELDS = (
    "status",
    "resolved_at",
    "exit_price",
    "raw_return",
    "excess_return",
    "resolution_rule",
    "updated_at",
    "avoidance_status",
    "settle_entry_price",
    # update-outcome-band-volatility-scaled：判定所用中性带（切点起落库）
    "neutral_band_used",
)


class FrozenFieldError(Exception):
    """尝试修改冻结字段(append-only 铁律)。"""


def _default_db_path() -> Path:
    return Path(os.getenv("SESSIONS_DB_PATH", "data/sessions.db"))


def _connect(db_path: str | Path | None) -> sqlite3.Connection:
    path = Path(db_path) if db_path else _default_db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, check_same_thread=False, timeout=15.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=15000")
    return conn


def init_predictions(db_path: str | Path | None = None) -> None:
    conn = _connect(db_path)
    conn.execute("PRAGMA journal_mode=WAL")  # 连接纪律：journal 只在 init 设置（#515）
    try:
        conn.executescript(PREDICTIONS_DDL)
        conn.commit()
    finally:
        conn.close()


# ── add-track-record-stage-b：盯市/净值/日批指标 三表（幂等 DDL）──
TRACK_RECORD_EXTRA_DDL = """
CREATE TABLE IF NOT EXISTS daily_marks (
  mark_id          TEXT PRIMARY KEY,
  prediction_id    TEXT NOT NULL,
  mark_date        TEXT NOT NULL,
  mark_price       REAL,
  cum_return       REAL,
  cum_excess       REAL,
  benchmark_price  REAL,
  UNIQUE(prediction_id, mark_date)
);
CREATE INDEX IF NOT EXISTS idx_daily_marks_pred ON daily_marks(prediction_id);
CREATE INDEX IF NOT EXISTS idx_daily_marks_date ON daily_marks(mark_date);

CREATE TABLE IF NOT EXISTS equity_curve (
  curve_date    TEXT PRIMARY KEY,
  agent_nav     REAL NOT NULL,
  benchmark_nav REAL,
  daily_return  REAL,
  trades_count  INTEGER
);

CREATE TABLE IF NOT EXISTS agent_metrics_daily (
  metric_date   TEXT PRIMARY KEY,
  sample_size   INTEGER NOT NULL DEFAULT 0,
  settled       INTEGER NOT NULL DEFAULT 0,
  win_rate      REAL,
  avg_excess    REAL,
  annual_return REAL,
  volatility    REAL,
  sharpe        REAL,
  max_drawdown  REAL,
  risk_score    INTEGER,
  risk_label    TEXT,
  beta          REAL,
  jensen_alpha  REAL,
  segment_json  TEXT NOT NULL DEFAULT '{}'
);

-- ── add-track-record-stage-c ──
CREATE TABLE IF NOT EXISTS agents (
  agent_id          TEXT PRIMARY KEY,
  model_version     TEXT NOT NULL,
  strategy_version  TEXT,
  version_seq       INTEGER NOT NULL,
  retired_at        TEXT,
  created_at        TEXT NOT NULL,
  note              TEXT,
  UNIQUE(version_seq)
);

CREATE TABLE IF NOT EXISTS audit_log (
  log_id        INTEGER PRIMARY KEY AUTOINCREMENT,
  prediction_id TEXT NOT NULL,
  action        TEXT NOT NULL,
  old_status    TEXT,
  new_status    TEXT,
  detail        TEXT,
  source        TEXT,
  created_at    TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_audit_pred ON audit_log(prediction_id);

-- ── add-index-performance-compare ──
CREATE TABLE IF NOT EXISTS index_closes (
  index_code TEXT NOT NULL,
  trade_date TEXT NOT NULL,
  close      REAL NOT NULL,
  PRIMARY KEY (index_code, trade_date)
);

-- ── update-risk-free-rate-source ──
CREATE TABLE IF NOT EXISTS risk_free_rates (
  rate_date TEXT PRIMARY KEY,
  rate      REAL NOT NULL,
  source    TEXT NOT NULL
);
"""


def init_track_record_tables(db_path: str | Path | None = None) -> None:
    """建 predictions（若缺）与全部 stage-b/c 表；幂等，可重复调用。"""
    conn = _connect(db_path)
    conn.execute("PRAGMA journal_mode=WAL")  # 连接纪律：journal 只在 init 设置（#515）
    try:
        conn.executescript(PREDICTIONS_DDL)
        conn.executescript(TRACK_RECORD_EXTRA_DDL)
        _migrate_stage_c_columns(conn)
        _migrate_settlement_contract_columns(conn)
        _migrate_band_caliber_columns(conn)
        _migrate_metrics_beta_alpha_columns(conn)
        _migrate_trigger_tracking_columns(conn)
        _migrate_lane_column(conn)
        _migrate_agent_epoch_column(conn)
        _migrate_avoidance_basis_column(conn)
        _migrate_analysis_track_column(conn)
        _migrate_market_cap_column(conn)
        conn.commit()
    finally:
        conn.close()


# stages-c 迁移列：旧库 ALTER TABLE 补列（幂等：先查 PRAGMA table_info）
_STAGE_C_COLUMNS = (
    ("version_seq", "ALTER TABLE predictions ADD COLUMN version_seq INTEGER"),
    ("snapshot_hash", "ALTER TABLE predictions ADD COLUMN snapshot_hash TEXT"),
)


def _migrate_stage_c_columns(conn: sqlite3.Connection) -> None:
    cols = {r[1] for r in conn.execute("PRAGMA table_info(predictions)").fetchall()}
    for col, ddl in _STAGE_C_COLUMNS:
        if col not in cols:
            conn.execute(ddl)


# ── update-decision-settlement-contract：回避判定 + 派生结算入场价（幂等迁移）──
_SETTLEMENT_CONTRACT_COLUMNS = (
    ("avoidance_status", "ALTER TABLE predictions ADD COLUMN avoidance_status TEXT"),
    ("settle_entry_price", "ALTER TABLE predictions ADD COLUMN settle_entry_price REAL"),
)


def _migrate_settlement_contract_columns(conn: sqlite3.Connection) -> None:
    cols = {r[1] for r in conn.execute("PRAGMA table_info(predictions)").fetchall()}
    for col, ddl in _SETTLEMENT_CONTRACT_COLUMNS:
        if col not in cols:
            conn.execute(ddl)


# ── update-outcome-band-volatility-scaled：判定所用中性带落库（幂等迁移）──
# 切点前已结算行该列为 NULL（按产出时口径 = 固定 2% 解释），SHALL NOT 回填。
_BAND_CALIBER_COLUMNS = (
    ("neutral_band_used", "ALTER TABLE predictions ADD COLUMN neutral_band_used REAL"),
)


def _migrate_band_caliber_columns(conn: sqlite3.Connection) -> None:
    cols = {r[1] for r in conn.execute("PRAGMA table_info(predictions)").fetchall()}
    for col, ddl in _BAND_CALIBER_COLUMNS:
        if col not in cols:
            conn.execute(ddl)


# ── add-portfolio-beta-alpha:指标快照 β/α 列(幂等迁移)──
_METRICS_BETA_ALPHA_COLUMNS = (
    ("beta", "ALTER TABLE agent_metrics_daily ADD COLUMN beta REAL"),
    ("jensen_alpha", "ALTER TABLE agent_metrics_daily ADD COLUMN jensen_alpha REAL"),
)


def _migrate_metrics_beta_alpha_columns(conn: sqlite3.Connection) -> None:
    cols = {r[1] for r in conn.execute("PRAGMA table_info(agent_metrics_daily)").fetchall()}
    for col, ddl in _METRICS_BETA_ALPHA_COLUMNS:
        if col not in cols:
            conn.execute(ddl)


# ── add-watch-trigger-tracking：session_id 会话关联 + watch 双向触发位列（幂等迁移）──
_TRIGGER_TRACKING_COLUMNS = (
    ("session_id", "ALTER TABLE predictions ADD COLUMN session_id TEXT"),
    ("trigger_high", "ALTER TABLE predictions ADD COLUMN trigger_high REAL"),
    ("trigger_low", "ALTER TABLE predictions ADD COLUMN trigger_low REAL"),
)


def _migrate_trigger_tracking_columns(conn: sqlite3.Connection) -> None:
    """补 session_id 关联列与 watch 触发位列（幂等：先查 PRAGMA table_info）。

    三列写入即冻结（见 _FROZEN_FIELDS）；存量行 NULL 不追溯回填。
    """
    cols = {r[1] for r in conn.execute("PRAGMA table_info(predictions)").fetchall()}
    for col, ddl in _TRIGGER_TRACKING_COLUMNS:
        if col not in cols:
            conn.execute(ddl)


# ── add-microcap-lane-analysis：predictions.lane 池归属列（幂等迁移）──
_LANE_COLUMN = (("lane", "ALTER TABLE predictions ADD COLUMN lane TEXT NOT NULL DEFAULT 'main'"),)


def _migrate_lane_column(conn: sqlite3.Connection) -> None:
    """补 lane 池归属列（幂等：先查 PRAGMA table_info）。

    存量行经列 DEFAULT 'main' 回填；新落库默认 main，microcap 会话由 ingest
    按会话反查池归属标注（反查失败回退 main，不阻断落库）。
    """
    cols = {r[1] for r in conn.execute("PRAGMA table_info(predictions)").fetchall()}
    for col, ddl in _LANE_COLUMN:
        if col not in cols:
            conn.execute(ddl)


# ── fix-analysis-pipeline-gaps 1.x：agents.effective_from 政策段起效日（幂等迁移）──
_AGENT_EPOCH_COLUMNS = (("effective_from", "ALTER TABLE agents ADD COLUMN effective_from TEXT"),)


def _migrate_agent_epoch_column(conn: sqlite3.Connection) -> None:
    """补 agents.effective_from（政策段起效日；幂等：先查 PRAGMA table_info）。

    存量 agents 行（旧 register_agent 登记）无 effective_from → 时间线回退 created_at 日期。
    """
    cols = {r[1] for r in conn.execute("PRAGMA table_info(agents)").fetchall()}
    for col, ddl in _AGENT_EPOCH_COLUMNS:
        if col not in cols:
            conn.execute(ddl)


# ── fix-analysis-pipeline-gaps 4.x：predictions.avoidance_basis 回避依据列（幂等迁移）──
_AVOIDANCE_BASIS_COLUMN = (
    ("avoidance_basis", "ALTER TABLE predictions ADD COLUMN avoidance_basis TEXT"),
)


def _migrate_avoidance_basis_column(conn: sqlite3.Connection) -> None:
    cols = {r[1] for r in conn.execute("PRAGMA table_info(predictions)").fetchall()}
    for col, ddl in _AVOIDANCE_BASIS_COLUMN:
        if col not in cols:
            conn.execute(ddl)


# ── fix-analysis-pipeline-gaps 5.x：predictions.analysis_track 分析轨道列（幂等迁移）──
_ANALYSIS_TRACK_COLUMN = (
    ("analysis_track", "ALTER TABLE predictions ADD COLUMN analysis_track TEXT"),
)


def _migrate_analysis_track_column(conn: sqlite3.Connection) -> None:
    cols = {r[1] for r in conn.execute("PRAGMA table_info(predictions)").fetchall()}
    for col, ddl in _ANALYSIS_TRACK_COLUMN:
        if col not in cols:
            conn.execute(ddl)


# ── fix-analysis-pipeline-gaps 6.x：predictions.market_cap 入库冻结市值（亿元）──
_MARKET_CAP_COLUMN = (("market_cap", "ALTER TABLE predictions ADD COLUMN market_cap REAL"),)


def _migrate_market_cap_column(conn: sqlite3.Connection) -> None:
    cols = {r[1] for r in conn.execute("PRAGMA table_info(predictions)").fetchall()}
    for col, ddl in _MARKET_CAP_COLUMN:
        if col not in cols:
            conn.execute(ddl)


def compute_snapshot_hash(rationale_snapshot: Any) -> str:
    """SHA-256(canonical JSON)。dict 递归排序键、ensure_ascii=False，稳定跨运行。"""
    import hashlib

    def _canon(v: Any) -> Any:
        if isinstance(v, dict):
            return {str(k): _canon(x) for k, x in sorted(v.items(), key=lambda kv: str(kv[0]))}
        if isinstance(v, list):
            return [_canon(x) for x in v]
        return v

    canonical = json.dumps(_canon(rationale_snapshot), ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


# ── agents：模型/策略版本登记与活跃版本（P6 分段封存）──
def register_agent(
    model_version: str,
    strategy_version: str | None = None,
    note: str | None = None,
    db_path: str | Path | None = None,
) -> dict[str, Any]:
    """登记新版本 agent：旧活跃版本 retired_at 落时间戳，新版本接任活跃。"""
    conn = _connect(db_path)
    try:
        now = datetime.now().isoformat()
        active = conn.execute("SELECT * FROM agents WHERE retired_at IS NULL").fetchone()
        if active is not None:
            conn.execute(
                "UPDATE agents SET retired_at=? WHERE agent_id=?", (now, active["agent_id"])
            )
        agent_id = f"ag_{uuid.uuid4().hex[:12]}"
        seq_row = conn.execute(
            "SELECT COALESCE(MAX(version_seq), 0) + 1 AS n FROM agents"
        ).fetchone()
        version_seq = int(seq_row["n"])
        conn.execute(
            """INSERT INTO agents (agent_id, model_version, strategy_version, version_seq,
                 retired_at, created_at, note)
               VALUES (?, ?, ?, ?, NULL, ?, ?)""",
            (agent_id, model_version, strategy_version, version_seq, now, note),
        )
        conn.commit()
        return {
            "agent_id": agent_id,
            "model_version": model_version,
            "strategy_version": strategy_version,
            "version_seq": version_seq,
            "retired_at": None,
            "created_at": now,
        }
    finally:
        conn.close()


def get_active_agent(db_path: str | Path | None = None) -> dict[str, Any] | None:
    conn = _connect(db_path)
    try:
        row = conn.execute("SELECT * FROM agents WHERE retired_at IS NULL").fetchone()  # noqa: S608
        return dict(row) if row else None
    except sqlite3.OperationalError:  # 空库/老库无 agents 表：按无登记如实返回
        return None
    finally:
        conn.close()


def list_agents(db_path: str | Path | None = None) -> list[dict[str, Any]]:
    conn = _connect(db_path)
    try:
        rows = conn.execute("SELECT * FROM agents ORDER BY version_seq ASC").fetchall()  # noqa: S608
        return [dict(r) for r in rows]
    except sqlite3.OperationalError:  # 空库/老库无 agents 表：按未登记政策段如实返回
        return []
    finally:
        conn.close()


def get_agent(version_seq: int, db_path: str | Path | None = None) -> dict[str, Any] | None:
    conn = _connect(db_path)
    try:
        row = conn.execute("SELECT * FROM agents WHERE version_seq=?", (version_seq,)).fetchone()
        return dict(row) if row else None
    except sqlite3.OperationalError:
        return None
    finally:
        conn.close()


# ── fix-analysis-pipeline-gaps 1.x：政策段（决策政策切换）登记与回填 ──
def register_policy_epoch(
    effective_from: str,
    model_version: str,
    strategy_version: str | None = None,
    note: str | None = None,
    db_path: str | Path | None = None,
) -> dict[str, Any]:
    """登记一个政策段：``effective_from``（YYYY-MM-DD）起生效的决策政策版本。

    与 ``register_agent`` 的区别：起效日是显式入参（可追溯登记历史切换点），
    旧活跃段 retired_at 落切换生效日而非登记此刻；``effective_from`` 必须严格
    晚于已登记的最新段起点（时间线单调，防回填歧义）。
    """
    try:
        normalized = date.fromisoformat(str(effective_from)).isoformat()
    except ValueError as exc:
        raise ValueError(f"effective_from 须为 YYYY-MM-DD: {effective_from!r}") from exc
    conn = _connect(db_path)
    try:
        existing = conn.execute(
            "SELECT version_seq, effective_from, created_at FROM agents ORDER BY version_seq"
        ).fetchall()
        starts = [_epoch_start(r) for r in existing]
        if starts and normalized <= max(starts):
            raise ValueError(
                f"effective_from {normalized} 必须晚于已登记的最新政策段起点 {max(starts)}"
            )
        now = datetime.now().isoformat()
        conn.execute("UPDATE agents SET retired_at=? WHERE retired_at IS NULL", (normalized,))
        seq_row = conn.execute(
            "SELECT COALESCE(MAX(version_seq), 0) + 1 AS n FROM agents"
        ).fetchone()
        version_seq = int(seq_row["n"])
        agent_id = f"ag_{uuid.uuid4().hex[:12]}"
        conn.execute(
            """INSERT INTO agents (agent_id, model_version, strategy_version, version_seq,
                 retired_at, created_at, note, effective_from)
               VALUES (?, ?, ?, ?, NULL, ?, ?, ?)""",
            (agent_id, model_version, strategy_version, version_seq, now, note, normalized),
        )
        conn.commit()
        return {
            "agent_id": agent_id,
            "model_version": model_version,
            "strategy_version": strategy_version,
            "version_seq": version_seq,
            "effective_from": normalized,
            "retired_at": None,
            "created_at": now,
            "note": note,
        }
    finally:
        conn.close()


def _epoch_start(row: Any) -> str:
    """政策段起点：effective_from 优先，存量缺列行回退 created_at 日期。"""
    return str(row["effective_from"] or str(row["created_at"] or "")[:10])


def _epoch_timeline(conn: sqlite3.Connection) -> list[tuple[str, int]]:
    rows = conn.execute(
        "SELECT version_seq, effective_from, created_at FROM agents ORDER BY version_seq ASC"
    ).fetchall()
    timeline = [(_epoch_start(r), int(r["version_seq"])) for r in rows]
    timeline.sort(key=lambda item: (item[0], item[1]))
    return timeline


def _epoch_for_date(timeline: list[tuple[str, int]], day: str) -> int | None:
    chosen = None
    for start, seq in timeline:
        if start <= day:
            chosen = seq
        else:
            break
    return chosen


def backfill_version_seq(
    *, dry_run: bool = False, db_path: str | Path | None = None
) -> dict[str, Any]:
    """按政策段时间线为 ``version_seq IS NULL`` 的存量观点回填归属（按 created_at 日期）。

    幂等：只补 NULL 行；已有 version_seq 且与时间线不一致的只计入 ``mismatched``，
    MUST NOT 改写。只写 version_seq 列与 audit_log（action=backfill_version_seq），
    MUST NOT 触碰冻结字段。dry_run 只出计划不写库。
    """
    conn = _connect(db_path)
    try:
        timeline = _epoch_timeline(conn)
        rows = conn.execute(
            "SELECT prediction_id, created_at, version_seq FROM predictions"
        ).fetchall()
        assigned: dict[str, int] = {}
        updates: list[tuple[int, str]] = []
        unassigned = 0
        mismatched = 0
        for r in rows:
            day = str(r["created_at"] or "")[:10]
            target = _epoch_for_date(timeline, day)
            current = r["version_seq"]
            if current is None:
                if target is None:
                    unassigned += 1
                    continue
                key = str(target)
                assigned[key] = assigned.get(key, 0) + 1
                updates.append((target, str(r["prediction_id"])))
            elif target is not None and int(current) != target:
                mismatched += 1
        if not dry_run and updates:
            now = datetime.now().isoformat()
            conn.executemany("UPDATE predictions SET version_seq=? WHERE prediction_id=?", updates)
            conn.executemany(
                """INSERT INTO audit_log (prediction_id, action, old_status, new_status,
                     detail, source, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)""",
                [
                    (
                        pid,
                        "backfill_version_seq",
                        None,
                        None,
                        f"version_seq -> {seq}",
                        "backfill",
                        now,
                    )
                    for seq, pid in updates
                ],
            )
            conn.commit()
        return {
            "dry_run": dry_run,
            "epochs": len(timeline),
            "assigned": dict(sorted(assigned.items(), key=lambda kv: int(kv[0]))),
            "updated": len(updates),
            "unassigned": unassigned,
            "mismatched": mismatched,
        }
    finally:
        conn.close()


def prediction_ids_not_in_version(version_seq: int, db_path: str | Path | None = None) -> set[str]:
    """不属于指定政策段的观点 id 集合（version_seq NULL 或异段）——净值/切片排除用。"""
    conn = _connect(db_path)
    try:
        rows = conn.execute(
            "SELECT prediction_id FROM predictions WHERE version_seq IS NULL OR version_seq<>?",
            (version_seq,),
        ).fetchall()
        return {str(r["prediction_id"]) for r in rows}
    finally:
        conn.close()


# ── audit_log：状态变更留痕（不可变事实流）──
def append_audit(
    prediction_id: str,
    action: str,
    *,
    old_status: str | None = None,
    new_status: str | None = None,
    detail: str | None = None,
    source: str = "system",
    db_path: str | Path | None = None,
) -> None:
    conn = _connect(db_path)
    try:
        conn.execute(
            """INSERT INTO audit_log (prediction_id, action, old_status, new_status,
                 detail, source, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (
                prediction_id,
                action,
                old_status,
                new_status,
                detail,
                source,
                datetime.now().isoformat(),
            ),
        )
        conn.commit()
    finally:
        conn.close()


def list_audit(prediction_id: str, db_path: str | Path | None = None) -> list[dict[str, Any]]:
    conn = _connect(db_path)
    try:
        rows = conn.execute(
            "SELECT * FROM audit_log WHERE prediction_id=? ORDER BY log_id ASC",
            (prediction_id,),
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def _hotdb_page_integrity() -> dict[str, str]:
    """热库页级校验（harden-sqlite-availability task 6，issue #515）。

    逐库 ``PRAGMA quick_check``（比 integrity_check 便宜一个量级）先行，非 ok
    再跑完整 ``integrity_check`` 取截断 detail；打开/查询异常同样按失败归类。
    返回 ``{库名: "ok" | 截断 detail}``。
    """
    from finance_agent.data import db_health

    results: dict[str, str] = {}
    for name, path in db_health.hot_db_paths().items():
        try:
            conn = sqlite3.connect(path, timeout=5.0)
            try:
                outcome = conn.execute("PRAGMA quick_check").fetchone()
                verdict = str(outcome[0]) if outcome else "no-result"
                if verdict != "ok":
                    full = conn.execute("PRAGMA integrity_check").fetchall()
                    verdict = "; ".join(str(row[0]) for row in full)[:200]
            finally:
                conn.close()
            results[name] = "ok" if verdict == "ok" else verdict
        except Exception as exc:  # noqa: BLE001 - 打不开/非库文件同为页级失败，归类留痕
            results[name] = str(exc)[:200]
    return results


def integrity_check(db_path: str | Path | None = None) -> dict[str, Any]:
    """快照哈希完整性校验 + 热库页级校验（issue #515）。

    哈希侧：逐条重算 rationale_snapshot 哈希比对 snapshot_hash；篡改（hash 不一致）
    不自动修复，写审计日志（action='integrity_mismatch'）并返回 mismatches 清单供
    告警。幂等：重复执行仅追加审计，不改数据。

    页级侧：对全部热库 ``PRAGMA quick_check``（design §3：先便宜的 quick_check，
    失败再跑完整 integrity_check 取截断 detail）。任一库非 ok → **抛 ``RuntimeError``
    （job 落 failed，错误串含库名与截断 detail）**；全 ok 时 summary 带
    ``databases: {库名: "ok"}``。
    """
    conn = _connect(db_path)
    try:
        rows = conn.execute(
            "SELECT prediction_id, rationale_snapshot, snapshot_hash, status FROM predictions"
        ).fetchall()  # noqa: S608
    finally:
        conn.close()

    mismatches: list[dict[str, Any]] = []
    for r in rows:
        expected = r["snapshot_hash"]
        if not expected:
            continue  # 旧数据无哈希列，不判篡改
        try:
            actual = compute_snapshot_hash(json.loads(r["rationale_snapshot"]))
        except (json.JSONDecodeError, TypeError):
            actual = compute_snapshot_hash(r["rationale_snapshot"])
        if actual != expected:
            mismatches.append(
                {"prediction_id": r["prediction_id"], "expected": expected, "actual": actual}
            )
            append_audit(
                r["prediction_id"],
                "integrity_mismatch",
                detail=f"期望 {expected[:12]}… 实际 {actual[:12]}…",
                source="integrity-check",
                db_path=db_path,
            )
    databases = _hotdb_page_integrity()
    bad = {name: detail for name, detail in databases.items() if detail != "ok"}
    if bad:
        raise RuntimeError(
            "integrity_check failed: "
            + "; ".join(f"{name}: {detail}" for name, detail in bad.items())
        )
    return {
        "checked": len(rows),
        "mismatches": mismatches,
        "mismatch_count": len(mismatches),
        "databases": databases,
    }


# ── daily_marks：盯市（upsert 幂等；同一 (prediction_id, mark_date) 覆盖重写）──
def insert_daily_mark(
    prediction_id: str,
    mark_date: str,
    mark_price: float | None = None,
    cum_return: float | None = None,
    cum_excess: float | None = None,
    benchmark_price: float | None = None,
    db_path: str | Path | None = None,
) -> None:
    conn = _connect(db_path)
    try:
        conn.execute(
            """INSERT INTO daily_marks (mark_id, prediction_id, mark_date, mark_price,
                 cum_return, cum_excess, benchmark_price)
               VALUES (?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(prediction_id, mark_date) DO UPDATE SET
                 mark_price=excluded.mark_price,
                 cum_return=excluded.cum_return,
                 cum_excess=excluded.cum_excess,
                 benchmark_price=excluded.benchmark_price""",
            (
                f"m_{prediction_id}_{mark_date}",
                prediction_id,
                mark_date,
                mark_price,
                cum_return,
                cum_excess,
                benchmark_price,
            ),
        )
        conn.commit()
    finally:
        conn.close()


def list_daily_marks(
    db_path: str | Path | None = None,
    prediction_id: str | None = None,
    limit: int | None = None,
) -> list[dict[str, Any]]:
    conn = _connect(db_path)
    try:
        sql = "SELECT * FROM daily_marks"  # noqa: S608 — 无外部拼接
        if prediction_id:
            sql += " WHERE prediction_id=?"
        sql += " ORDER BY mark_date ASC"
        if limit is not None:
            sql += " LIMIT ?"
        params: list[Any] = ([prediction_id] if prediction_id else []) + (
            [limit] if limit is not None else []
        )
        rows = conn.execute(sql, params).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def prediction_ids_by_direction(direction: str, db_path: str | Path | None = None) -> set[str]:
    """按方向取 prediction_id 集合（组合聚合排除 neutral 用，incident 032 根因 A）。"""
    conn = _connect(db_path)
    try:
        rows = conn.execute(
            "SELECT prediction_id FROM predictions WHERE direction=?", (direction,)
        ).fetchall()
        return {r["prediction_id"] for r in rows}
    finally:
        conn.close()


# ── equity_curve：组合净值（同日期覆盖；幂等）──
def upsert_equity_point(
    curve_date: str,
    agent_nav: float,
    benchmark_nav: float | None = None,
    daily_return: float | None = None,
    trades_count: int | None = None,
    db_path: str | Path | None = None,
) -> None:
    conn = _connect(db_path)
    try:
        conn.execute(
            """INSERT INTO equity_curve (curve_date, agent_nav, benchmark_nav, daily_return, trades_count)
               VALUES (?, ?, ?, ?, ?)
               ON CONFLICT(curve_date) DO UPDATE SET
                 agent_nav=excluded.agent_nav,
                 benchmark_nav=excluded.benchmark_nav,
                 daily_return=excluded.daily_return,
                 trades_count=excluded.trades_count""",
            (curve_date, agent_nav, benchmark_nav, daily_return, trades_count),
        )
        conn.commit()
    finally:
        conn.close()


def list_equity_curve(db_path: str | Path | None = None) -> list[dict[str, Any]]:
    conn = _connect(db_path)
    try:
        rows = conn.execute(
            "SELECT curve_date, agent_nav, benchmark_nav, daily_return, trades_count FROM equity_curve ORDER BY curve_date ASC"
        ).fetchall()  # noqa: S608
        return [dict(r) for r in rows]
    finally:
        conn.close()


_TRACK_RECORD_STATE_TABLES: tuple[str, ...] = (
    "predictions",
    "daily_marks",
    "equity_curve",
    "agent_metrics_daily",
    "index_closes",
)


def delete_all_track_record_state(db_path: str | Path | None = None) -> dict[str, int]:
    """清空战绩造数面五表（predictions/daily_marks/equity_curve/agent_metrics_daily/index_closes）。

    用途：TESTING seed 的 ``track_record_reset`` 全量复位——战绩页 E2E 套件（serial 单
    worker、专属库）中多个 spec 假设「库内只有自己造的行」，本地重跑若残留上一轮种子会
    令空态/行唯一类断言误红（2026-10-13 实测：残留 49 条 predictions 致 6 例失败）。
    CI 每次全新起库天然干净；本函数让本地复位与 CI 等价（由 config 的 globalSetup 调用）。

    **不动** agents/audit_log/risk_free_rates（非造数面，另有生命周期语义）；
    不删表结构（DELETE 行，幂等）。返回 {表名: 删除行数}。
    """
    conn = _connect(db_path)
    try:
        counts: dict[str, int] = {}
        for table in _TRACK_RECORD_STATE_TABLES:
            cursor = conn.execute(f"DELETE FROM {table}")  # noqa: S608 - 表名来自模块常量
            counts[table] = int(cursor.rowcount)
        conn.commit()
        return counts
    finally:
        conn.close()


def delete_all_equity_points(db_path: str | Path | None = None) -> int:
    """清空 equity_curve（add-paper-broker：TESTING seed 造数清理，供 E2E 复位）。

    仅清本表；predictions/index_closes 等其它造数面不涉（各 spec 的清理策略独立）。
    返回删除行数。
    """
    conn = _connect(db_path)
    try:
        cursor = conn.execute("DELETE FROM equity_curve")
        conn.commit()
        return int(cursor.rowcount)
    finally:
        conn.close()


# ── index_closes:指数收盘(add-index-performance-compare;展示层对比用,判定链不读)──
def upsert_index_closes(
    rows: list[tuple[str, str, float]],
    db_path: str | Path | None = None,
) -> int:
    """批量幂等写入指数收盘(INSERT OR REPLACE,单事务),返回写入行数。"""
    if not rows:
        return 0
    conn = _connect(db_path)
    try:
        conn.executemany(
            "INSERT OR REPLACE INTO index_closes (index_code, trade_date, close) VALUES (?, ?, ?)",
            rows,
        )
        conn.commit()
        return len(rows)
    finally:
        conn.close()


def list_index_closes(
    index_code: str,
    end: str | None = None,
    db_path: str | Path | None = None,
) -> list[dict[str, Any]]:
    """按指数读收盘序列(trade_date ASC),end 为含右边界;无 start(基期回退需全历史)。"""
    conn = _connect(db_path)
    try:
        if end is None:
            cur = conn.execute(
                "SELECT index_code, trade_date, close FROM index_closes"
                " WHERE index_code = ? ORDER BY trade_date ASC",
                (index_code,),
            )
        else:
            cur = conn.execute(
                "SELECT index_code, trade_date, close FROM index_closes"
                " WHERE index_code = ? AND trade_date <= ? ORDER BY trade_date ASC",
                (index_code, end),
            )
        return [dict(r) for r in cur.fetchall()]
    finally:
        conn.close()


def prediction_symbols(db_path: str | Path | None = None) -> dict[str, str]:
    """prediction_id → symbol 映射(组合聚合按标的去重用,§1.12② 2026-11-04 修订)。"""
    conn = _connect(db_path)
    try:
        rows = conn.execute("SELECT prediction_id, symbol FROM predictions").fetchall()
        return {str(r["prediction_id"]): str(r["symbol"]) for r in rows}
    finally:
        conn.close()


# ── 组合构成披露(add-track-record-caliber-disclosure;只读计数,不改任何聚合)──
def count_directional_views(
    start: str,
    end: str,
    db_path: str | Path | None = None,
) -> dict[str, int]:
    """窗口内有盯市记录的方向性观点数(按方向拆分,去重)。

    口径与净值聚合对齐:daily_marks.mark_date ∈ [start, end]、direction ∈
    {long, short}、排除 status='duplicate_of_day'(重复观点不进组合)。
    neutral 不计——它本来就不进组合仓位,披露里单列为「不计入」。
    """
    conn = _connect(db_path)
    try:
        rows = conn.execute(
            """SELECT p.direction AS direction, COUNT(DISTINCT p.prediction_id) AS n
               FROM daily_marks m
               JOIN predictions p ON p.prediction_id = m.prediction_id
               WHERE m.mark_date BETWEEN ? AND ?
                 AND p.direction IN ('long', 'short')
                 AND p.status <> 'duplicate_of_day'
               GROUP BY p.direction""",
            (start, end),
        ).fetchall()
    finally:
        conn.close()
    out = {"long": 0, "short": 0}
    for r in rows:
        out[str(r["direction"])] = int(r["n"])
    return out


def count_settled_in_window(start: str, end: str, db_path: str | Path | None = None) -> int:
    """窗口内已结算(win/loss)观点数;resolved_at 取日期前 10 字符比较。"""
    conn = _connect(db_path)
    try:
        row = conn.execute(
            """SELECT COUNT(*) AS n FROM predictions
               WHERE status IN ('resolved_win', 'resolved_loss')
                 AND resolved_at IS NOT NULL
                 AND substr(resolved_at, 1, 10) BETWEEN ? AND ?""",
            (start, end),
        ).fetchone()
        return int(row["n"]) if row else 0
    finally:
        conn.close()


# ── risk_free_rates:无风险利率日频序列(update-risk-free-rate-source;夏普/α 消费)──
def upsert_risk_free_rates(
    rows: list[tuple[str, float, str]],
    db_path: str | Path | None = None,
) -> int:
    """幂等写入日频无风险利率（rate_date, rate 年化小数, source）；同日覆盖。"""
    if not rows:
        return 0
    conn = _connect(db_path)
    try:
        conn.executemany(
            "INSERT OR REPLACE INTO risk_free_rates (rate_date, rate, source) VALUES (?, ?, ?)",
            rows,
        )
        conn.commit()
        return len(rows)
    finally:
        conn.close()


def list_risk_free_rates(db_path: str | Path | None = None) -> list[dict[str, Any]]:
    """全部无风险利率记录，按 rate_date 升序。"""
    conn = _connect(db_path)
    try:
        cur = conn.execute("SELECT rate_date, rate, source FROM risk_free_rates ORDER BY rate_date")
        return [
            {"rate_date": str(r[0]), "rate": float(r[1]), "source": str(r[2])}
            for r in cur.fetchall()
        ]
    finally:
        conn.close()


def earliest_mark_date(db_path: str | Path | None = None) -> str | None:
    """daily_marks 最早 mark_date；空表返回 None（sync 回填区间起点用）。"""
    conn = _connect(db_path)
    try:
        row = conn.execute("SELECT MIN(mark_date) FROM daily_marks").fetchone()
        return str(row[0]) if row and row[0] else None
    finally:
        conn.close()


# ── agent_metrics_daily：日批指标快照（同日覆盖）──
_METRICS_COLUMNS = (
    "sample_size",
    "settled",
    "win_rate",
    "avg_excess",
    "annual_return",
    "volatility",
    "sharpe",
    "max_drawdown",
    "risk_score",
    "risk_label",
    "beta",
    "jensen_alpha",
)


def upsert_metrics_daily(
    metric_date: str,
    metrics: dict[str, Any],
    db_path: str | Path | None = None,
) -> None:
    """写入/覆盖当日指标快照。metrics 缺省列按默认置空（全列静态 upsert）。"""
    values = []
    for c in _METRICS_COLUMNS:
        v = metrics.get(c)
        if v is None and c in ("sample_size", "settled"):  # NOT NULL 整数列兜底 0
            v = 0
        values.append(v)
    conn = _connect(db_path)
    try:
        conn.execute(
            """INSERT INTO agent_metrics_daily (metric_date, sample_size, settled,
                 win_rate, avg_excess, annual_return, volatility, sharpe,
                 max_drawdown, risk_score, risk_label, beta, jensen_alpha)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(metric_date) DO UPDATE SET
                 sample_size=excluded.sample_size,
                 settled=excluded.settled,
                 win_rate=excluded.win_rate,
                 avg_excess=excluded.avg_excess,
                 annual_return=excluded.annual_return,
                 volatility=excluded.volatility,
                 sharpe=excluded.sharpe,
                 max_drawdown=excluded.max_drawdown,
                 risk_score=excluded.risk_score,
                 risk_label=excluded.risk_label,
                 beta=excluded.beta,
                 jensen_alpha=excluded.jensen_alpha""",
            [metric_date, *values],
        )
        conn.commit()
    finally:
        conn.close()


def get_latest_metrics(db_path: str | Path | None = None) -> dict[str, Any] | None:
    conn = _connect(db_path)
    try:
        row = conn.execute(
            "SELECT * FROM agent_metrics_daily ORDER BY metric_date DESC LIMIT 1"
        ).fetchone()  # noqa: S608
        return dict(row) if row else None
    finally:
        conn.close()


def latest_equity_date(db_path: str | Path | None = None) -> str | None:
    """净值数据最新日期（总览 portfolio.as_of 用，incident 032 诚实性）。"""
    conn = _connect(db_path)
    try:
        row = conn.execute("SELECT MAX(curve_date) AS d FROM equity_curve").fetchone()
        return row["d"] if row else None
    finally:
        conn.close()


def list_metric_dates(db_path: str | Path | None = None) -> list[str]:
    """agent_metrics_daily 全部 metric_date 升序（as-of 历史重算遍历用）。"""
    conn = _connect(db_path)
    try:
        return [
            str(r[0])
            for r in conn.execute(
                "SELECT metric_date FROM agent_metrics_daily ORDER BY metric_date"
            )
        ]
    finally:
        conn.close()


def update_metrics_daily_columns(
    metric_date: str,
    columns: dict[str, float | None],
    db_path: str | Path | None = None,
) -> dict[str, Any]:
    """部分列 UPDATE agent_metrics_daily 指定行；返回前后对照 dict。

    列名白名单由调用方约束（recompute_rf_metrics_history 仅传
    sharpe/beta/jensen_alpha）；行不存在时原样返回不含对照。
    """
    if not columns:
        return {"metric_date": metric_date}
    conn = _connect(db_path)
    try:
        col_names = ", ".join(columns)
        old = conn.execute(
            f"SELECT {col_names} FROM agent_metrics_daily WHERE metric_date = ?",  # noqa: S608
            (metric_date,),
        ).fetchone()
        if old is None:
            return {"metric_date": metric_date}
        sets = ", ".join(f"{c} = ?" for c in columns)
        conn.execute(
            f"UPDATE agent_metrics_daily SET {sets} WHERE metric_date = ?",  # noqa: S608
            (*columns.values(), metric_date),
        )
        conn.commit()
        row: dict[str, Any] = {"metric_date": metric_date}
        for c, o in zip(columns, old, strict=True):
            row[f"old_{c}"] = o
            row[f"new_{c}"] = columns[c]
        return row
    finally:
        conn.close()


def insert_prediction(
    record: dict[str, Any], db_path: str | Path | None = None, status: str = "open"
) -> str:
    """插入一条观点;created_at 服务端生成;快照 JSON 序列化后冻结。

    status 默认 open。参考价(entry_price)不可得不再标 unresolvable:存档 + WARN、
    状态保持 open——判定不依赖参考价,结算入场价届时由行情派生 settle_entry_price
    (delta update-decision-settlement-contract)。真不可判定(长期无行情/停牌退市)
    由判定 job 落 status='unresolvable' + resolution_rule 说明,计入样本但不计入胜率。
    """
    prediction_id = record.get("prediction_id") or f"p_{uuid.uuid4().hex[:12]}"
    created_at = record.get("created_at") or record.get("timestamp") or datetime.now().isoformat()
    version_seq = record.get("version_seq")
    if version_seq is None:
        # 版本关联为增强字段：老库（未建 agents 表）不阻断落库
        try:
            active = get_active_agent(db_path=db_path)
            version_seq = active["version_seq"] if active else None
        except sqlite3.OperationalError:
            version_seq = None
    snapshot = record.get("rationale_snapshot") or {}
    snapshot_hash = record.get("snapshot_hash") or compute_snapshot_hash(snapshot)
    conn = _connect(db_path)
    try:
        conn.execute(
            """INSERT INTO predictions (
                 prediction_id, source_type, symbol, symbol_name, direction,
                 entry_price, target_price, horizon_days, confidence, benchmark,
                 rationale_snapshot, langfuse_trace_id, status, created_at, updated_at,
                 resolution_rule, version_seq, snapshot_hash,
                 session_id, lane, trigger_high, trigger_low, avoidance_basis,
                 analysis_track, market_cap
               ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                prediction_id,
                record["source_type"],
                record["symbol"],
                record.get("symbol_name"),
                record["direction"],
                record.get("entry_price"),
                record.get("target_price"),
                int(record.get("horizon_days", DEFAULT_HORIZON_DAYS)),
                record.get("confidence"),
                record.get("benchmark", "000300.SH"),
                json.dumps(snapshot, ensure_ascii=False),
                record.get("langfuse_trace_id"),
                status,
                created_at,
                created_at,
                record.get("resolution_rule"),
                version_seq,
                snapshot_hash,
                record.get("session_id"),
                # add-microcap-lane-analysis：池归属；缺省回退 main（api 造数等
                # 未带 lane 的调用方不受 NOT NULL 约束影响）。
                record.get("lane") or "main",
                record.get("trigger_high"),
                record.get("trigger_low"),
                record.get("avoidance_basis"),
                record.get("analysis_track"),
                record.get("market_cap"),
            ),
        )
        conn.commit()
    finally:
        conn.close()
    return prediction_id


def update_prediction_status(
    prediction_id: str,
    resolved: dict[str, Any],
    db_path: str | Path | None = None,
    source: str = "system",
) -> None:
    """判定结果更新。尝试改冻结字段抛 FrozenFieldError;幂等由调用方保证。

    stage-c：任何状态变更写审计日志（old/new status + source）。
    """
    frozen_hits = [f for f in _FROZEN_FIELDS if f in resolved]
    if frozen_hits:
        raise FrozenFieldError(f"attempt to mutate frozen field(s): {frozen_hits}")
    conn = _connect(db_path)
    try:
        row = conn.execute(
            "SELECT * FROM predictions WHERE prediction_id=?", (prediction_id,)
        ).fetchone()
        if row is None:
            return
        fields = [f for f in _MUTABLE_FIELDS if f in resolved]
        if not fields:
            return
        sets = ", ".join(f"{f}=?" for f in fields)
        params = [resolved[f] for f in fields]
        # 列名来自固定常量元组 _MUTABLE_FIELDS，值已参数化
        sql = f"UPDATE predictions SET {sets} WHERE prediction_id=?"  # noqa: S608
        conn.execute(sql, (*params, prediction_id))
        old_status = row["status"]
        new_status = resolved.get("status")
        if new_status is not None and new_status != old_status:
            # 老库无 audit_log 表：审计为增强字段，缺表不阻断判定
            with contextlib.suppress(sqlite3.OperationalError):
                conn.execute(
                    """INSERT INTO audit_log (prediction_id, action, old_status, new_status,
                         detail, source, created_at)
                       VALUES (?, 'status_change', ?, ?, ?, ?, ?)""",
                    (
                        prediction_id,
                        old_status,
                        new_status,
                        resolved.get("resolution_rule"),
                        source,
                        datetime.now().isoformat(),
                    ),
                )
        conn.commit()
    finally:
        conn.close()


# 排序白名单：仅允许这些列参与 ORDER BY（防注入）
_SORT_WHITELIST = {
    "created_at": "created_at",
    "symbol": "symbol",
    "direction": "direction",
    "status": "status",
    "entry_price": "entry_price",
    "exit_price": "exit_price",
    "raw_return": "raw_return",
    "excess_return": "excess_return",
}

# 关键字 → 方向/状态映射（与前端 DIRECTION_LABEL/STATUS_LABEL 一致）
_DIRECTION_LABELS = {"看多": "long", "看空": "short", "中性": "neutral"}
_STATUS_LABELS = {
    "进行中": "open",
    "命中": "resolved_win",
    "未中": "resolved_loss",
    # update-track-record-display-clarity:「中性」→「带内中性」——与方向「中性」(观望)消歧，
    # keyword=中性 现在只匹配 direction=neutral（_DIRECTION_LABELS）
    "带内中性": "resolved_neutral",
    "回避": "avoidance",
    "不可判定": "unresolvable",
    "同日重复": "duplicate_of_day",
    # fix-analysis-pipeline-gaps 2.x
    "未及持仓": "not_held",
}


def _prediction_filters(
    ticker: str | None = None,
    status: str | None = None,
    source_type: str | None = None,
    keyword: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    analysis_track: str | None = None,
) -> tuple[list[str], list[Any]]:
    """构造 predictions 查询的 WHERE 子句与参数（list/count 共用）。"""
    clauses: list[str] = []
    params: list[Any] = []
    if ticker:
        clauses.append("symbol LIKE ?")
        params.append(f"%{ticker}%")
    if status:
        if status == "resolved":
            # update-prediction-log-tabs:组值——全部非 open 终态(含未来新增)
            clauses.append("status != 'open'")
        else:
            clauses.append("status = ?")
            params.append(status)
    if source_type:
        clauses.append("source_type = ?")
        params.append(source_type)
    if analysis_track:
        clauses.append("analysis_track = ?")
        params.append(analysis_track)
    if keyword:
        kw = f"%{keyword}%"
        label_parts = ["(symbol LIKE ? OR symbol_name LIKE ?)"]
        params += [kw, kw]
        if keyword in _DIRECTION_LABELS:
            label_parts.append("direction = ?")
            params.append(_DIRECTION_LABELS[keyword])
        if keyword in _STATUS_LABELS:
            label_parts.append("status = ?")
            params.append(_STATUS_LABELS[keyword])
        clauses.append("(" + " OR ".join(label_parts) + ")")
    if date_from or date_to:
        date_parts: list[str] = []
        if date_from:
            date_parts.append("date(created_at) >= ?")
            params.append(date_from)
        if date_to:
            date_parts.append("date(created_at) <= ?")
            params.append(date_to)
        clauses.append("(" + " AND ".join(date_parts) + ")")
    return clauses, params


def _latest_marks_for(
    prediction_ids: list[str], db_path: str | Path | None = None
) -> dict[str, dict[str, Any]]:
    """每观点最新一条盯市（update-track-record-display-clarity：open 行浮动收益展示用）。

    窗口函数取 mark_date 最大行；调用方保证 ids 非空切片。字段三元组与前端
    PredictionRecord.latest_mark 契约一致。
    """
    if not prediction_ids:
        return {}
    conn = _connect(db_path)
    try:
        placeholders = ",".join("?" for _ in prediction_ids)
        try:
            rows = conn.execute(
                f"""
                SELECT prediction_id, mark_date, cum_return, cum_excess FROM (
                    SELECT prediction_id, mark_date, cum_return, cum_excess,
                           ROW_NUMBER() OVER (PARTITION BY prediction_id ORDER BY mark_date DESC) AS rn
                    FROM daily_marks WHERE prediction_id IN ({placeholders})
                )
                WHERE rn = 1
                """,  # noqa: S608 — 占位符数量由 ids 长度生成，值全参数化
                prediction_ids,
            ).fetchall()
        except sqlite3.OperationalError:
            # 部分初始化库（fixture/新副本）可能尚无 daily_marks 表——
            # 生产 api 启动恒建表，读路径缺失视为无盯市（2026-10-10 main 红回归）
            return {}
        return {
            r["prediction_id"]: {
                "mark_date": r["mark_date"],
                "cum_return": r["cum_return"],
                "cum_excess": r["cum_excess"],
            }
            for r in rows
        }
    finally:
        conn.close()


def list_predictions(
    ticker: str | None = None,
    status: str | None = None,
    source_type: str | None = None,
    limit: int = 50,
    offset: int = 0,
    db_path: str | Path | None = None,
    sort_by: str | None = None,
    sort_dir: str | None = None,
    keyword: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    analysis_track: str | None = None,
) -> list[dict[str, Any]]:
    # 上限 100_000:add-prediction-pool-integrity P1——生产库已 127 行,旧钳 100 会把
    # 显著性端点(limit=10000)静默截到 100 行、丢最老结算月。仅放宽上限:默认 50 不动,
    # 未显式传大值的既有调用方行为不变(无 offset 分页,无 tiebreaker 丢重行风险)。
    limit = max(1, min(int(limit), 100_000))
    conn = _connect(db_path)
    try:
        # add-microcap-lane-analysis T2：空库读路径自愈（幂等建表，marking.py 同款
        # 入口初始化先例）——列存在性由 DDL/迁移保证，空库返回空表不报错。
        has_table = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='predictions'"
        ).fetchone()
        if has_table is None:
            conn.close()
            init_track_record_tables(db_path)
            conn = _connect(db_path)
        clauses, params = _prediction_filters(
            ticker, status, source_type, keyword, date_from, date_to, analysis_track
        )
        sql = "SELECT * FROM predictions"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        col = _SORT_WHITELIST.get(sort_by or "created_at", "created_at")
        direction = "ASC" if (sort_dir or "desc").lower() == "asc" else "DESC"
        sql += f" ORDER BY {col} {direction} LIMIT ? OFFSET ?"
        params += [limit, offset]
        rows = conn.execute(sql, params).fetchall()
        result = [dict(r) for r in rows]
        # update-track-record-display-clarity:open 行注入最新盯市（浮动收益展示）；
        # 非 open 行恒 None——结算读数由 raw_return/excess_return 承载，语义不混
        open_ids = [d["prediction_id"] for d in result if d.get("status") == "open"]
        marks = _latest_marks_for(open_ids, db_path)
        for d in result:
            d["latest_mark"] = marks.get(d["prediction_id"]) if d.get("status") == "open" else None
            # 极性声明读侧提取（add-price-polarity-contract，#606）：前端按声明解释
            # stop/target；存量行无该键 → None（「口径未声明」，不追溯）。
            d["declared_polarity"] = _declared_polarity_of(d.get("rationale_snapshot"))
        return result
    finally:
        conn.close()


def _declared_polarity_of(snapshot: Any) -> str | None:
    """快照 ``declared_prices.polarity`` 提取（读侧宽松）：非法 JSON / 非 dict /
    缺键 / 非字符串 → None（口径未声明）。列表接口消费，MUST NOT 崩。"""
    if isinstance(snapshot, str) and snapshot.strip():
        try:
            snapshot = json.loads(snapshot)
        except json.JSONDecodeError:
            return None
    if not isinstance(snapshot, dict):
        return None
    prices = snapshot.get("declared_prices")
    polarity = prices.get("polarity") if isinstance(prices, dict) else None
    if isinstance(polarity, str) and polarity.strip():
        return polarity
    return None


def count_predictions(
    ticker: str | None = None,
    status: str | None = None,
    source_type: str | None = None,
    keyword: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    db_path: str | Path | None = None,
    analysis_track: str | None = None,
) -> int:
    """返回过滤后观点总数（供 API 分页 total 使用）。"""
    conn = _connect(db_path)
    try:
        clauses, params = _prediction_filters(
            ticker, status, source_type, keyword, date_from, date_to, analysis_track
        )
        sql = "SELECT COUNT(*) FROM predictions"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        return int(conn.execute(sql, params).fetchone()[0])
    finally:
        conn.close()


def list_current_predictions(
    source_type: str | None = None,
    db_path: str | Path | None = None,
) -> list[dict[str, Any]]:
    """当前立场视图(add-current-stance-view):每股最新一条 status='open' 的观点。

    立场语义 = 最新一条仍在窗口内的活跃主张:dup/superseded/已结算行不代表当前
    立场,一律排除;跨日多条 open 由 MAX(created_at) 收敛为每股一行。日主机制
    保证同股同日至多一条 open,本函数不改变任何统计口径,纯展示查询。
    """
    conn = _connect(db_path)
    try:
        cond = ""
        params: list[Any] = []
        if source_type:
            cond = " AND source_type=?"
            params.append(source_type)
        # 列名固定字面量、值参数化;created_at 并列时 prediction_id 作确定性 tiebreak,
        # Python 层按 symbol 去重保首行(防御同秒双 open 的理论并列)
        rows = conn.execute(
            f"""
            SELECT p.* FROM predictions p
            JOIN (
                SELECT symbol, MAX(created_at) AS max_created
                FROM predictions WHERE status='open'{cond}
                GROUP BY symbol
            ) m ON p.symbol = m.symbol AND p.created_at = m.max_created
            WHERE p.status='open'{" AND p.source_type=?" if source_type else ""}
            ORDER BY p.created_at DESC, p.prediction_id DESC
            """,  # noqa: S608
            params + ([source_type] if source_type else []),
        ).fetchall()
        seen: set[str] = set()
        out: list[dict[str, Any]] = []
        for r in rows:
            d = dict(r)
            if d["symbol"] in seen:
                continue
            seen.add(d["symbol"])
            out.append(d)
        return out
    finally:
        conn.close()


def get_prediction(prediction_id: str, db_path: str | Path | None = None) -> dict[str, Any] | None:
    conn = _connect(db_path)
    try:
        row = conn.execute(
            "SELECT * FROM predictions WHERE prediction_id=?", (prediction_id,)
        ).fetchone()
        if row is None:
            return None
        result = dict(row)
        # 极性声明读侧提取（add-price-polarity-contract，#606）：与 list_predictions
        # 同一提取源，详情页按声明极性解释 stop/target。
        result["declared_polarity"] = _declared_polarity_of(result.get("rationale_snapshot"))
        return result
    finally:
        conn.close()


def prediction_stats(
    source_type: str | None = None,
    db_path: str | Path | None = None,
    version_seq: int | None = None,
    horizon_days: int | None = None,
    analysis_track: str | None = None,
) -> dict[str, Any]:
    """胜率/超额聚合。胜率只基于 long/short 的 resolved_win/resolved_loss;
    neutral/unresolvable 不进分母。avg_excess 人口 = long/short 三态
    (resolved_win/loss/neutral,排除 unresolvable)——消除 ±2% 中性带截断偏差
    (口径 metrics.md §1.9①);neutral 方向观点不属于主指标人口,一律排除。

    update-outcome-band-volatility-scaled（2026-11-28 拍板）：主指标改**连续超额**
    ——同一人口（long/short 三态）的 `excess_n` / `excess_median` / `excess_std` /
    `excess_t`（均值 t 统计量，非聚类折算，聚类 CI 由收口报告按标的簇 bootstrap 出）
    / `excess_win_rate`（超额 > 0 的占比，不依赖中性带）；`distinct_symbols` 为去重
    标的数（跨切点读数须与条数并读，防同一标的重复计数冒充样本量）；`band_settled`
    为带波动率自适应带宽落库（切点后）的已结算条数，供「新口径分段」显示。

    horizon_days 缺省不过滤(全量存量);传值只统计该窗口(头条口径 DEFAULT_HORIZON_DAYS),
    切点前后已结算行不混入同一读数(口径切点分段)。
    stage-c：version_seq 过滤用于分段封存（P6），缺省统计全部版本。
    """
    conn = _connect(db_path)
    try:
        cond = ""
        params: list[Any] = []
        if source_type:
            cond += " AND source_type=?"
            params.append(source_type)
        if version_seq is not None:
            cond += " AND version_seq=?"
            params.append(version_seq)
        if horizon_days is not None:
            cond += " AND horizon_days=?"
            params.append(horizon_days)
        if analysis_track is not None:
            cond += " AND analysis_track=?"
            params.append(analysis_track)
        where = " WHERE 1=1" + cond
        src_cond = cond  # 除 COUNT(*) 无 WHERE 的查询外，条件部分相同
        ls = " AND direction IN ('long','short')"  # 主指标人口限可执行决策(§1.9①)
        # fix-analysis-pipeline-gaps 2.x：零持仓 superseded 行（入库时记 resolved_neutral、
        # 退出价=结算入场价）在统计读取时排除，历史行不回改；新行直接落 not_held 终态。
        legacy_zero_hold = (
            "NOT (status='resolved_neutral' AND resolution_rule='superseded'"
            " AND settle_entry_price IS NOT NULL AND exit_price IS NOT NULL"
            " AND ABS(exit_price - settle_entry_price) < 1e-9)"
        )
        # where/src_cond 均为固定字面量拼装 + 值参数化
        q_total = f"SELECT COUNT(*) FROM predictions{where}"  # noqa: S608
        q_open = f"SELECT COUNT(*) FROM predictions WHERE status='open'{src_cond}"  # noqa: S608
        q_win = f"SELECT COUNT(*) FROM predictions WHERE status='resolved_win'{ls}{src_cond}"  # noqa: S608
        q_loss = f"SELECT COUNT(*) FROM predictions WHERE status='resolved_loss'{ls}{src_cond}"  # noqa: S608
        q_avg = f"SELECT AVG(excess_return) FROM predictions WHERE status IN ('resolved_win','resolved_loss','resolved_neutral'){ls}{src_cond} AND {legacy_zero_hold}"  # noqa: S608
        q_counts = f"SELECT status, COUNT(*) FROM predictions{where} AND {legacy_zero_hold} GROUP BY status"  # noqa: S608
        q_not_held = (
            "SELECT COUNT(*) FROM predictions WHERE ("  # noqa: S608 — 固定字面量 + 值参数化
            "status='not_held' OR (status='resolved_neutral' AND resolution_rule='superseded'"
            " AND settle_entry_price IS NOT NULL AND exit_price IS NOT NULL"
            " AND ABS(exit_price - settle_entry_price) < 1e-9)"
            f"){src_cond}"
        )
        # where/src_cond 为固定字面量拼装 + 值参数化（同上方各查询）
        q_cont = (
            "SELECT symbol, excess_return, neutral_band_used FROM predictions"  # noqa: S608
            " WHERE status IN ('resolved_win','resolved_loss','resolved_neutral')"
            f"{ls}{src_cond} AND {legacy_zero_hold}"
        )
        total = int(conn.execute(q_total, params).fetchone()[0])
        open_count = int(conn.execute(q_open, params).fetchone()[0])
        wins = int(conn.execute(q_win, params).fetchone()[0])
        losses = int(conn.execute(q_loss, params).fetchone()[0])
        settled = wins + losses
        win_rate = round(wins / settled, 4) if settled else None
        avg_exc = conn.execute(q_avg, params).fetchone()[0]
        avg_excess = round(float(avg_exc), 4) if avg_exc is not None else None
        cont_rows = conn.execute(q_cont, params).fetchall()
        excess_vals = [
            float(r["excess_return"]) for r in cont_rows if r["excess_return"] is not None
        ]
        distinct_symbols = len({str(r["symbol"]) for r in cont_rows})
        band_settled = sum(1 for r in cont_rows if r["neutral_band_used"] is not None)
        excess_n = len(excess_vals)
        excess_median = excess_std = excess_t = excess_win_rate = None
        if excess_n:
            excess_median = round(statistics.median(excess_vals), 4)
            excess_win_rate = round(sum(1 for v in excess_vals if v > 0) / excess_n, 4)
            if excess_n > 1:
                sd = statistics.stdev(excess_vals)
                excess_std = round(sd, 4)
                if sd > 0 and math.isfinite(sd):
                    mean = statistics.fmean(excess_vals)
                    excess_t = round(mean / (sd / math.sqrt(excess_n)), 3)
        return {
            "total": total,
            "open": open_count,
            "settled": settled,
            "win_rate": win_rate,
            "avg_excess": avg_excess,
            "status_counts": dict(conn.execute(q_counts, params).fetchall()),
            # fix-analysis-pipeline-gaps 2.x：未及持仓单列计数（含存量零持仓 superseded 行）
            "not_held": int(conn.execute(q_not_held, params).fetchone()[0]),
            # update-outcome-band-volatility-scaled：连续超额读数族 + 去重与分段计数
            "excess_n": excess_n,
            "excess_median": excess_median,
            "excess_std": excess_std,
            "excess_t": excess_t,
            "excess_win_rate": excess_win_rate,
            "distinct_symbols": distinct_symbols,
            "band_settled": band_settled,
        }
    finally:
        conn.close()


def direction_win_rate(
    source_type: str | None = None,
    db_path: str | Path | None = None,
    version_seq: int | None = None,
    horizon_days: int | None = None,
    analysis_track: str | None = None,
) -> dict[str, dict[str, Any]]:
    """按方向分拆的胜率（long / short 各自）；合并 ``win_rate`` 口径不变（§1.25）。

    方向 settled < ``readout.MIN_SETTLED_FOR_WINRATE`` → 该方向 ``win_rate=None``
    （只披露样本量，不报噪声读数，门槛与合并胜率同源）。``avg_excess`` 人口 =
    该方向 resolved 三态的 ``excess_return``（与 ``prediction_stats`` 同口径）。
    ``duplicate_of_day`` / ``neutral`` / ``unresolvable`` 状态非 resolved_win/loss，
    天然不进分子分母。
    """
    from finance_agent.outcome.track_record.readout import MIN_SETTLED_FOR_WINRATE

    cond = ""
    params: list[Any] = []
    if source_type:
        cond += " AND source_type=?"
        params.append(source_type)
    if version_seq is not None:
        cond += " AND version_seq=?"
        params.append(version_seq)
    if horizon_days is not None:
        cond += " AND horizon_days=?"
        params.append(horizon_days)
    if analysis_track is not None:
        cond += " AND analysis_track=?"
        params.append(analysis_track)
    out: dict[str, dict[str, Any]] = {}
    conn = _connect(db_path)
    try:
        for direction in ("long", "short"):
            row = conn.execute(
                "SELECT "
                "COALESCE(SUM(status='resolved_win'), 0), "
                "COALESCE(SUM(status='resolved_loss'), 0), "
                "AVG(CASE WHEN status IN ('resolved_win','resolved_loss','resolved_neutral') "
                "    THEN excess_return END) "
                "FROM predictions WHERE direction=?" + cond,  # noqa: S608 -- 固定字面量+值参数化
                [direction, *params],
            ).fetchone()
            wins = int(row[0] or 0)
            losses = int(row[1] or 0)
            settled = wins + losses
            out[direction] = {
                "wins": wins,
                "losses": losses,
                "settled": settled,
                "win_rate": (
                    round(wins / settled, 4) if settled >= MIN_SETTLED_FOR_WINRATE else None
                ),
                "avg_excess": round(float(row[2]), 4) if row[2] is not None else None,
            }
        return out
    finally:
        conn.close()


def avoidance_stats(
    source_type: str | None = None,
    db_path: str | Path | None = None,
    version_seq: int | None = None,
    analysis_track: str | None = None,
) -> dict[str, Any]:
    """neutral 观点回避正确率：avoidance_win/(avoidance_win+avoidance_loss)。

    avoidance_neutral 与未判定(avoidance_status IS NULL)不进分母、不计 settled;
    分母为 0 → avoidance_rate=None。作为独立辅助指标(§1.9②),SHALL NOT 混入胜率。
    fix-analysis-pipeline-gaps 4.x：追加按 avoidance_basis 分桶的 ``by_basis``
    （桶内已判定数 < 门槛 → 正确率 null + insufficient_sample）。
    """
    conn = _connect(db_path)
    try:
        cond = ""
        params: list[Any] = []
        if source_type:
            cond += " AND source_type=?"
            params.append(source_type)
        if version_seq is not None:
            cond += " AND version_seq=?"
            params.append(version_seq)
        if analysis_track is not None:
            cond += " AND analysis_track=?"
            params.append(analysis_track)
        rows = conn.execute(
            f"SELECT avoidance_status, COUNT(*) FROM predictions WHERE avoidance_status IS NOT NULL{cond} GROUP BY avoidance_status",  # noqa: S608
            params,
        ).fetchall()
        counts = dict(rows)
        wins = int(counts.get("avoidance_win", 0))
        losses = int(counts.get("avoidance_loss", 0))
        settled = wins + losses
        bucket_rows = conn.execute(
            "SELECT COALESCE(NULLIF(avoidance_basis,''),'other') AS basis, avoidance_status, COUNT(*)"  # noqa: S608
            f" FROM predictions WHERE avoidance_status IS NOT NULL{cond} GROUP BY 1, 2",
            params,
        ).fetchall()
        buckets: dict[str, dict[str, int]] = {}
        for r in bucket_rows:
            b = buckets.setdefault(str(r[0]), {"win": 0, "loss": 0, "neutral": 0})
            status = str(r[1])
            if status == "avoidance_win":
                b["win"] += int(r[2])
            elif status == "avoidance_loss":
                b["loss"] += int(r[2])
            elif status == "avoidance_neutral":
                b["neutral"] += int(r[2])
        by_basis: list[dict[str, Any]] = []
        for basis in sorted(buckets):
            b = buckets[basis]
            b_settled = b["win"] + b["loss"]
            insufficient = b_settled < AVOIDANCE_BASIS_MIN_SETTLED
            by_basis.append(
                {
                    "basis": basis,
                    "settled": b_settled,
                    "avoidance_win": b["win"],
                    "avoidance_loss": b["loss"],
                    "avoidance_neutral": b["neutral"],
                    "avoidance_rate": None
                    if insufficient or not b_settled
                    else round(b["win"] / b_settled, 4),
                    "insufficient_sample": insufficient,
                }
            )
        return {
            "avoidance_win": wins,
            "avoidance_loss": losses,
            "avoidance_neutral": int(counts.get("avoidance_neutral", 0)),
            "settled": settled,
            "avoidance_rate": round(wins / settled, 4) if settled else None,
            "by_basis": by_basis,
        }
    finally:
        conn.close()


def prediction_ids_not_in_track(analysis_track: str, db_path: str | Path | None = None) -> set[str]:
    """不属于指定分析轨道的观点 id 集合（净值按轨道重算时的排除集）。"""
    conn = _connect(db_path)
    try:
        rows = conn.execute(
            "SELECT prediction_id FROM predictions WHERE analysis_track IS NULL OR analysis_track<>?",
            (analysis_track,),
        ).fetchall()
        return {str(r["prediction_id"]) for r in rows}
    finally:
        conn.close()


def duplicate_prediction_ids(db_path: str | Path | None = None) -> set[str]:
    """resolution_rule='duplicate_of_day' 的行 id（marks 聚合排除用；§1.9-v2）。"""
    conn = _connect(db_path)
    try:
        rows = conn.execute(
            "SELECT prediction_id FROM predictions WHERE resolution_rule='duplicate_of_day'"
        ).fetchall()
        return {str(r["prediction_id"]) for r in rows}
    finally:
        conn.close()


def migrate_decision_log(db_path: str | Path | None = None) -> int:
    """一次性迁移 decision_log → predictions(方向映射 + 最小快照)。幂等:重复执行跳过已迁移。

    首迁时给 decision_log 加 prediction_id_migrated 列作为迁移标记;之后重复执行只迁未迁移行。
    """
    conn = _connect(db_path)
    migrated = 0
    try:
        try:
            rows = conn.execute(
                "SELECT * FROM decision_log WHERE prediction_id_migrated IS NULL"
            ).fetchall()
        except sqlite3.OperationalError:
            conn.execute("ALTER TABLE decision_log ADD COLUMN prediction_id_migrated TEXT")
            conn.commit()
            rows = conn.execute(
                "SELECT * FROM decision_log WHERE prediction_id_migrated IS NULL"
            ).fetchall()
        for r in rows:
            action = r["action"]
            direction = direction_for_action(action)
            pid = f"p_{uuid.uuid4().hex[:12]}"
            snapshot = json.dumps(
                {
                    "migrated_from": "decision_log",
                    "decision_id": r["decision_id"],
                    "action": action,
                },
                ensure_ascii=False,
            )
            conn.execute(
                """INSERT INTO predictions (
                     prediction_id, source_type, symbol, symbol_name, direction,
                     entry_price, target_price, horizon_days, confidence, benchmark,
                     rationale_snapshot, langfuse_trace_id, status, created_at, updated_at
                   ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?, 'open', ?, ?)""",
                (
                    pid,
                    "live",
                    f"{r['ticker']}.SH"
                    if str(r["ticker"]).startswith("6")
                    else f"{r['ticker']}.SZ",
                    r["name"],
                    direction,
                    float(r["entry_price"]),
                    r["target_price"],
                    # 存量不追溯：迁移行按其原语义窗口（252），不吃新默认窗口 20
                    MAX_HORIZON_DAYS,
                    r["confidence"],
                    "000300.SH",
                    snapshot,
                    r["langfuse_trace_id"],
                    r["timestamp"],
                    r["timestamp"],
                ),
            )
            conn.execute(
                "UPDATE decision_log SET prediction_id_migrated=? WHERE decision_id=?",
                (pid, r["decision_id"]),
            )
            migrated += 1
        conn.commit()
    finally:
        conn.close()
    return migrated


def recent_directions(
    stock_code: str,
    window_days: int = 5,
    db_path: str | Path | None = None,
    today: str | None = None,
) -> list[dict[str, Any]]:
    """近窗历史决策方向序列（add-decision-hysteresis 滞回数据源，只读）。

    返回窗口内该标的按时间升序的 {"date", "direction", "confidence"} 列表；
    symbol 映射与 ingest 同款（6 开头 .SH、否则 .SZ）。fail-open：DB 异常/库
    不可用返回 []——滞回不生效，MUST NOT 因历史查询炸决策管线。
    """
    symbol = f"{stock_code}.SH" if str(stock_code).startswith("6") else f"{stock_code}.SZ"
    today = today or datetime.now().strftime("%Y-%m-%d")
    try:
        conn = _connect(db_path)
    except Exception:  # noqa: BLE001 -- fail-open（查询不可用 ≠ 决策不可行）
        return []
    try:
        rows = conn.execute(
            """SELECT substr(created_at, 1, 10) AS d, direction, confidence
               FROM predictions
               WHERE symbol = ? AND d >= date(?, ?)
               ORDER BY created_at ASC""",
            (symbol, today, f"-{int(window_days)} days"),
        ).fetchall()
        return [
            {"date": d, "direction": direction, "confidence": confidence}
            for d, direction, confidence in rows
        ]
    except Exception:  # noqa: BLE001 -- fail-open 同上
        return []
    finally:
        with contextlib.suppress(Exception):
            conn.close()
