from __future__ import annotations

import importlib.util
import math
import sqlite3
from pathlib import Path

import pandas as pd
import pytest

_ROOT = Path(__file__).parents[2]
_SCRIPTS = _ROOT / "tests" / "scripts"
_PREREG_DIR = _ROOT / "evals" / "ablation" / "preregister"


def _load(name: str, filename: str):
    spec = importlib.util.spec_from_file_location(name, _SCRIPTS / filename)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


rev = _load("analyst_revision_probe", "analyst_revision_probe.py")
rank = _load("pool_ranking_shadow", "pool_ranking_shadow.py")


# ── 预登记门禁 ─────────────────────────────────────────────────────────────


def test_real_preregisters_pass_gate() -> None:
    for filename in (
        "2026-12-19-analyst-revision-factors-probe.md",
        "2026-12-19-pool-relative-ranking-shadow.md",
    ):
        fields, digest = rev.check_preregister(_PREREG_DIR / filename)
        assert len(digest) == 64
        for key in rev.REQUIRED_FIELDS:
            assert fields[key].strip()


def test_preregister_rejects_missing_field_and_bare_threshold(tmp_path: Path) -> None:
    source = (_PREREG_DIR / "2026-12-19-analyst-revision-factors-probe.md").read_text(
        encoding="utf-8"
    )
    missing = source.replace("- 泄漏控制:", "- 【删去】泄漏控制:")
    p1 = tmp_path / "missing.md"
    p1.write_text(missing, encoding="utf-8")
    with pytest.raises(SystemExit):
        rev.check_preregister(p1)
    bare = "\n".join(
        "- 决策阈值: 0.3" if line.startswith("- 决策阈值:") else line
        for line in source.splitlines()
    )
    p2 = tmp_path / "bare.md"
    p2.write_text(bare, encoding="utf-8")
    with pytest.raises(SystemExit):
        rev.check_preregister(p2)


# ── 慢因子派生 ─────────────────────────────────────────────────────────────


def test_effective_snapshot_date_is_strictly_before_trade_date() -> None:
    snaps = ["2026-10-20", "2026-10-21"]
    assert rev.current_snapshot_date(snaps, "2026-10-21") == "2026-10-20"
    assert rev.current_snapshot_date(snaps, "2026-10-20") is None
    assert rev.current_snapshot_date(snaps, "2026-10-22") == "2026-10-21"


def test_baseline_snapshot_date_uses_30_calendar_days() -> None:
    snaps = ["2026-10-20", "2026-10-21", "2026-11-19", "2026-11-20"]
    assert rev.baseline_snapshot_date(snaps, "2026-11-20") == "2026-10-21"
    assert rev.baseline_snapshot_date(snaps, "2026-11-19") == "2026-10-20"
    assert rev.baseline_snapshot_date(snaps, "2026-10-21") is None


def test_derive_revision_factors_formulas_and_t_plus_1() -> None:
    panel_dates = ["2026-11-20", "2026-11-23"]
    codes = ["000001", "000002", "000003"]
    snaps = {
        "2026-10-20": {"000001": (10.0, 2.0), "000002": (4.0, -1.0), "000003": (1.0, 0.0)},
        "2026-11-19": {"000001": (12.0, 3.0), "000002": (8.0, -2.0), "000003": (2.0, 0.0)},
        "2026-11-20": {"000001": (99.0, 99.0)},  # D 日当天快照不能用于 D 日（须 T+1）
    }
    snap_dates = ["2026-10-20", "2026-11-19", "2026-11-20"]
    events = [
        ("2026-11-19", "000001", 1),
        ("2026-11-19", "000001", -1),
        ("2026-11-20", "000002", 1),  # 11-20 的事件只能在 11-23 生效
        ("2026-10-01", "000003", 1),  # 窗口外
    ]
    frames, meta = rev.derive_revision_factors(panel_dates, codes, snaps, snap_dates, events)
    # 11-20 用 11-19 快照对比 10-20 基线（11-19-30d=10-20）
    assert math.isclose(frames["eps_rev_1m"].loc["2026-11-20", "000001"], (3.0 - 2.0) / 2.0)
    # eps_then=-1 → 分母取绝对值 1 → (-2 - (-1))/1 = -1.0
    assert math.isclose(frames["eps_rev_1m"].loc["2026-11-20", "000002"], -1.0)
    # eps_then=0 → NaN
    assert math.isnan(frames["eps_rev_1m"].loc["2026-11-20", "000003"])
    assert math.isclose(frames["coverage_chg_1m"].loc["2026-11-20", "000001"], (12.0 - 10.0) / 10.0)
    # 11-20 快照只作用于 11-23；但 11-23 的基线=10-24，仅 10-20 可用 → 相对 10-20
    # 11-20 快照只有 000001，且 base 10-20 存在 → 3.0? no: 11-23 cur=11-20 snap (99,99)
    assert math.isclose(frames["eps_rev_1m"].loc["2026-11-23", "000001"], (99.0 - 2.0) / 2.0)
    # rating：11-20 窗口 (10-21, 11-19] 内 +1-1=0 → 000001 有值 0；11-20 事件→11-23
    assert frames["rating_chg_1m"].loc["2026-11-20", "000001"] == 0.0
    assert frames["rating_chg_1m"].loc["2026-11-23", "000002"] == 1.0
    assert "2026-11-20" in meta["trade_dates_with_value"]["eps_rev_1m"]


