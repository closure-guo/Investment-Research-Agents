"""fix-analysis-pipeline-gaps 2.x：未及持仓（零持仓 superseded）样本单列。"""

import datetime

import pandas as pd

from finance_agent.outcome.track_record.job import settle_open_predictions
from finance_agent.outcome.track_record.model import (
    init_track_record_tables,
    insert_prediction,
    list_predictions,
    prediction_stats,
    update_prediction_status,
)


def _kline(prices, start="2026-09-02"):
    return pd.DataFrame(
        {
            "日期": [
                str(datetime.date.fromisoformat(start) + datetime.timedelta(days=i))
                for i in range(len(prices))
            ],
            "开盘": prices,
            "最高": prices,
            "最低": prices,
            "收盘": prices,
            "成交量": [1] * len(prices),
        }
    )


class _StubClient:
    def __init__(self, klines, benchmark=None):
        self.klines = klines
        self.benchmark = benchmark

    def fetch_kline(self, code, days=None, *, adjust="qfq"):
        return self.klines.get(code)

    def fetch_index_kline(self, code, days=None):
        return self.benchmark


def _insert(db, **over):
    rec = {
        "source_type": "live",
        "symbol": "600519.SH",
        "symbol_name": "贵州茅台",
        "direction": "long",
        "entry_price": 100.0,
        "horizon_days": 10,
        "confidence": 0.8,
        "rationale_snapshot": {"action": "buy"},
        "created_at": "2026-09-01T10:00:00",
    }
    if "created" in over:
        over["created_at"] = over.pop("created")
    rec.update(over)
    return insert_prediction(rec, db_path=db)


def test_zero_hold_supersede_lands_not_held(tmp_path):
    db = tmp_path / "t.db"
    init_track_record_tables(db)
    old = _insert(db, created="2026-09-01T10:00:00")
    _insert(db, direction="short", created="2026-09-02T10:00:00")
    # 结算序列只有 09-02 一根 bar：入场日 = 退出日 = 09-02（持仓 0 天）
    client = _StubClient({"600519": _kline([100.0], start="2026-09-02")})
    result = settle_open_predictions(client=client, db_path=db)
    assert result["not_held"] == 1
    row = {r["prediction_id"]: r for r in list_predictions(db_path=db)}[old]
    assert row["status"] == "not_held"
    assert row["raw_return"] is None and row["excess_return"] is None
    assert row["resolution_rule"] == "superseded"
    stats = prediction_stats(db_path=db)
    assert stats["not_held"] == 1
    assert stats["excess_n"] == 0
    assert stats["status_counts"].get("resolved_neutral", 0) == 0


def test_legacy_zero_hold_rows_excluded_at_read(tmp_path):
    db = tmp_path / "t.db"
    init_track_record_tables(db)
    zero = _insert(db, created="2026-09-01T10:00:00")
    update_prediction_status(
        zero,
        {
            "status": "resolved_neutral",
            "resolution_rule": "superseded",
            "settle_entry_price": 100.0,
            "exit_price": 100.0,
            "raw_return": 0.0,
            "excess_return": 0.0,
            "resolved_at": "2026-09-02",
        },
        db_path=db,
    )
    held = _insert(db, symbol="000001.SH", created="2026-09-02T10:00:00")
    update_prediction_status(
        held,
        {
            "status": "resolved_neutral",
            "resolution_rule": "superseded",
            "settle_entry_price": 100.0,
            "exit_price": 102.0,
            "raw_return": 0.02,
            "excess_return": 0.02,
            "resolved_at": "2026-09-05",
        },
        db_path=db,
    )
    stats = prediction_stats(db_path=db)
    assert stats["not_held"] == 1
    assert stats["excess_n"] == 1
    assert stats["status_counts"].get("resolved_neutral") == 1
    rows = {r["prediction_id"]: r for r in list_predictions(db_path=db)}
    assert rows[zero]["status"] == "resolved_neutral"  # 历史行不回改
