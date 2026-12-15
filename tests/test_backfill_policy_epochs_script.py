"""fix-analysis-pipeline-gaps 1.7：政策段登记/回填脚本测试。"""

import importlib.util
import json
from pathlib import Path

from finance_agent.outcome.track_record.model import (
    init_track_record_tables,
    insert_prediction,
    list_agents,
)

_SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "backfill_policy_epochs.py"


def _load_script():
    spec = importlib.util.spec_from_file_location("backfill_policy_epochs", _SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


def _db(tmp_path):
    db = tmp_path / "s.db"
    init_track_record_tables(db)
    for i in range(2):
        insert_prediction(
            {
                "source_type": "live",
                "symbol": f"00000{i}.SH",
                "symbol_name": "X",
                "direction": "long",
                "entry_price": 10.0,
                "horizon_days": 20,
                "confidence": 0.6,
                "rationale_snapshot": {"action": "buy"},
                "created_at": f"2026-11-0{i + 1}T10:00:00" if i == 0 else "2026-12-01T10:00:00",
            },
            db_path=db,
        )
    return db


def test_register_backfill_and_status_via_cli(tmp_path, capsys):
    mod = _load_script()
    db = _db(tmp_path)
    assert mod.main(["--db", str(db), "register", "2000-01-01", "legacy"]) == 0
    assert mod.main(["--db", str(db), "register", "2026-11-23", "no-short"]) == 0
    capsys.readouterr()

    assert mod.main(["--db", str(db), "backfill", "--dry-run"]) == 0
    dry = json.loads(capsys.readouterr().out)
    assert dry["result"]["dry_run"] is True and dry["result"]["assigned"] == {"1": 1, "2": 1}
    assert "backup" not in dry

    assert mod.main(["--db", str(db), "backfill"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["result"]["updated"] == 2
    assert Path(out["backup"]).exists()

    assert mod.main(["--db", str(db), "status"]) == 0
    status = json.loads(capsys.readouterr().out)
    assert status["predictions_by_version"] == {"1": 1, "2": 1}
    assert len(status["agents"]) == 2
    assert [a["model_version"] for a in list_agents(db)] == ["legacy", "no-short"]


def test_register_rejects_non_monotonic_via_cli(tmp_path, capsys):
    mod = _load_script()
    db = _db(tmp_path)
    assert mod.main(["--db", str(db), "register", "2026-11-23", "a"]) == 0
    capsys.readouterr()
    assert mod.main(["--db", str(db), "register", "2026-10-01", "b"]) == 2
    payload = json.loads(capsys.readouterr().out)
    assert "必须晚于" in payload["error"]
