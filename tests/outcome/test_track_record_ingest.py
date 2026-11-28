"""add-track-record Task 3:观点全量记录(_persist_decision_log → predictions)。"""

import json
import logging
import sqlite3

import pytest

from finance_agent.api import _persist_decision_log
from finance_agent.outcome.track_record.ingest import persist_prediction_from_accumulated
from finance_agent.outcome.track_record.model import (
    init_track_record_tables,
    list_predictions,
)


def _db(monkeypatch, tmp_path):
    # 与生产 schema 对齐（api.py 启动双 init）；update-track-record-display-clarity
    # 起 list_predictions 读 open 行盯市，夹具缺 daily_marks 会让读取直接 OperationalError
    db = tmp_path / "t.db"
    init_track_record_tables(db)
    monkeypatch.setattr("finance_agent.outcome.track_record.model._default_db_path", lambda: db)
    return db


def test_approve_buy_records_long(monkeypatch, tmp_path):
    _db(monkeypatch, tmp_path)
    _persist_decision_log(
        {
            "fund_manager_decision": "approve",
            "final_trade_decision": {
                "action": "buy",
                "confidence": 0.8,
                "entry_price": 100.0,
                "stop_loss": 90.0,
                "target_price": 120.0,
                "position_size": "30%",
            },
            "stock_quote": {"price": 100.0},
        },
        "sess-1",
        "600519",
        "贵州茅台",
    )
    rows = list_predictions(db_path=tmp_path / "t.db")
    assert len(rows) == 1
    assert rows[0]["direction"] == "long" and rows[0]["source_type"] == "live"
    assert rows[0]["entry_price"] == 100.0


def test_reject_also_records(monkeypatch, tmp_path):
    _db(monkeypatch, tmp_path)
    _persist_decision_log(
        {
            "fund_manager_decision": "reject",
            "final_trade_decision": {
                "action": "hold",
                "confidence": 0.5,
                "entry_price": 100.0,
            },
            "stock_quote": {"price": 100.0},
        },
        "sess-1",
        "600519",
        "贵州茅台",
    )
    rows = list_predictions(db_path=tmp_path / "t.db")
    assert len(rows) == 1
    assert rows[0]["direction"] == "neutral"  # hold → neutral
    assert rows[0]["status"] == "open"


def test_no_price_still_archives_open_with_warn(monkeypatch, tmp_path, caplog):
    """参考价不可得（quote 与 kline 均无）不再标 unresolvable：状态 open + WARN 留痕。

    delta update-decision-settlement-contract：判定不依赖参考价，结算入场价届时由行情派生。
    """
    db = _db(monkeypatch, tmp_path)
    with caplog.at_level(logging.WARNING, logger="finance_agent.track_record.ingest"):
        _persist_decision_log(
            {
                "fund_manager_decision": "approve",
                "final_trade_decision": {"action": "buy", "confidence": 0.8},
                "stock_quote": None,
            },
            "sess-1",
            "600519",
            "贵州茅台",
        )
    rows = list_predictions(db_path=db)
    assert len(rows) == 1
    assert rows[0]["status"] == "open"
    assert rows[0]["entry_price"] is None
    assert any("参考价不可得" in r.message for r in caplog.records)


def test_no_decision_skips(monkeypatch, tmp_path):
    db = _db(monkeypatch, tmp_path)
    _persist_decision_log(
        {"fund_manager_decision": "approve", "final_trade_decision": None},
        "sess-1",
        "600519",
        "贵州茅台",
    )
    assert list_predictions(db_path=db) == []


def test_ingest_writes_horizon_and_declared_prices(tmp_path, monkeypatch):
    """horizon_days 显式 20；申报价位冻结入快照。"""
    db = tmp_path / "s.db"
    monkeypatch.setenv("SESSIONS_DB_PATH", str(db))
    init_track_record_tables(db)
    accumulated = {
        "final_trade_decision": {
            "action": "buy",
            "confidence": 0.7,
            "entry_price": 101.5,
            "stop_loss": 95.0,
            "target_price": 120.0,
        },
        "stock_quote": {"price": 100.0},
        "langfuse_trace_id": "t1",
    }
    persist_prediction_from_accumulated(accumulated, "sess-1", "600519", "贵州茅台")
    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row
    row = conn.execute("SELECT * FROM predictions").fetchone()
    assert row["horizon_days"] == 20
    assert row["status"] == "open"
    snap = json.loads(row["rationale_snapshot"])
    assert snap["declared_prices"] == {
        "entry_price": 101.5,
        "stop_loss": 95.0,
        "target_price": 120.0,
        "polarity": "long",
    }


