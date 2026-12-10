"""read_close_qfq_map / read_trade_date_axis 的只读语义测试（L2 前向记账取数）。"""

from __future__ import annotations

from pathlib import Path

import pytest

from finance_agent.data.snapshot import (
    SnapshotError,
    init_snapshot_db,
    read_close_qfq_map,
    read_trade_date_axis,
    write_snapshot_rows_bulk,
)


def _seed(db: Path) -> None:
    init_snapshot_db(db)
    write_snapshot_rows_bulk(
        [
            {"trade_date": "2026-12-01", "code": "600000", "close_raw": 10.0, "close_qfq": 20.0},
            {"trade_date": "2026-12-02", "code": "600000", "close_raw": 10.5, "close_qfq": 21.0},
            {"trade_date": "2026-12-02", "code": "000001", "close_raw": 8.0, "close_qfq": 16.0},
            # close_qfq 缺失行必须被排除（不补 0、不回退 close_raw）
            {"trade_date": "2026-12-02", "code": "600519", "close_raw": 1500.0, "close_qfq": None},
        ],
        db_path=db,
    )


def test_close_qfq_map_returns_adjusted_closes(tmp_path: Path) -> None:
    db = tmp_path / "snapshot.db"
    _seed(db)
    out = read_close_qfq_map(["2026-12-02"], db_path=db)
    assert out == {"2026-12-02": {"600000": 21.0, "000001": 16.0}}


def test_close_qfq_map_multiple_dates(tmp_path: Path) -> None:
    db = tmp_path / "snapshot.db"
    _seed(db)
    out = read_close_qfq_map(["2026-12-01", "2026-12-02"], db_path=db)
    assert out["2026-12-01"] == {"600000": 20.0}
    assert out["2026-12-02"] == {"600000": 21.0, "000001": 16.0}


def test_close_qfq_map_empty_input_and_missing_db(tmp_path: Path) -> None:
    assert read_close_qfq_map([], db_path=tmp_path / "snapshot.db") == {}
    assert read_close_qfq_map(["2026-12-02"], db_path=tmp_path / "missing.db") == {}


def test_close_qfq_map_rejects_non_canonical_date(tmp_path: Path) -> None:
    with pytest.raises(SnapshotError):
        read_close_qfq_map(["2026/12/02"], db_path=tmp_path / "snapshot.db")


def test_trade_date_axis_is_sorted_unique_within_range(tmp_path: Path) -> None:
    db = tmp_path / "snapshot.db"
    _seed(db)
    assert read_trade_date_axis("2026-12-01", "2026-12-02", db_path=db) == [
        "2026-12-01",
        "2026-12-02",
    ]
    assert read_trade_date_axis("2026-12-01", "2026-12-01", db_path=db) == ["2026-12-01"]
    assert read_trade_date_axis("2026-12-03", "2026-12-04", db_path=db) == []
    assert read_trade_date_axis("2026-12-02", "2026-12-01", db_path=db) == []


def test_trade_date_axis_missing_db_and_bad_date(tmp_path: Path) -> None:
    assert read_trade_date_axis("2026-12-01", "2026-12-02", db_path=tmp_path / "missing.db") == []
    with pytest.raises(SnapshotError):
        read_trade_date_axis("20261201", "2026-12-02", db_path=tmp_path / "snapshot.db")