def test_ic_stats_basic() -> None:
    s = pd.Series({1: 0.1, 2: 0.2, 3: -0.1, 4: 0.2}, dtype=float)
    got = rev.ic_stats(s)
    assert got["n"] == 4
    assert math.isclose(got["mean"], 0.1)
    assert math.isclose(got["icir"], 0.1 / s.std(ddof=1))
    assert got["positive_rate"] == 0.75


def test_classify_factor_three_way() -> None:
    meta = {"trade_dates_with_value": {"eps_rev_1m": ["2026-11-20"] * 20}}
    base = {"T+1": {"ic_min20": {"n": 20, "mean": 0.03, "icir": 0.35}}}
    assert (
        rev.classify_factor(
            factor="eps_rev_1m",
            horizon_stats=base,
            redundancy={"max_abs_corr": 0.5},
            meta=meta,
        )["label"]
        == "early_positive"
    )
    weak = {"T+1": {"ic_min20": {"n": 20, "mean": 0.01, "icir": 0.05}}}
    assert (
        rev.classify_factor(
            factor="eps_rev_1m", horizon_stats=weak, redundancy={"max_abs_corr": 0.5}, meta=meta
        )["label"]
        == "early_negative"
    )
    mid = {"T+1": {"ic_min20": {"n": 20, "mean": 0.01, "icir": 0.2}}}
    assert (
        rev.classify_factor(
            factor="eps_rev_1m", horizon_stats=mid, redundancy={"max_abs_corr": 0.5}, meta=meta
        )["label"]
        == "unclear"
    )


# ── 相对排序影子臂 ─────────────────────────────────────────────────────────


def test_validate_ranking() -> None:
    syms = [f"{i:06d}" for i in range(10)]
    payload = {"ranking": syms[::-1], "top_reason": "x"}
    got, err = rank.validate_ranking(payload, syms)
    assert err is None and got == syms[::-1]
    _, err = rank.validate_ranking({"ranking": syms[:-1]}, syms)
    assert err is not None
    _, err = rank.validate_ranking({"ranking": [syms[0]] * 10}, syms)
    assert err is not None
    bad = syms[:9] + ["999999"]
    _, err = rank.validate_ranking({"ranking": bad}, syms)
    assert err is not None


def test_build_prompt_is_stable_and_contains_rows() -> None:
    rows = [
        {
            "code": f"{i:06d}",
            "name": f"股票{i}",
            "l2_rank": i + 1,
            "score": 1.0 - i * 0.01,
            "consecutive_days": 2,
            "ret1": 0.01,
            "ret5": -0.02,
            "ret20": 0.03,
            "vol20": 0.02,
            "vol_ratio": 1.1,
            "dist_ma20": 0.01,
            "avg_amount20": 0.5,
            "turnover": 1.2,
            "float_cap": 30.0,
            "report_count": None,
            "eps_y1": None,
            "ratings": None,
            "is_st": 0,
        }
        for i in range(10)
    ]
    p1 = rank.build_prompt("2026-12-17", "main", rows)
    p2 = rank.build_prompt("2026-12-17", "main", rows)
    assert p1 == p2
    assert "2026-12-17" in p1 and "000005" in p1 and "股票5" in p1
    assert "只做相对排序" in p1


