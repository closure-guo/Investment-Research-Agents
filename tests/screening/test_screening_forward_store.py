"""L2 打分分布 / 前向记账表的存储层测试（add-l2-forward-scorecard）。"""

from __future__ import annotations

from pathlib import Path

import pytest

from finance_agent.screening.ranker import Candidate
from finance_agent.screening.store import (
    list_forward_scorecard,
    list_l2_candidates,
    list_score_distribution,
    list_score_distribution_dates,
    rewrite_day_l2_board,
    upsert_forward_scorecard,
)


def _candidate(symbol: str, score: float, rank: int) -> Candidate:
    return Candidate(
        symbol=symbol,
        trade_date="2026-12-08",
        composite_score=score,
        factor_contribs=(),
        rank=rank,
    )


def _sc_row(**overrides):
    row = {
        "trade_date": "2026-12-08",
        "pool": "main",
        "horizon": 1,
        "n_codes": 100,
        "top100_mean": 0.001,
        "bottom100_mean": -0.001,
        "random100_mean": 0.0002,
        "universe_mean": 0.0005,
        "rank_ic": 0.05,
        "deciles_json": '{"0": -0.002, "9": 0.003}',
        "computed_at": "2026-12-09T17:20:00+08:00",
    }
    row.update(overrides)
    return row


# ── 分布表 ─────────────────────────────────────────────────────────────────


def test_distribution_written_and_replaced_atomically(tmp_path: Path) -> None:
    db = tmp_path / "screening.db"
    board = [_candidate("600000", 1.0, 1), _candidate("000001", 0.5, 2)]
    dist = [("600000", 1.0, 1), ("000001", 0.5, 2)]

    assert rewrite_day_l2_board("2026-12-08", board, db_path=db, distribution=dist) == 2
    rows = list_score_distribution("2026-12-08", db_path=db)
    assert [(r["symbol"], r["composite_score"], r["rank"]) for r in rows] == [
        ("600000", 1.0, 1),
        ("000001", 0.5, 2),
    ]

    # 同日重跑更小集合：旧分布行必须消失（原子替换，非 upsert 累积）
    assert rewrite_day_l2_board("2026-12-08", board[:1], db_path=db, distribution=dist[:1]) == 1
    assert [r["symbol"] for r in list_score_distribution("2026-12-08", db_path=db)] == ["600000"]

    # 空分布（降级批次语义）→ 清空
    assert rewrite_day_l2_board("2026-12-08", board[:1], db_path=db, distribution=[]) == 1
    assert list_score_distribution("2026-12-08", db_path=db) == []


def test_distribution_bad_value_keeps_old_rows(tmp_path: Path) -> None:
    db = tmp_path / "screening.db"
    board = [_candidate("600000", 1.0, 1)]
    rewrite_day_l2_board("2026-12-08", board, db_path=db, distribution=[("600000", 1.0, 1)])

    for bad in (
        [("000001", float("nan"), 2)],
        [("000001", 0.5, 0)],
        [("000001", 0.5, 2), ("000001", 0.6, 3)],
        [("", 0.5, 2)],
    ):
        with pytest.raises(ValueError):
            rewrite_day_l2_board("2026-12-08", board, db_path=db, distribution=bad)
        # 坏值不落、也不清旧行（含 l2_candidates）
        assert [r["symbol"] for r in list_score_distribution("2026-12-08", db_path=db)] == [
            "600000"
        ]
        assert [r["symbol"] for r in list_l2_candidates("2026-12-08", db_path=db)] == ["600000"]


def test_distribution_is_pool_namespaced(tmp_path: Path) -> None:
    db = tmp_path / "screening.db"
    board = [_candidate("600000", 1.0, 1)]
    rewrite_day_l2_board(
        "2026-12-08", board, db_path=db, pool="main", distribution=[("600000", 1.0, 1)]
    )
    rewrite_day_l2_board(
        "2026-12-08",
        [_candidate("300001", 0.9, 1)],
        db_path=db,
        pool="microcap",
        distribution=[("300001", 0.9, 1)],
    )
    assert [r["symbol"] for r in list_score_distribution("2026-12-08", db_path=db)] == ["600000"]
    assert [
        r["symbol"] for r in list_score_distribution("2026-12-08", db_path=db, pool="microcap")
    ] == ["300001"]


def test_distribution_dates_desc_with_limit(tmp_path: Path) -> None:
    db = tmp_path / "screening.db"
    for trade_date in ("2026-12-04", "2026-12-07", "2026-12-08"):
        rewrite_day_l2_board(
            trade_date,
            [_candidate("600000", 1.0, 1)],
            db_path=db,
            distribution=[("600000", 1.0, 1)],
        )
    assert list_score_distribution_dates(limit=2, db_path=db) == ["2026-12-08", "2026-12-07"]
    assert list_score_distribution_dates(limit=10, db_path=db) == [
        "2026-12-08",
        "2026-12-07",
        "2026-12-04",
    ]


# ── 记账表 ─────────────────────────────────────────────────────────────────


def test_forward_scorecard_upsert_idempotent_and_filtered(tmp_path: Path) -> None:
    db = tmp_path / "screening.db"
    rows = [
        _sc_row(trade_date="2026-12-04"),
        _sc_row(trade_date="2026-12-08", horizon=5),
    ]
    assert upsert_forward_scorecard(rows, db_path=db) == 2
    assert upsert_forward_scorecard(rows, db_path=db) == 2  # 幂等覆盖

    main = list_forward_scorecard(pool="main", horizon=1, db_path=db)
    assert len(main) == 1
    assert main[0]["trade_date"] == "2026-12-04"
    assert main[0]["top100_mean"] == pytest.approx(0.001)

    assert list_forward_scorecard(pool="main", horizon=5, db_path=db)[0]["trade_date"] == (
        "2026-12-08"
    )
    assert list_forward_scorecard(pool="microcap", db_path=db) == []
    assert len(list_forward_scorecard(pool="main", db_path=db)) == 2


def test_forward_scorecard_limit_returns_recent_rows_ascending(tmp_path: Path) -> None:
    db = tmp_path / "screening.db"
    upsert_forward_scorecard(
        [_sc_row(trade_date=d) for d in ("2026-12-01", "2026-12-02", "2026-12-03")],
        db_path=db,
    )
    rows = list_forward_scorecard(pool="main", horizon=1, limit=2, db_path=db)
    assert [r["trade_date"] for r in rows] == ["2026-12-02", "2026-12-03"]


def test_forward_scorecard_bad_rows_fail_loud_without_partial_write(tmp_path: Path) -> None:
    db = tmp_path / "screening.db"
    for bad in (
        _sc_row(horizon=2),
        _sc_row(top100_mean=float("inf")),
        _sc_row(computed_at=""),
        _sc_row(deciles_json="not-json"),
        _sc_row(pool="unknown"),
    ):
        with pytest.raises(ValueError):
            upsert_forward_scorecard([_sc_row(), bad], db_path=db)
        assert list_forward_scorecard(pool="main", db_path=db) == []


def test_forward_scorecard_accepts_null_optional_fields(tmp_path: Path) -> None:
    db = tmp_path / "screening.db"
    upsert_forward_scorecard(
        [
            _sc_row(
                rank_ic=None,
                deciles_json=None,
                top100_mean=None,
                bottom100_mean=None,
                random100_mean=None,
                universe_mean=None,
            )
        ],
        db_path=db,
    )
    row = list_forward_scorecard(pool="main", horizon=1, db_path=db)[0]
    assert row["rank_ic"] is None
    assert row["deciles_json"] is None
