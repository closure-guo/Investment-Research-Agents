"""fix-analysis-pipeline-gaps 3.x：supersede 结算行情新鲜度门。"""

import datetime

import pandas as pd

from finance_agent.outcome.track_record import job as job_mod
from finance_agent.outcome.track_record.job import settle_open_predictions
from finance_agent.outcome.track_record.model import (
    init_track_record_tables,
    insert_prediction,
    list_predictions,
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


def _pair(db):
    old = _insert(db, created="2026-09-01T10:00:00")
    _insert(db, direction="short", created="2026-09-02T10:00:00")
    return old


def test_stale_last_bar_skips_supersede(tmp_path, monkeypatch):
    db = tmp_path / "t.db"
    init_track_record_tables(db)
    old = _pair(db)
    monkeypatch.setattr(job_mod, "_last_closed_trade_date", lambda: "2026-09-05")
    # 末 bar 09-04 < 结算交易日 09-05 → 陈旧，跳过且观点保持 open
    client = _StubClient({"600519": _kline([100.0, 101.0, 102.0], start="2026-09-02")})
    result = settle_open_predictions(client=client, db_path=db)
    assert result["skipped_stale_feed"] == 1
    assert result["superseded"] == 0
    row = {r["prediction_id"]: r for r in list_predictions(db_path=db)}[old]
    assert row["status"] == "open"


def test_last_bar_on_trade_date_settles(tmp_path, monkeypatch):
    db = tmp_path / "t.db"
    init_track_record_tables(db)
    old = _pair(db)
    monkeypatch.setattr(job_mod, "_last_closed_trade_date", lambda: "2026-09-04")
    client = _StubClient({"600519": _kline([100.0, 101.0, 102.0], start="2026-09-02")})
    result = settle_open_predictions(client=client, db_path=db)
    assert result["skipped_stale_feed"] == 0
    assert result["superseded"] == 1
    row = {r["prediction_id"]: r for r in list_predictions(db_path=db)}[old]
    assert row["status"] in ("resolved_win", "resolved_loss", "resolved_neutral")


def test_no_calendar_falls_back_to_created_date(tmp_path, monkeypatch):
    db = tmp_path / "t.db"
    init_track_record_tables(db)
    _pair(db)
    monkeypatch.setattr(job_mod, "_last_closed_trade_date", lambda: None)
    # 日历不可得 → 下界退回创建日 09-01；末 bar 09-03 不早于它 → 照常结算
    client = _StubClient({"600519": _kline([100.0, 101.0], start="2026-09-02")})
    result = settle_open_predictions(client=client, db_path=db)
    assert result["skipped_stale_feed"] == 0
    assert result["superseded"] == 1


def test_empty_series_stays_skipped_not_stale_feed(tmp_path, monkeypatch):
    db = tmp_path / "t.db"
    init_track_record_tables(db)
    _pair(db)
    monkeypatch.setattr(job_mod, "_last_closed_trade_date", lambda: "2026-09-05")
    result = settle_open_predictions(client=_StubClient({}), db_path=db)
    assert result["skipped_stale_feed"] == 0
    assert result["skipped"] >= 1