def test_ingest_declared_prices_polarity_for_sell_variants(tmp_path, monkeypatch):
    """add-price-polarity-contract（#606）：declared_prices 冻结带 polarity 声明。

    sell_type=exit → exit；sell_type=short → short；未申报 sell → exit（可执行
    默认）；hold/watch → None（无三价极性语义）。存量行无该键 → 展示层
    「口径未声明」标注（不追溯）。
    """
    db = tmp_path / "p.db"
    monkeypatch.setenv("SESSIONS_DB_PATH", str(db))
    init_track_record_tables(db)
    cases = [
        ({"action": "sell", "sell_type": "exit", "confidence": 0.7}, "exit"),
        ({"action": "sell", "sell_type": "short", "confidence": 0.7}, "short"),
        ({"action": "sell", "confidence": 0.7}, "exit"),
        ({"action": "hold", "confidence": 0.7}, None),
    ]
    for i, (decision, _expected_polarity) in enumerate(cases):
        persist_prediction_from_accumulated(
            {
                "fund_manager_decision": "approve",
                "final_trade_decision": decision,
                "stock_quote": {"price": 100.0},
            },
            f"sess-pol-{i}",
            "600519",
            "贵州茅台",
        )
    conn = sqlite3.connect(db)
    conn.row_factory = sqlite3.Row
    rows = conn.execute("SELECT session_id, rationale_snapshot FROM predictions").fetchall()
    got = {
        r["session_id"]: json.loads(r["rationale_snapshot"])["declared_prices"]["polarity"]
        for r in rows
    }
    assert got == {
        "sess-pol-0": "exit",
        "sess-pol-1": "short",
        "sess-pol-2": "exit",
        "sess-pol-3": None,
    }


def test_ingest_writes_horizon_explicitly(monkeypatch):
    """horizon_days 由 ingest 显式传入（不依赖表级默认值 20 隐式生效）。

    spy 到 insert_prediction 入参：删掉 ingest 的显式写入即红。
    """
    captured: dict = {}
    monkeypatch.setattr(
        "finance_agent.outcome.track_record.ingest.insert_prediction",
        lambda record, **kw: captured.update(record),
    )
    accumulated = {
        "final_trade_decision": {"action": "buy", "confidence": 0.7, "entry_price": 101.5},
        "stock_quote": {"price": 100.0},
        "langfuse_trace_id": "t1",
    }
    persist_prediction_from_accumulated(accumulated, "sess-h", "600519", "贵州茅台")
    assert captured["horizon_days"] == 20


def test_ingest_reference_price_missing_stays_open(tmp_path, monkeypatch):
    """参考价不可得 → 存档 + 状态 open（判定不依赖参考价）。"""
    db = tmp_path / "s.db"
    monkeypatch.setenv("SESSIONS_DB_PATH", str(db))
    init_track_record_tables(db)
    accumulated = {"final_trade_decision": {"action": "watch", "confidence": 0.5}}
    persist_prediction_from_accumulated(accumulated, "sess-2", "000001", "平安银行")
    conn = sqlite3.connect(db)
    row = conn.execute("SELECT status, entry_price FROM predictions").fetchone()
    assert row[0] == "open" and row[1] is None


@pytest.mark.parametrize(
    ("action", "expected"),
    [("buy", "long"), ("sell", "short"), ("hold", "neutral"), ("watch", "neutral")],
)
def test_ingest_direction_matches_shared_mapping(monkeypatch, action, expected):
    """ingest 落库方向 = judgment.direction_for_action（Δ2T6 审查：消除第三份拷贝）。"""
    captured: dict = {}
    monkeypatch.setattr(
        "finance_agent.outcome.track_record.ingest.insert_prediction",
        lambda record, **kw: captured.update(record),
    )
    accumulated = {"final_trade_decision": {"action": action, "confidence": 0.7}}
    persist_prediction_from_accumulated(accumulated, "sess-map", "600519", "贵州茅台")
    assert captured["direction"] == expected


