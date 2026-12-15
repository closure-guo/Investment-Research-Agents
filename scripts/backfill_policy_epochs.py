#!/usr/bin/env python
"""fix-analysis-pipeline-gaps 1.7：政策段登记与 version_seq 回填脚本。

用法（宿主/容器通用）：
  python scripts/backfill_policy_epochs.py status
  python scripts/backfill_policy_epochs.py register 2000-01-01 legacy --note "起点段"
  python scripts/backfill_policy_epochs.py register 2026-11-23 no-short-20261123 --note "不做空"
  python scripts/backfill_policy_epochs.py backfill --dry-run
  python scripts/backfill_policy_epochs.py backfill            # 先备份再回填

库路径：--db 优先 → SESSIONS_DB_PATH → <repo>/data/sessions.db。
backfill 非 dry-run 时默认先做一致性备份（sqlite3 backup API → <db>.bak-<时间戳>），
`--no-backup` 可关；回填幂等（只补 version_seq IS NULL 的行），审计留痕在 audit_log。
"""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[1]
_SRC = _REPO_ROOT / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from finance_agent.outcome.track_record.model import (  # noqa: E402
    backfill_version_seq,
    init_track_record_tables,
    list_agents,
    register_policy_epoch,
)


def _resolve_db(arg: str | None) -> Path:
    if arg:
        return Path(arg)
    env = os.environ.get("SESSIONS_DB_PATH")
    if env:
        return Path(env)
    return _REPO_ROOT / "data" / "sessions.db"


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


def _status(db: Path) -> dict:
    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        rows = conn.execute(
            "SELECT COALESCE(CAST(version_seq AS TEXT), 'NULL'), COUNT(*) FROM predictions"
            " GROUP BY version_seq ORDER BY 1"
        ).fetchall()
    finally:
        conn.close()
    return {
        "db": str(db),
        "agents": list_agents(db),
        "predictions_by_version": {str(k): int(v) for k, v in rows},
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="政策段登记与 version_seq 回填")
    parser.add_argument("--db", default=None, help="sessions.db 路径")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("status", help="查看已登记政策段与 version_seq 分布")

    reg = sub.add_parser("register", help="登记一个政策段（切换生效日 + 标签）")
    reg.add_argument("effective_from", help="切换生效日 YYYY-MM-DD")
    reg.add_argument("model_version", help="段标签（写入 epoch_label）")
    reg.add_argument("--strategy-version", default=None)
    reg.add_argument("--note", default=None)

    bf = sub.add_parser("backfill", help="按时间线回填 version_seq（幂等）")
    bf.add_argument("--dry-run", action="store_true", help="只出计划不写库")
    bf.add_argument("--no-backup", action="store_true", help="跳过一致性备份")

    args = parser.parse_args(argv)
    db = _resolve_db(args.db)
    if args.cmd != "register" and not db.exists():
        print(json.dumps({"error": f"db not found: {db}"}, ensure_ascii=False))
        return 2
    init_track_record_tables(db)

    if args.cmd == "status":
        print(json.dumps(_status(db), ensure_ascii=False, indent=2))
        return 0
    if args.cmd == "register":
        try:
            out = register_policy_epoch(
                args.effective_from,
                args.model_version,
                strategy_version=args.strategy_version,
                note=args.note,
                db_path=db,
            )
        except ValueError as exc:
            print(json.dumps({"error": str(exc)}, ensure_ascii=False))
            return 2
        print(json.dumps(out, ensure_ascii=False, indent=2))
        return 0
    # backfill
    payload: dict = {"db": str(db)}
    if not args.dry_run and not args.no_backup:
        payload["backup"] = str(_backup(db))
    payload["result"] = backfill_version_seq(dry_run=args.dry_run, db_path=db)
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
