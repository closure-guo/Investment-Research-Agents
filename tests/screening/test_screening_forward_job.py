"""L2 前向记账日频作业测试（add-l2-forward-scorecard）。"""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

from finance_agent.data.snapshot import write_snapshot_rows
from finance_agent.outcome.ops import jobs
from finance_agent.screening.forward_job import run_l2_forward_scorecard
from finance_agent.screening.ranker import Candidate
from finance_agent.screening.store import (
    list_forward_scorecard,
    rewrite_day_l2_board,
)


def _dates(count: int, start: date = date(2026, 11, 1)) -> list[str]:
    return [(start + timedelta(days=index)).isoformat() for index in range(count)]


def _seed_snapshot(db: Path, trade_dates: list[str], count: int = 8) -> None:
    distribution = [(f"{600000 + index:06d}", 1.0 - index / count) for index in range(count)]
    for index, trade_date in enumerate(trade_dates):
        write_snapshot_rows(
            trade_date,
            [
                {
                    "code": symbol,
                    "close_raw": 1.0 + index * 0.001 * score,
                    "close_qfq": 1.0 + index * 0.001 * score,
                }
                for symbol, score in distribution
            ],
            db_path=db,
        )


def _seed_distribution(db: Path, trade_date: str, *, pool: str = "main", count: int = 8) -> None:
    pairs = [(f"{600000 + index:06d}", 1.0 - index / count) for index in range(count)]
    candidates = [
        Candidate(
            symbol=symbol,
            trade_date=trade_date,
            composite_score=score,
            factor_contribs=(),
            rank=rank,
        )
        for rank, (symbol, score) in enumerate(pairs, 1)
    ]
    rewrite_day_l2_board(
        trade_date,
        candidates,
        db_path=db,
        pool=pool,
        distribution=[(symbol, score, rank) for rank, (symbol, score) in enumerate(pairs, 1)],
    )


def test_job_writes_rows_for_due_horizons_and_is_idempotent(tmp_path: Path) -> None:
    screening_db = tmp_path / "screening.db"
    snapshot_db = tmp_path / "snapshot.db"
    dates = _dates(3)
    _seed_snapshot(snapshot_db, dates)
    _seed_distribution(screening_db, dates[0])
    _seed_distribution(screening_db, dates[1])

    result = run_l2_forward_scorecard(
        db_path=screening_db, snapshot_db_path=snapshot_db, as_of=dates[2]
    )
    assert result == {
        "distribution_dates": 2,
        "dates_written": 2,
        "rows_written": 2,
        "pending": 4,  # 两日各缺 t+5/t+20
        "verdict_rows_updated": 0,
    }
    rows = list_forward_scorecard(pool="main", db_path=screening_db)
    assert [(row["trade_date"], row["horizon"]) for row in rows] == [
        (dates[0], 1),
        (dates[1], 1),
    ]
    assert all(row["computed_at"] for row in rows)
    assert all(row["n_codes"] == 8 for row in rows)

    # 重跑幂等：行数不翻倍
    again = run_l2_forward_scorecard(
        db_path=screening_db, snapshot_db_path=snapshot_db, as_of=dates[2]
    )
    assert again["rows_written"] == 2
    assert len(list_forward_scorecard(pool="main", db_path=screening_db)) == 2


def test_job_skips_undue_horizon_and_reports_pending(tmp_path: Path) -> None:
    screening_db = tmp_path / "screening.db"
    snapshot_db = tmp_path / "snapshot.db"
    dates = _dates(21)
    _seed_snapshot(snapshot_db, dates)
    _seed_distribution(screening_db, dates[0])

    result = run_l2_forward_scorecard(
        db_path=screening_db, snapshot_db_path=snapshot_db, as_of=dates[19]
    )
    assert result["rows_written"] == 2
    assert result["pending"] == 1  # t+20 未到期
    rows = list_forward_scorecard(pool="main", db_path=screening_db)
    assert [row["horizon"] for row in rows] == [1, 5]


def test_job_is_pool_namespaced(tmp_path: Path) -> None:
    screening_db = tmp_path / "screening.db"
    snapshot_db = tmp_path / "snapshot.db"
    dates = _dates(2)
    _seed_snapshot(snapshot_db, dates)
    _seed_distribution(screening_db, dates[0], pool="main")
    _seed_distribution(screening_db, dates[0], pool="microcap")

    result = run_l2_forward_scorecard(
        db_path=screening_db, snapshot_db_path=snapshot_db, as_of=dates[1]
    )
    assert result["rows_written"] == 2
    assert len(list_forward_scorecard(pool="main", db_path=screening_db)) == 1
    assert len(list_forward_scorecard(pool="microcap", db_path=screening_db)) == 1


def test_job_no_distribution_is_noop(tmp_path: Path) -> None:
    result = run_l2_forward_scorecard(
        db_path=tmp_path / "screening.db",
        snapshot_db_path=tmp_path / "snapshot.db",
        as_of="2026-11-02",
    )
    assert result == {
        "distribution_dates": 0,
        "dates_written": 0,
        "rows_written": 0,
        "pending": 0,
        "verdict_rows_updated": 0,
    }


def test_job_missing_snapshot_writes_nothing_but_counts_pending(tmp_path: Path) -> None:
    screening_db = tmp_path / "screening.db"
    _seed_distribution(screening_db, "2026-11-01")

    result = run_l2_forward_scorecard(
        db_path=screening_db,
        snapshot_db_path=tmp_path / "missing.db",
        as_of="2026-11-02",
    )
    assert result["rows_written"] == 0
    assert result["pending"] == 3
    assert list_forward_scorecard(pool="main", db_path=screening_db) == []


def test_job_registered_with_1720_schedule() -> None:
    assert "l2_forward_scorecard_daily" in jobs.JOB_IDS
    assert jobs.JOB_LABELS["l2_forward_scorecard_daily"] == "L2 前向记账"
    assert jobs.JOB_FUNCS["l2_forward_scorecard_daily"] is run_l2_forward_scorecard
    schedule = jobs.SCHEDULES["l2_forward_scorecard_daily"]
    assert (schedule["day_of_week"], schedule["hour"], schedule["minute"]) == (
        "mon-fri",
        17,
        20,
    )
    assert schedule["timezone"] == "Asia/Shanghai"
    # JOB_IDS 顺序：月度任务之前（既有展示顺序断言依赖）
    assert jobs.JOB_IDS.index("l2_forward_scorecard_daily") < jobs.JOB_IDS.index(
        "memory_extract_monthly"
    )
