"""L2 前向记账纯函数测试（add-l2-forward-scorecard）：口径与确定性。"""

from __future__ import annotations

import json
from datetime import date, timedelta

import pytest

from finance_agent.screening.forward import (
    HORIZONS,
    compute_day_scorecard,
    missing_horizons,
)


def _dates(count: int, start: date = date(2026, 11, 1)) -> list[str]:
    return [(start + timedelta(days=index)).isoformat() for index in range(count)]


def _distribution(count: int) -> list[tuple[str, float]]:
    """分数严格降序（= rank 顺序），收益与分数同向 → 理想排序夹具。"""
    return [(f"{600000 + index:06d}", 1.0 - index / count) for index in range(count)]


def _closes(
    trade_dates: list[str],
    distribution: list[tuple[str, float]],
    *,
    slope: float = 0.001,
) -> dict[str, dict[str, float]]:
    return {
        trade_date: {symbol: 1.0 + index * slope * score for symbol, score in distribution}
        for index, trade_date in enumerate(trade_dates)
    }


def test_rows_have_three_horizons_and_sane_ordering() -> None:
    dates = _dates(31)
    distribution = _distribution(300)
    closes = _closes(dates, distribution)
    trade_date = dates[10]

    rows = compute_day_scorecard(
        trade_date=trade_date,
        pool="main",
        distribution=distribution,
        close_by_date=closes,
        trade_dates=dates,
    )

    assert [row["horizon"] for row in rows] == [1, 5, 20]
    for row in rows:
        assert row["trade_date"] == trade_date
        assert row["pool"] == "main"
        assert row["n_codes"] == 300
        assert row["top100_mean"] > row["universe_mean"] > row["bottom100_mean"]
        assert row["rank_ic"] is not None and row["rank_ic"] > 0.99
        deciles = json.loads(row["deciles_json"])
        assert sorted(deciles, key=int) == [str(index) for index in range(10)]
        values = [deciles[str(index)] for index in range(10)]
        assert all(left < right for left, right in zip(values, values[1:], strict=False))
    # 时钟由作业注入（纯函数不定时、不写库）
    assert "computed_at" not in rows[0]


def test_missing_exit_prices_skip_horizon_and_report_pending() -> None:
    dates = _dates(13)
    distribution = _distribution(60)
    closes = _closes(dates, distribution)

    rows = compute_day_scorecard(
        trade_date=dates[10],
        pool="main",
        distribution=distribution,
        close_by_date=closes,
        trade_dates=dates,
    )
    assert [row["horizon"] for row in rows] == [1]  # t+5/t+20 尚未到期
    assert missing_horizons(dates[10], dates) == (5, 20)
    assert missing_horizons(dates[12], dates) == HORIZONS


def test_missing_returns_are_excluded_not_zeroed() -> None:
    dates = _dates(3)
    distribution = _distribution(150)
    closes = _closes(dates, distribution)
    trade_date, exit_date = dates[0], dates[1]
    missing = [distribution[0][0], distribution[1][0], distribution[50][0]]
    for code in missing:
        del closes[exit_date][code]

    rows = compute_day_scorecard(
        trade_date=trade_date,
        pool="main",
        distribution=distribution,
        close_by_date=closes,
        trade_dates=dates,
    )
    row = rows[0]
    assert row["horizon"] == 1
    assert row["n_codes"] == 147

    returns = {
        code: closes[exit_date][code] / closes[trade_date][code] - 1
        for code, _ in distribution
        if code in closes[exit_date]
    }
    top_codes = [code for code, _ in distribution[:100] if code in returns]
    assert len(top_codes) == 97  # Top-100 中 3 只无收益 → 剔除
    assert row["top100_mean"] == pytest.approx(
        sum(returns[code] for code in top_codes) / len(top_codes)
    )
    assert row["bottom100_mean"] == pytest.approx(
        sum(returns[code] for code, _ in distribution[-100:] if code in returns)
        / len([code for code, _ in distribution[-100:] if code in returns])
    )
    assert row["universe_mean"] == pytest.approx(sum(returns.values()) / len(returns))


def test_random_baseline_deterministic_across_runs() -> None:
    dates = _dates(6)
    distribution = _distribution(200)
    closes = _closes(dates, distribution)
    kwargs: dict[str, object] = {
        "trade_date": dates[0],
        "pool": "main",
        "distribution": distribution,
        "close_by_date": closes,
        "trade_dates": dates,
    }
    first = compute_day_scorecard(**kwargs)
    second = compute_day_scorecard(**kwargs)
    assert first == second
    # 不同 (trade_date, pool) 派生不同抽样种子：换池后随机基准重抽
    microcap = compute_day_scorecard(**{**kwargs, "pool": "microcap"})
    assert microcap[0]["random100_mean"] != first[0]["random100_mean"]


def test_deciles_and_rank_ic_null_when_sample_too_small() -> None:
    dates = _dates(2)
    distribution = _distribution(4)
    closes = _closes(dates, distribution)

    rows = compute_day_scorecard(
        trade_date=dates[0],
        pool="main",
        distribution=distribution,
        close_by_date=closes,
        trade_dates=dates,
    )
    assert rows[0]["deciles_json"] is None  # 桶数 < 5
    assert rows[0]["rank_ic"] is None  # 样本 < 30


def test_constant_scores_give_null_rank_ic() -> None:
    dates = _dates(2)
    distribution = [(f"{600000 + index:06d}", 1.0) for index in range(40)]
    closes = _closes(dates, distribution)

    rows = compute_day_scorecard(
        trade_date=dates[0],
        pool="main",
        distribution=distribution,
        close_by_date=closes,
        trade_dates=dates,
    )
    assert rows[0]["rank_ic"] is None
    assert rows[0]["deciles_json"] is None


def test_unknown_pool_rejected() -> None:
    dates = _dates(2)
    distribution = _distribution(3)
    with pytest.raises(ValueError):
        compute_day_scorecard(
            trade_date=dates[0],
            pool="other",
            distribution=distribution,
            close_by_date=_closes(dates, distribution),
            trade_dates=dates,
        )


def test_trade_date_not_in_axis_yields_no_rows() -> None:
    dates = _dates(3)
    distribution = _distribution(3)
    rows = compute_day_scorecard(
        trade_date="2026-10-01",
        pool="main",
        distribution=distribution,
        close_by_date=_closes(dates, distribution),
        trade_dates=dates,
    )
    assert rows == []
    assert missing_horizons("2026-10-01", dates) == HORIZONS
