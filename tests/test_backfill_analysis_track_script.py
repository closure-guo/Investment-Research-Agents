"""fix-analysis-pipeline-gaps 5.3：analysis_track 存量回填脚本测试。"""

import importlib.util
import json
import sqlite3
from pathlib import Path

from finance_agent.outcome.track_record.model import (
    init_track_record_tables,
    insert_prediction,
)

_SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "backfill_analysis_track.py"

BASE = {
    "source_type": "live",
    "symbol": "600519.SH",
    "symbol_name": "贵州茅台",
    "direction": "long",
    "entry_price": 100.0,
    "horizon_days": 20,
    "confidence": 0.6,
    "rationale_snapshot": {"action": "buy"},
    "created_at": "2026-09-01T10:00:00",
}


def _load_script():
    spec = importlib.util.spec_from_file_location("backfill_analysis_track", _SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


def test_backfill_assigns_track_by_pool_session(tmp_path, capsys):
    mod = _load_script()
    s = tmp_path / "sessions.db"
    init_track_record_tables(s)
    insert_prediction({**BASE, "session_id": "sess-auto"}, db_path=s)
    insert_prediction({**BASE, "session_id": "sess-manual"}, db_path=s)
    sc = tmp_path / "screening.db"
    conn = sqlite3.connect(sc)
    conn.execute(
        "CREATE TABLE pool_analysis_runs (trade_date TEXT, symbol TEXT, session_id TEXT,"
        " status TEXT, error TEXT, pool TEXT, created_at TEXT, updated_at TEXT,"
        " PRIMARY KEY (trade_date, symbol))"
    )
    conn.execute(
        "INSERT INTO pool_analysis_runs VALUES ('2026-09-01','600519','sess-auto','completed',NULL,'main','x','x')"
    )
    conn.commit()
    conn.close()

    assert mod.main(["--sessions-db", str(s), "--screening-db", str(sc), "--dry-run"]) == 0
    dry = json.loads(capsys.readouterr().out)
    assert dry["pool_factor"] == 1 and dry["user"] == 1 and dry["updated"] == 0

    assert mod.main(["--sessions-db", str(s), "--screening-db", str(sc)]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["updated"] == 2 and Path(out["backup"]).exists()
    conn = sqlite3.connect(s)
    rows = dict(conn.execute("SELECT session_id, analysis_track FROM predictions").fetchall())
    conn.close()
    assert rows == {"sess-auto": "pool_factor", "sess-manual": "user"}

    # 幂等：再跑无待回填行
    assert mod.main(["--sessions-db", str(s), "--screening-db", str(sc)]) == 0
    again = json.loads(capsys.readouterr().out)
    assert again["updated"] == 0
