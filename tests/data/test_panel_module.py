"""factors/panel 公共 interface 测试（候选 3）：缓存键路径隔离、准入窗口、screening rows_present。"""

from __future__ import annotations

import os

import pytest

from finance_agent.data.snapshot import (
    init_snapshot_db,
    update_security_master_industry,
    upsert_market_ref_rows,
    upsert_security_master,
    write_snapshot_rows,
)
from finance_agent.factors import monitor
from finance_agent.factors import panel as panel_module
from finance_agent.factors.panel import load_panel, load_panel_window, recent_trade_dates
from finance_agent.screening.pipeline import _build_default_panel


def _row(code: str, trade_date: str, close: float = 10.0) -> dict:
    return {
        "trade_date": trade_date,
        "code": code,
        "name": code,
        "open": close,
        "high": close,
        "low": close,
        "close_raw": close,
        "close_qfq": close,
        "pct_chg": 0.0,
        "volume": 100,
        "amount": 1000,
        "is_suspended": 0,
    }


def _seed(db, dates: list[str], close: float = 10.0):
    init_snapshot_db(db)
    for d in dates:
        write_snapshot_rows(d, [_row("600519", d, close)], db_path=db)


def test_recent_trade_dates_orders_and_limits(tmp_path):
    db = tmp_path / "s.db"
    _seed(db, ["2026-01-05", "2026-01-06", "2026-01-07"])
    assert recent_trade_dates(db, as_of="2026-01-07", limit=2) == [
        "2026-01-06",
        "2026-01-07",
    ]
    assert recent_trade_dates(db, as_of="2026-01-04", limit=2) == []


def test_cache_key_includes_resolved_path(tmp_path):
    """不同库同日期、同大小、同 mtime 不得互相命中缓存。"""
    dates = ["2026-01-05", "2026-01-06"]
    db1 = tmp_path / "a.db"
    db2 = tmp_path / "b.db"
    _seed(db1, dates, close=10.0)
    _seed(db2, dates, close=99.0)
    # 固定相同 mtime 且两侧文件结构/大小一致，旧键 (dates, mtime, size) 会碰撞
    same_ns = 1_700_000_000_000_000_000
    os.utime(db1, ns=(same_ns, same_ns))
    os.utime(db2, ns=(same_ns, same_ns))
    panel_module._PANEL_CACHE.clear()
    first = load_panel(db1, dates=dates)
    second = load_panel(db2, dates=dates)
    assert first is not second
    assert first.fields["close"].iloc[-1, 0] == pytest.approx(10.0)
    assert second.fields["close"].iloc[-1, 0] == pytest.approx(99.0)


def test_load_panel_window_allows_short_window_override(tmp_path):
    db = tmp_path / "s.db"
    dates = ["2026-01-05", "2026-01-06"]
    _seed(db, dates)
    window = load_panel_window(db, as_of=dates[-1], limit=2)
    assert list(window.fields["close"].index) == dates
    with pytest.raises(ValueError, match="深度不足"):
        load_panel_window(db, as_of=dates[-1], limit=3)
    # monitor 旧薄包装仍可调用且 LRU 缓存共享
    assert monitor._load_panel(db, dates=dates) is monitor._load_panel(db, dates=dates)
    assert monitor._recent_trade_dates(db, as_of=dates[-1], limit=2) == dates


def test_screening_default_panel_keeps_rows_present_optional_fields_and_groups(tmp_path):
    db = tmp_path / "s.db"
    dates = ["2026-11-26", "2026-11-27"]
    _seed(db, dates)
    upsert_security_master(
        [{"code": "600519", "name": "贵州茅台", "list_date": "2001-08-27"}], db_path=db
    )
    update_security_master_industry({"600519": "食品饮料"}, db_path=db)
    upsert_market_ref_rows(
        [
            {
                "trade_date": d,
                "code": "600519",
                "float_cap": 2.0e9,
                "turnover": 0.011,
                "source": "tencent",
            }
            for d in dates
        ],
        db_path=db,
    )
    panel = _build_default_panel(dates[-1], dates, db)
    assert panel.rows_present is not None
    assert bool(panel.rows_present.loc[dates[-1], "600519"]) is True
    assert {"float_cap", "turnover", "listed_days"} <= set(panel.fields)
    assert panel.groups is not None
    assert panel.groups["industry"].loc[dates[-1], "600519"] == "食品饮料"
    # screening 与因子链路共享同一缓存实例（同日期/同库 resolved path）
    assert panel is load_panel(db, dates=dates)