def test_ingest_sell_exit_persists_neutral_direction(tmp_path, monkeypatch):
    """update-exit-avoidance-semantics（#606 影响 3）：sell_type=exit 观点落库 direction=neutral。

    Previously：sell 一律 short——exit 叙事的反弹减仓带在 entry 上方（价格上涨获益），
    与做空（价格下跌获益）方向相反，horizon 做空结算对 exit 系统性反向（深南电路实证：
    反弹减仓最优执行被记 short −13.6%）。exit→neutral 走回避判定（离场后标的跑输 =
    离场正确），short 与未申报分型维持 short（回测腿/历史形态语义不变，§1.9 不追溯）。
    """
    db = tmp_path / "exit.db"
    monkeypatch.setenv("SESSIONS_DB_PATH", str(db))
    init_track_record_tables(db)
    accumulated = {
        "fund_manager_decision": "approve",
        "final_trade_decision": {
            "action": "sell",
            "sell_type": "exit",
            "confidence": 0.7,
            "exit_schedule": "分两批：现价减半、跌破600清仓",
        },
        "stock_quote": {"price": 100.0},
    }
    persist_prediction_from_accumulated(accumulated, "sess-exit-dir", "600519", "贵州茅台")
    conn = sqlite3.connect(db)
    row = conn.execute("SELECT direction, status FROM predictions").fetchone()
    conn.close()
    assert row == ("neutral", "open")


def test_ingest_rejects_quote_deviating_beyond_threshold(tmp_path, monkeypatch, caplog):
    """incident 032 根因 B：quote 与 kline 收盘偏离 >30% → 降级 kline 收盘 + WARN。

    复现生产事故形状：茅台 quote=1800 vs 实际收盘 1330（偏离 35%）。
    """
    db = tmp_path / "bad.db"
    monkeypatch.setenv("SESSIONS_DB_PATH", str(db))
    init_track_record_tables(db)
    accumulated = {
        "final_trade_decision": {"action": "buy", "confidence": 0.7},
        "stock_quote": {"price": 1800.0},
        "kline": [{"收盘": 1330.0}],
    }
    with caplog.at_level(logging.WARNING, logger="finance_agent.track_record.ingest"):
        persist_prediction_from_accumulated(accumulated, "sess-bad", "600519", "贵州茅台")
    conn = sqlite3.connect(db)
    (entry,) = conn.execute("SELECT entry_price FROM predictions").fetchone()
    conn.close()
    assert entry == pytest.approx(1330.0)
    assert any("交叉校验" in r.message for r in caplog.records)


def test_ingest_keeps_quote_within_threshold(tmp_path, monkeypatch, caplog):
    """quote 与 kline 收盘偏离在阈值内 → 现行 quote 优先语义保留。"""
    db = tmp_path / "ok.db"
    monkeypatch.setenv("SESSIONS_DB_PATH", str(db))
    init_track_record_tables(db)
    accumulated = {
        "final_trade_decision": {"action": "buy", "confidence": 0.7},
        "stock_quote": {"price": 100.5},
        "kline": [{"收盘": 100.0}],
    }
    with caplog.at_level(logging.WARNING, logger="finance_agent.track_record.ingest"):
        persist_prediction_from_accumulated(accumulated, "sess-ok", "600519", "贵州茅台")
    conn = sqlite3.connect(db)
    (entry,) = conn.execute("SELECT entry_price FROM predictions").fetchone()
    conn.close()
    assert entry == pytest.approx(100.5)
    assert not any("交叉校验" in r.message for r in caplog.records)


def test_ingest_quote_without_kline_keeps_with_warn(tmp_path, monkeypatch, caplog):
    """quote 可得但 K 线缺失（无法交叉校验）→ 保留 quote + WARN。"""
    db = tmp_path / "nok.db"
    monkeypatch.setenv("SESSIONS_DB_PATH", str(db))
    init_track_record_tables(db)
    accumulated = {
        "final_trade_decision": {"action": "buy", "confidence": 0.7},
        "stock_quote": {"price": 1800.0},
    }
    with caplog.at_level(logging.WARNING, logger="finance_agent.track_record.ingest"):
        persist_prediction_from_accumulated(accumulated, "sess-nok", "600519", "贵州茅台")
    conn = sqlite3.connect(db)
    (entry,) = conn.execute("SELECT entry_price FROM predictions").fetchone()
    conn.close()
    assert entry == pytest.approx(1800.0)
    assert any("无法交叉校验" in r.message for r in caplog.records)