def test_score_pool_day_top2_and_rank_ic() -> None:
    dates = ["2026-12-17", "2026-12-18"]
    syms = [f"s{i}" for i in range(10)]
    close = (
        pd.DataFrame(
            {"code": syms, "2026-12-17": [10.0] * 10, "2026-12-18": [10.0 + i for i in range(10)]}
        )
        .set_index("code")
        .T
    )
    ranking = list(reversed(syms))  # s9 最看好 → 与收益 s9>...>s0 完全一致
    l2 = {s: i + 1 for i, s in enumerate(syms)}
    scores = rank.score_pool_day(
        ranking,
        close=close,
        trade_dates=dates,
        trade_date="2026-12-17",
        all_symbols=syms,
        l2_rank=l2,
        horizons=(1,),
        entry_lag=0,
    )
    assert len(scores) == 1
    d = scores[0]
    pool_mean = sum(i / 10 for i in range(10)) / 10
    top2_mean = (0.9 + 0.8) / 2
    assert math.isclose(d["top2_excess"], top2_mean - pool_mean)
    assert d["rank_ic"] == pytest.approx(1.0)  # ranking matches returns perfectly
    assert d["random_pct"] == pytest.approx(1 / 45)
    assert d["n_valid"] == 10


def test_aggregate_metric() -> None:
    rows = [{"x": 0.01}, {"x": 0.02}, {"x": -0.005}, {"x": 0.015}]
    out = rank.aggregate_metric(rows, "x")
    assert out["n"] == 4
    assert out["mean"] == pytest.approx(0.01)
    assert out["win_rate"] == 0.75
    assert out["ci_low"] < out["mean"] < out["ci_high"]
    assert rank.aggregate_metric([], "x")["n"] == 0


def test_load_sample_pairs_requires_10_and_selection_pool(tmp_path: Path) -> None:
    db = tmp_path / "screening.db"
    con = sqlite3.connect(db)
    con.executescript(
        """
        CREATE TABLE pool_analysis_runs (
            trade_date TEXT, pool TEXT, symbol TEXT, session_id TEXT, status TEXT,
            error TEXT, created_at TEXT, updated_at TEXT
        );
        CREATE TABLE selection_pool (
            trade_date TEXT, pool TEXT, symbol TEXT, composite_score REAL, rank INTEGER,
            consecutive_days INTEGER, l3_verdict TEXT, l3_reason TEXT,
            factor_contribs_json TEXT, stock_name TEXT
        );
        """
    )
    for i in range(10):
        con.execute(
            "INSERT INTO pool_analysis_runs VALUES (?,?,?,?,?,?,?,?)",
            ("2026-12-17", "main", f"{i:06d}", "sid", "completed", None, "", ""),
        )
        con.execute(
            "INSERT INTO selection_pool VALUES (?,?,?,?,?,?,?,?,?,?)",
            (
                "2026-12-17",
                "main",
                f"{i:06d}",
                1.0 - i * 0.01,
                i + 1,
                2,
                "keep",
                "",
                "[]",
                f"股票{i}",
            ),
        )
    # 另一个日期只有 9 只 → 排除
    for i in range(9):
        con.execute(
            "INSERT INTO pool_analysis_runs VALUES (?,?,?,?,?,?,?,?)",
            ("2026-12-16", "main", f"{i:06d}", "sid", "completed", None, "", ""),
        )
        con.execute(
            "INSERT INTO selection_pool VALUES (?,?,?,?,?,?,?,?,?,?)",
            ("2026-12-16", "main", f"{i:06d}", 1.0, i + 1, 2, "keep", "", "[]", f"股票{i}"),
        )
    con.commit()
    con.close()
    pairs = rank.load_sample_pairs(db, start="2026-12-16", end="2026-12-17")
    assert len(pairs) == 1
    assert pairs[0]["trade_date"] == "2026-12-17"
    assert pairs[0]["symbols"] == [f"{i:06d}" for i in range(10)]
