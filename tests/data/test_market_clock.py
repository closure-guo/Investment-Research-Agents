"""data/market_clock.py 公共时钟/交易日历/新鲜度策略测试（候选 7）。"""

from __future__ import annotations

import json
from datetime import date, datetime, time
from zoneinfo import ZoneInfo

import pytest

from finance_agent.data import market_clock as clock
from finance_agent.screening import pipeline


def test_parse_trade_calendar_normalizes_and_skips_bad_entries():
    raw = json.dumps(["2026-10-09", "2026-10-08", "2026-10-09", "bad", "2026-10-9"])
    assert clock.parse_trade_calendar(raw) == ["2026-10-08", "2026-10-09"]
    assert clock.parse_trade_calendar(None) == []
    assert clock.parse_trade_calendar("{bad json") == []
    assert clock.parse_trade_calendar(json.dumps({"x": 1})) == []


def test_three_loaders_preserve_missing_policies(monkeypatch):
    import finance_agent.data.snapshot as snap

    monkeypatch.setattr(snap, "get_all_meta", lambda *a, **k: {})
    # strict: 无日历 → ValueError（文案不变）
    with pytest.raises(ValueError, match="trade_calendar"):
        clock.load_trade_calendar_strict()
    # tolerant: 无日历 → None
    assert clock.load_trade_calendar_tolerant() is None
    # or-empty: 库读取异常 → []
    monkeypatch.setattr(
        snap, "get_all_meta", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("db"))
    )
    assert clock.load_trade_calendar_or_empty() == []


def test_expected_trade_date_calendar_and_weekday_fallback():
    raw = json.dumps(["2026-10-08", "2026-10-09", "2026-10-12"])
    assert clock.expected_trade_date(raw, date(2026, 10, 11)) == date(2026, 10, 9)
    # 无日历 → 工作日回退（周六/日回退至周五）
    assert clock.expected_trade_date(None, date(2026, 10, 10)) == date(2026, 10, 9)
    assert clock.expected_trade_date(raw, date(2026, 10, 12)) == date(2026, 10, 12)


def test_beijing_clock_and_policies_unchanged():
    now = clock.beijing_now()
    assert now.tzinfo is not None and now.utcoffset().total_seconds() == 8 * 3600
    utc = datetime(2026, 10, 12, 10, 30, tzinfo=ZoneInfo("UTC"))
    assert clock.to_beijing(utc).hour == 18
    naive = datetime(2026, 10, 12, 18, 30)
    assert clock.to_beijing(naive) is naive
    assert clock.SNAPSHOT_POLICY.stale_after == time(18, 0)
    assert clock.SNAPSHOT_POLICY.weekday_fallback is True
    assert clock.KLINE_POLICY.close_buffer == time(15, 10)
    assert clock.KLINE_POLICY.missing_latest_stale == "soft"


def test_old_pipeline_calendar_helpers_delegate(monkeypatch, tmp_path):
    import finance_agent.data.snapshot as snap

    monkeypatch.setattr(
        snap, "get_all_meta", lambda *a, **k: {"trade_calendar": json.dumps(["2026-10-09"])}
    )
    assert pipeline._parse_calendar_entries('["2026-10-09"]') == ["2026-10-09"]
    assert pipeline._read_trade_calendar(tmp_path / "x.db") == ["2026-10-09"]
    assert pipeline.read_snapshot_calendar(tmp_path / "x.db") == ["2026-10-09"]
