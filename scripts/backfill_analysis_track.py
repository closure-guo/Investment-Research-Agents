#!/usr/bin/env python
"""fix-analysis-pipeline-gaps 5.3：按会话来源回填 predictions.analysis_track。

池会话（screening.db 的 pool_analysis_runs.session_id 命中）→ ``pool_factor``，
其余 → ``user``。幂等：只补 ``analysis_track IS NULL`` 的行；非 dry-run 默认先做
sessions.db 一致性备份（sqlite3 backup API）。

用法：
  python scripts/backfill_analysis_track.py --dry-run
  python scripts/backfill_analysis_track.py
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
from datetime import datetime
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[1]


def _resolve(arg: str | None, env: str, default: Path) -> Path:
    if arg:
        return Path(arg)
    if os.environ.get(env):
        return Path(os.environ[env])
    return default


def _pool_session_ids(screening_db: Path) -> set[str]:
    conn = sqlite3.connect(f"file:{screening_db}?mode=ro", uri=True)
    try:
        rows = conn.execute(
            "SELECT DISTINCT session_id FROM pool_analysis_runs WHERE session_id IS NOT NULL"
        ).fetchall()
    finally:
        conn.close()
    return {str(r[0]) for r in rows if r[0]}


def _backup(db: Path) -> Path:
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    dst = db.with_name(f"{db.name}.bak-{stamp}")
    src_conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    dst_conn = sqlite3.connect(dst)
    try:
        src_conn.backup(dst_conn)
    finally:
        dst_conn.close()
        src_conn.close()
    return dst


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="回填 predictions.analysis_track")
    parser.add_argument("--sessions-db", default=None)
    parser.add_argument("--screening-db", default=None)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--no-backup", action="store_true")
    args = parser.parse_args(argv)
    sessions_db = _resolve(
        args.sessions_db, "SESSIONS_DB_PATH", _REPO_ROOT / "data" / "sessions.db"
    )
    screening_db = _resolve(
        args.screening_db, "SCREENING_DB_PATH", _REPO_ROOT / "data" / "screening.db"
    )
    for db in (sessions_db, screening_db):
        if not db.exists():
            print(json.dumps({"error": f"db not found: {db}"}, ensure_ascii=False))
            return 2
    pool_ids = _pool_session_ids(screening_db)
    conn = sqlite3.connect(sessions_db)
    try:
        rows = conn.execute(
            "SELECT prediction_id, session_id FROM predictions WHERE analysis_track IS NULL"
        ).fetchall()
        pool_pids = [str(pid) for pid, sid in rows if str(sid or "") in pool_ids]
        user_pids = [str(pid) for pid, sid in rows if str(sid or "") not in pool_ids]
        payload: dict = {
            "dry_run": args.dry_run,
            "pool_factor": len(pool_pids),
            "user": len(user_pids),
            "updated": 0,
        }
        if not args.dry_run and rows:
            if not args.no_backup:
                conn.close()
                payload["backup"] = str(_backup(sessions_db))
                conn = sqlite3.connect(sessions_db)
            conn.executemany(
                "UPDATE predictions SET analysis_track='pool_factor' WHERE prediction_id=?",
                [(pid,) for pid in pool_pids],
            )
            conn.executemany(
                "UPDATE predictions SET analysis_track='user' WHERE prediction_id=?",
                [(pid,) for pid in user_pids],
            )
            conn.commit()
            payload["updated"] = len(pool_pids) + len(user_pids)
    finally:
        conn.close()
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
