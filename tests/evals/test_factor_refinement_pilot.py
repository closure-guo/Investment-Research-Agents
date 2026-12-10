from __future__ import annotations

import argparse
import importlib.util
import json
import sqlite3
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

_SCRIPT = Path(__file__).parents[2] / "scripts" / "factor_refinement_pilot.py"
_PREREG = (
    Path(__file__).parents[2] / "evals/ablation/preregister/2026-12-07-targeted-refinement-pilot.md"
)


def _load():
    spec = importlib.util.spec_from_file_location("factor_refinement_pilot", _SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    # dataclass（from __future__ import annotations）按 cls.__module__ 回查 sys.modules
    # 解析字符串注解——不注册则 Ctx 定义时 AttributeError。
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def _synthetic_ctx(*, val_noise: bool = False, n_days: int = 80, n_stocks: int = 40):
    """40 只 × 80 个交易日的合成面板（训练 56 / 验证 24）；val_noise 只改验证段远期收益。

    val_noise 必须非退化（符号翻转）：常数远期收益会让验证日 IC 全 NaN，全样本
    （泄漏）实现也会返回相同体检单，测试便无法区分泄漏。
    """
    from finance_agent.factors.eval_engine import MarketPanel, forward_returns
    from finance_agent.factors.validate import _purge_boundary_dates, train_validation_split

    mod = _load()
    rng = np.random.default_rng(7)
    dates = [f"2025-{1 + i // 28:02d}-{1 + i % 28:02d}" for i in range(n_days)]
    codes = [f"{600000 + i:06d}" for i in range(n_stocks)]
    close = pd.DataFrame(
        np.cumprod(1 + rng.normal(0, 0.01, size=(n_days, n_stocks)), axis=0) * 10.0,
        index=dates,
        columns=codes,
    )
    volume = pd.DataFrame(
        rng.integers(100_000, 1_000_000, size=(n_days, n_stocks)).astype(float),
        index=dates,
        columns=codes,
    )
    spread = pd.DataFrame(
        rng.uniform(0.001, 0.02, size=(n_days, n_stocks)), index=dates, columns=codes
    )
    panel = MarketPanel(
        fields={
            "open": close * (1 + rng.normal(0, 0.002, size=(n_days, n_stocks))),
            "high": close * (1 + spread),
            "low": close * (1 - spread),
            "close": close,
            "volume": volume,
            "amount": close * volume,
        },
        rows_present=None,
        groups=None,
    )
    fwd = forward_returns(close)
    if val_noise:
        cut = int(n_days * 0.7)
        fwd.iloc[cut:] = fwd.iloc[cut:] * -1.0  # 符号翻转：非退化，验证日 IC 不再 NaN
    train, val = train_validation_split(dates)
    return mod.Ctx(
        panel=panel,
        fwd=fwd,
        pool=[],
        pool_train_ic={},
        train_dates=_purge_boundary_dates(train),
        val_dates=val,
        lib=Path("/tmp/nonexistent.db"),  # noqa: S108 — 从不打开的占位路径
    )


def _synthetic_library(path: Path) -> Path:
    from finance_agent.factors.library import init_library

    init_library(path)
    return path


def test_prereg_accepts_real_file() -> None:
    mod = _load()
    fields, digest = mod.check_preregister(_PREREG)
    for key in mod.PREREG_REQUIRED:
        assert fields[key].strip()
    assert len(digest) == 64


def test_prereg_rejects_missing_field(tmp_path: Path) -> None:
    mod = _load()
    text = _PREREG.read_text(encoding="utf-8").replace("- 泄漏控制:", "- 【删去】泄漏控制:")
    target = tmp_path / "prereg.md"
    target.write_text(text, encoding="utf-8")
    with pytest.raises(SystemExit):
        mod.check_preregister(target)


def test_prereg_rejects_bare_threshold(tmp_path: Path) -> None:
    mod = _load()
    text = _PREREG.read_text(encoding="utf-8")
    lines = [
        "- 决策阈值: 5" if line.startswith("- 决策阈值:") else line for line in text.splitlines()
    ]
    target = tmp_path / "prereg.md"
    target.write_text("\n".join(lines), encoding="utf-8")
    with pytest.raises(SystemExit):
        mod.check_preregister(target)


def test_gate_order_matches_production() -> None:
    mod = _load()
    assert mod.GATE_ORDER == (
        "g0_dedup",
        "g1_field_precheck",
        "g1_coverage",
        "g2_icir",
        "g2_monotonicity",
        "g3_significance",
        "g4_pool",
        "g5_oos",
    )


def test_script_never_persists() -> None:
    import ast

    tree = ast.parse(_SCRIPT.read_text(encoding="utf-8"))
    forbidden = {
        "admit_candidates",
        "_persist_rejection",
        "record_rejected_factor",
        "add_factor",
        "set_status",
        "record_ic",
        "reset_factor_library",
        "record_admission_ledger",
    }
    called: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            func = node.func
            if isinstance(func, ast.Name):
                called.add(func.id)
            elif isinstance(func, ast.Attribute):
                called.add(func.attr)
    assert not (called & forbidden)


def test_evaluate_returns_all_gates(tmp_path: Path) -> None:
    from finance_agent.factors.validate import _PoolEvalCache

    mod = _load()
    ctx = _synthetic_ctx()
    ctx.lib = _synthetic_library(tmp_path / "lib.db")  # init_library + 空库
    outcome = mod.evaluate_expression(
        "sub(div(volume, ts_mean(volume, 20)), 1)", ctx=ctx, pool_cache=_PoolEvalCache()
    )
    assert outcome["parse_ok"] is True
    assert set(outcome["gates"]) == set(mod.GATE_ORDER)
    assert outcome["first_fail"] in mod.GATE_ORDER


def test_evaluate_stops_at_field_precheck(tmp_path: Path) -> None:
    from finance_agent.factors.validate import _PoolEvalCache

    mod = _load()
    ctx = _synthetic_ctx()  # 只有 6 个价量字段，无 float_cap
    ctx.lib = _synthetic_library(tmp_path / "lib.db")
    outcome = mod.evaluate_expression("div(close, float_cap)", ctx=ctx, pool_cache=_PoolEvalCache())
    assert outcome["first_fail"] == "g1_field_precheck"
    assert outcome["gates"]["g1_field_precheck"]["passed"] is False
    assert outcome["gates"]["g1_field_precheck"]["detail"]["missing_fields"] == ["float_cap"]
    assert all(not outcome["gates"][name]["passed"] for name in mod.GATE_ORDER[2:])
    assert all(outcome["gates"][name]["reason"] == "not_evaluated" for name in mod.GATE_ORDER[2:])


def test_evaluate_dedup_first_fail_beats_precheck(tmp_path: Path) -> None:
    from finance_agent.factors.library import add_factor
    from finance_agent.factors.validate import _PoolEvalCache

    mod = _load()
    ctx = _synthetic_ctx()
    ctx.lib = _synthetic_library(tmp_path / "lib.db")
    add_factor(
        expression="div(close, float_cap)",
        hypothesis="h" * 30,
        category="价量",
        status="active",
        db_path=ctx.lib,
    )
    outcome = mod.evaluate_expression("div(close, float_cap)", ctx=ctx, pool_cache=_PoolEvalCache())
    # 同构命中（闸 0）早于字段预检：首拒闸必须是 g0_dedup，不是 g1_field_precheck
    assert outcome["gates"]["g0_dedup"]["passed"] is False
    assert outcome["gates"]["g1_field_precheck"]["passed"] is False
    assert outcome["first_fail"] == "g0_dedup"


def test_gate_record_coerces_numpy_and_nonfinite() -> None:
    from finance_agent.factors.validate import GateResult

    mod = _load()
    record = mod._gate_record(
        GateResult(
            gate=2,
            passed=True,
            reason=None,
            detail={
                "icir": np.float64(0.123456789),
                "mean": float("nan"),
                "n_samples": np.int64(7),
                "q10_q1": np.float32("nan"),
                "other": "x",
            },
        )
    )
    assert record["detail"]["icir"] == 0.123457
    assert record["detail"]["mean"] is None
    assert record["detail"]["n_samples"] == 7.0
    assert record["detail"]["q10_q1"] is None  # np.float32 nan 不是 float 子类
    assert "other" not in record["detail"]


def test_run_evaluate_phase_writes_results(tmp_path: Path, monkeypatch) -> None:
    mod = _load()
    ctx = _synthetic_ctx()
    ctx.lib = _synthetic_library(tmp_path / "lib.db")
    monkeypatch.setattr(mod, "build_ctx", lambda: ctx)
    monkeypatch.setattr(
        mod,
        "prepare_inputs",
        lambda refresh=False: {
            "snapshot_sha256": "s",
            "library_sha256": "l",
            "as_of": "2026-12-04",
        },
    )
    out = tmp_path / "run"
    out.mkdir()
    (out / "seeds.json").write_text(
        json.dumps(
            {
                "seeds": [{"factor_id": 1, "expression": "close"}],
                "inputs": {"snapshot_sha256": "s", "library_sha256": "l"},
                "prereg_sha256": "d",
            }
        ),
        encoding="utf-8",
    )
    records = [
        {
            "key": "treatment:1:1",
            "arm": "treatment",
            "seed_id": 1,
            "round": 1,
            "index": 0,
            "expression": "sub(div(volume, ts_mean(volume, 20)), 1)",
            "identical_to_seed": False,
        },
        {
            "key": "treatment:1:1",
            "arm": "treatment",
            "seed_id": 1,
            "round": 1,
            "index": 1,
            "expression": "not_a_call(close)",
            "identical_to_seed": False,
        },
    ]
    (out / "variants.jsonl").write_text(
        "\n".join(json.dumps(record) for record in records) + "\n{broken\n", encoding="utf-8"
    )
    stats = mod.run_evaluate_phase(out, prereg_digest="d")
    rows = [
        json.loads(line)
        for line in (out / "gate_results.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    assert stats["variants"] == 2 and len(rows) == 2
    assert stats["passed"] == 0  # 合法表达式在合成噪声面板上过不了全五闸
    assert rows[0]["parse_ok"] is True and mod.GATE_ORDER[0] in rows[0]["gates"]
    assert rows[1]["parse_ok"] is False and rows[1]["first_fail"] == "parse"
    assert (rows[0]["arm"], rows[0]["seed_id"], rows[0]["index"]) == ("treatment", 1, 0)
    assert (rows[1]["arm"], rows[1]["seed_id"], rows[1]["index"]) == ("treatment", 1, 1)
    assert rows[0]["identical_to_seed"] is False
    assert rows[1]["identical_to_seed"] is False
    text = (out / "gate_results.jsonl").read_text(encoding="utf-8")
    assert "NaN" not in text and "Infinity" not in text


def test_run_evaluate_phase_rejects_changed_prereg(tmp_path: Path, monkeypatch) -> None:
    mod = _load()
    out = tmp_path / "run"
    out.mkdir()
    (out / "seeds.json").write_text(
        json.dumps(
            {
                "seeds": [],
                "inputs": {"snapshot_sha256": "s", "library_sha256": "l"},
                "prereg_sha256": "old",
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(
        mod,
        "prepare_inputs",
        lambda refresh=False: {"snapshot_sha256": "s", "library_sha256": "l"},
    )
    monkeypatch.setattr(mod, "build_ctx", lambda: pytest.fail("不应构建 ctx"))
    with pytest.raises(SystemExit, match="预登记"):
        mod.run_evaluate_phase(out, prereg_digest="new")


def test_pick_band_seeds_sorts_and_caps() -> None:
    mod = _load()
    candidates = [
        {"factor_id": 3, "train_icir": 0.24},
        {"factor_id": 1, "train_icir": 0.29},
        {"factor_id": 2, "train_icir": 0.31},
        {"factor_id": 4, "train_icir": -0.27},
        {"factor_id": 5, "train_icir": 0.10},
    ]
    picked = mod.pick_band_seeds(candidates, low=0.22, high=0.30, count=2)
    assert [row["factor_id"] for row in picked] == [1, 4]  # 0.29 > 0.27，负向按绝对值


def test_scan_seed_candidates_precheck_skips_missing_fields(tmp_path: Path) -> None:
    from finance_agent.factors.library import add_factor

    mod = _load()
    ctx = _synthetic_ctx()  # 只有 6 个价量字段，无 float_cap
    ctx.lib = _synthetic_library(tmp_path / "lib.db")
    add_factor(
        expression="div(close, float_cap)",
        hypothesis="h" * 30,
        category="价量",
        status="rejected",
        db_path=ctx.lib,
    )
    assert mod.scan_seed_candidates(ctx) == []  # 预检失败 → 跳过，不评估


def test_prepare_inputs_uses_readonly_backup(tmp_path: Path, monkeypatch) -> None:
    mod = _load()
    src = tmp_path / "src.db"
    conn = sqlite3.connect(src)
    conn.execute("CREATE TABLE t (v INTEGER)")
    conn.execute("INSERT INTO t VALUES (1)")
    conn.commit()
    conn.close()
    seen: list[str] = []
    real_connect = sqlite3.connect

    def _spy(database, *args, **kwargs):
        seen.append(str(database))
        return real_connect(database, *args, **kwargs)

    monkeypatch.setattr(mod.sqlite3, "connect", _spy)
    mod.SNAPSHOT_SRC = src  # 测试替换源
    mod.LIBRARY_SRC = src
    mod.PILOT_DIR = tmp_path / "pilot"
    meta = mod.prepare_inputs()
    assert meta["snapshot_sha256"] == meta["library_sha256"]
    copy = tmp_path / "pilot" / "market_snapshot.db"
    assert sqlite3.connect(copy).execute("SELECT v FROM t").fetchone()[0] == 1
    assert any("mode=ro" in uri for uri in seen)  # 源库必须以只读 URI 打开


def test_compute_deficits_and_weakest() -> None:
    mod = _load()
    # ic_mean 取正：计划稿的 -0.03 与断言/注释自相矛盾（-0.9 与 -0.03 同号），
    # 按 §4 语义（Spearman 须与 IC 均值同号）取 +0.03 才使四个用例成立。
    strong = mod.compute_deficits(icir=0.29, spearman=0.9, ic_mean=0.03, max_corr=0.3)
    assert strong["icir"] > 0 and strong["monotonicity"] == 0 and strong["redundancy"] == 0
    assert mod.weakest_of(strong) == "icir"

    weak_mono = mod.compute_deficits(icir=0.29, spearman=0.2, ic_mean=0.03, max_corr=0.3)
    assert mod.weakest_of(weak_mono) == "monotonicity"

    redundant = mod.compute_deficits(icir=0.28, spearman=0.9, ic_mean=0.03, max_corr=0.85)
    assert mod.weakest_of(redundant) == "redundancy"

    sign_broken = mod.compute_deficits(icir=0.28, spearman=-0.9, ic_mean=0.03, max_corr=0.3)
    assert sign_broken["monotonicity"] == 1.0  # 与 IC 反号 = 单调性作废

    neg_ok = mod.compute_deficits(icir=0.29, spearman=-0.9, ic_mean=-0.03, max_corr=0.3)
    assert neg_ok["monotonicity"] == 0.0  # 负向单调因子合法；naive spearman>0 规则会给 1.0


def test_scorecard_ignores_validation_numbers() -> None:
    mod = _load()
    clean = _synthetic_ctx()
    noisy = _synthetic_ctx(val_noise=True)  # 验证段远期收益整体改掉
    expression = "sub(div(volume, ts_mean(volume, 20)), 1)"
    assert mod.compute_scorecard(expression, ctx=clean) == mod.compute_scorecard(
        expression, ctx=noisy
    )


def test_scorecard_missing_rate_train_only() -> None:
    mod = _load()
    clean = _synthetic_ctx()
    dirty = _synthetic_ctx()
    cut = int(len(clean.panel.fields["close"].index) * 0.7)
    dirty.panel.fields["volume"].iloc[cut:] = float("nan")  # 只脏验证段
    expression = "sub(div(volume, ts_mean(volume, 20)), 1)"
    assert mod.compute_scorecard(expression, ctx=clean) == mod.compute_scorecard(
        expression, ctx=dirty
    )


def test_prompt_arms_asymmetry() -> None:
    mod = _load()
    seed = {"factor_id": 7, "expression": "div(close, ref(close, 5))"}
    scorecard = {
        "ic_mean_train": -0.035,
        "icir_train": -0.27,
        "n_train": 330,
        "monotonicity_train": -0.4,
        "missing_rate": 0.01,
        "max_pool_corr_train": 0.3,
        "nearest_pool_id": 1,
        "nearest_pool_expression": "sub(div(volume, ts_mean(volume, 20)), 1)",
        "deficits": {"icir": 0.1, "monotonicity": 0.33, "redundancy": 0.0},
        "weakest": "monotonicity",
    }
    treatment = mod.build_prompt("treatment", seed, 1, [], scorecard=scorecard)
    control = mod.build_prompt("control", seed, 1, [], scorecard=None)
    assert "体检单" in treatment
    assert "-0.270" in treatment  # 训练段 ICIR 读数只在处理组出现
    assert "单调性" in treatment  # 最弱一维标签
    assert "体检单" not in control and "-0.270" not in control
    assert seed["expression"] in treatment and seed["expression"] in control
    assert '"variants"' in treatment and '"variants"' in control


def test_scorecard_thresholds_follow_constraints(monkeypatch) -> None:
    import finance_agent.factors.constraints as constraints

    mod = _load()
    monkeypatch.setattr(constraints, "MIN_ABS_ICIR", 0.35)
    monkeypatch.setattr(constraints, "MIN_DECILE_MONOTONICITY", 0.65)
    monkeypatch.setattr(constraints, "MAX_IC_CORRELATION", 0.75)
    scorecard = {
        "ic_mean_train": 0.02,
        "icir_train": 0.25,
        "n_train": 200,
        "monotonicity_train": 0.4,
        "missing_rate": 0.0,
        "max_pool_corr_train": 0.2,
        "nearest_pool_id": 1,
        "nearest_pool_expression": "close",
        "deficits": {"icir": 0.1, "monotonicity": 0.1, "redundancy": 0.0},
        "weakest": "icir",
    }
    text = mod._format_scorecard(scorecard)
    assert "|ICIR| ≥ 0.35" in text
    assert "|ρ| ≥ 0.65" in text
    assert "线 0.75" in text


def test_prompt_round2_history_numbers() -> None:
    mod = _load()
    seed = {"factor_id": 7, "expression": "div(close, ref(close, 5))"}
    history = [
        {
            "round": 1,
            "variants": [
                {
                    "expression": "div(close, ref(close, 3))",
                    "train_scorecard": {"icir_train": -0.28},
                }
            ],
        }
    ]
    treatment = mod.build_prompt("treatment", seed, 2, history, scorecard=None)
    control = mod.build_prompt("control", seed, 2, history, scorecard=None)
    assert "-0.280" in treatment
    assert "-0.280" not in control
    assert "div(close, ref(close, 3))" in treatment and "div(close, ref(close, 3))" in control


def test_build_prompt_rejects_unknown_arm() -> None:
    mod = _load()
    seed = {"factor_id": 1, "expression": "close"}
    with pytest.raises(ValueError):
        mod.build_prompt("Control", seed, 1, [], scorecard=None)


class _StubClient:
    def __init__(self, payloads):
        self.payloads = list(payloads)
        self.prompts = []

    def complete_json(self, prompt, *, metadata):
        self.prompts.append(prompt)
        return self.payloads.pop(0), {"usage_estimated": True}


def test_validate_variants_marks_identical_and_invalid() -> None:
    mod = _load()
    payload = {
        "variants": [
            {"expression": "div(close, ref(close, 5))", "hypothesis": "x" * 30, "category": "反转"},
            {"expression": "div(close, ref(close, 3))", "hypothesis": "y" * 30, "category": "反转"},
            {"expression": "not_a_call(close)", "hypothesis": "z" * 30, "category": "价量"},
        ]
    }
    valid, errors = mod.validate_variants(payload, seed_expression="div(close, ref(close, 5))")
    assert len(valid) == 2
    assert valid[0]["identical_to_seed"] is True
    assert valid[1]["identical_to_seed"] is False
    assert len(errors) == 1


def test_call_with_repair_once() -> None:
    mod = _load()
    good = {
        "variants": [
            {"expression": "div(close, ref(close, 3))", "hypothesis": "h" * 30, "category": "价量"}
        ]
    }
    client = _StubClient([{"bad": True}, {"bad": True}])
    variants, calls, errors = mod.call_with_repair(
        client, "p", metadata={"arm": "control"}, max_repairs=1, seed_expression="close"
    )
    assert variants == [] and len(calls) == 2 and errors
    client2 = _StubClient([{"bad": True}, good])
    variants2, calls2, _ = mod.call_with_repair(
        client2, "p", metadata={"arm": "control"}, max_repairs=1, seed_expression="close"
    )
    assert len(variants2) == 1 and len(calls2) == 2


def test_completed_keys_resume(tmp_path: Path) -> None:
    mod = _load()
    out = tmp_path
    (out / "calls.jsonl").write_text(
        json.dumps({"key": "treatment:7:1", "arm": "treatment"}) + "\n", encoding="utf-8"
    )
    resume = mod.completed_keys(out / "calls.jsonl")
    assert resume == {"treatment:7:1"}


def test_json_safe_strips_non_finite() -> None:
    mod = _load()
    payload = {"a": float("nan"), "b": [float("inf"), 1.5], "c": {"d": float("-inf")}}
    safe = mod._json_safe(payload)
    assert safe == {"a": None, "b": [None, 1.5], "c": {"d": None}}
    text = json.dumps(safe, ensure_ascii=False)
    assert "NaN" not in text and "Infinity" not in text


def test_budget_used_counts_calls_and_chars(tmp_path: Path) -> None:
    mod = _load()
    path = tmp_path / "calls.jsonl"
    path.write_text(
        json.dumps({"prompt": "abc", "raw": {"x": 1}})
        + "\n"
        + '{"prompt": "de", "raw": {}}\n'
        + "{broken\n",
        encoding="utf-8",
    )
    calls, chars = mod._budget_used(path)
    assert calls == 2
    assert chars == len("abc") + len(json.dumps({"x": 1})) + len("de") + 2


def test_call_with_repair_llm_error_records_and_retries() -> None:
    mod = _load()
    from finance_agent.llm.errors import OutputTruncatedError

    class _Boom:
        def __init__(self) -> None:
            self.calls = 0

        def complete_json(self, prompt, *, metadata):
            self.calls += 1
            raise OutputTruncatedError("boom")

    client = _Boom()
    variants, calls, errors = mod.call_with_repair(
        client, "p", metadata={}, max_repairs=1, seed_expression="close"
    )
    assert variants == [] and len(calls) == 2 and errors
    assert client.calls == 2 and calls[0]["error_type"] == "OutputTruncatedError"


def test_call_with_repair_payload_error_keeps_raw_text() -> None:
    mod = _load()

    class _Garbage:
        def complete_json(self, prompt, *, metadata):
            raise mod.PayloadError("bad", raw_text="not json")

    variants, calls, errors = mod.call_with_repair(
        _Garbage(), "p", metadata={}, max_repairs=0, seed_expression="close"
    )
    assert variants == [] and len(calls) == 1 and errors
    assert calls[0]["raw_text"] == "not json"
    assert calls[0]["error_type"] == "PayloadError"


def test_load_history_skips_partial_line(tmp_path: Path) -> None:
    mod = _load()
    path = tmp_path / "variants.jsonl"
    valid = {
        "arm": "treatment",
        "seed_id": 7,
        "round": 1,
        "expression": "div(close, ref(close, 5))",
    }
    path.write_text(
        json.dumps(valid) + "\n" + '{"arm": "treatment", "seed_id": 7, "rou\n',
        encoding="utf-8",
    )
    history = mod._load_history(path, "treatment", 7, 2)
    assert history == [{"round": 1, "variants": [valid]}]


def test_run_all_clears_stale_abort(tmp_path: Path) -> None:
    mod = _load()
    out = tmp_path / "out"
    out.mkdir()
    (out / "abort.json").write_text("{}", encoding="utf-8")
    result = mod.run_all([], _synthetic_ctx(), None, out, rounds=1, variants=1)
    assert result["aborted"] is None
    assert not (out / "abort.json").exists()


def test_run_all_complete_is_clean(tmp_path: Path) -> None:
    mod = _load()
    out = tmp_path / "out"
    out.mkdir()
    calls = [
        {"key": key, "prompt": "p", "raw": {}, "parsed_ok": True}
        for key in ("treatment:1:1", "control:1:1")
    ]
    (out / "calls.jsonl").write_text(
        "\n".join(json.dumps(call) for call in calls) + "\n", encoding="utf-8"
    )
    (out / "budget_started_at").write_text("0", encoding="utf-8")  # 远古起点，已超 4h
    result = mod.run_all(
        [{"factor_id": 1, "expression": "close"}],
        _synthetic_ctx(),
        None,  # 已完成：不得触发任何客户端调用
        out,
        rounds=1,
        variants=1,
    )
    assert result["already_complete"] is True and result["aborted"] is None
    assert result["calls"] == 2
    assert not (out / "abort.json").exists()


def test_run_all_counts_prior_calls_on_resume(tmp_path: Path) -> None:
    mod = _load()
    out = tmp_path / "out"
    out.mkdir()
    prior = [
        {"key": "treatment:1:1", "prompt": "aaa", "raw": {"x": 1}},
        {"key": "treatment:1:1", "prompt": "bb", "raw": {}},
    ]
    (out / "calls.jsonl").write_text(
        "\n".join(json.dumps(call) for call in prior) + "\n", encoding="utf-8"
    )
    _, prior_chars = mod._budget_used(out / "calls.jsonl")

    class _OneVariantClient:
        def complete_json(self, prompt, *, metadata):
            payload = {
                "variants": [
                    {
                        "expression": "div(close, ref(close, 3))",
                        "hypothesis": "h" * 30,
                        "category": "价量",
                    }
                ]
            }
            return payload, {}

    result = mod.run_all(
        [{"factor_id": 1, "expression": "close"}],
        _synthetic_ctx(),
        _OneVariantClient(),
        out,
        rounds=1,
        variants=1,
    )
    calls_after, chars_after = mod._budget_used(out / "calls.jsonl")
    assert result["aborted"] is None
    assert result["calls"] == 3 == calls_after  # 2 条既往 + 1 条补跑
    assert result["chars"] == chars_after > prior_chars


def test_seeds_phase_flags_underpowered(tmp_path: Path, monkeypatch, capsys) -> None:
    mod = _load()
    ctx = _synthetic_ctx()
    monkeypatch.setattr(mod, "check_preregister", lambda path: ({}, "0" * 64))
    monkeypatch.setattr(mod, "prepare_inputs", lambda refresh=False: {})
    monkeypatch.setattr(mod, "build_ctx", lambda: ctx)
    monkeypatch.setattr(
        mod,
        "scan_seed_candidates",
        lambda ctx: [{"factor_id": 1, "expression": "close", "train_icir": 0.25}],
    )

    def _fake_freeze(ctx, candidates, *, count):
        return [
            {
                **candidates[0],
                "baseline_first_fail": "g2_icir",
                "baseline_gates": {},
                "full_ic_mean": 0.0,
                "full_icir": 0.0,
                "full_n": 1,
            }
        ]

    monkeypatch.setattr(mod, "freeze_seeds", _fake_freeze)
    short = tmp_path / "short"
    mod.run_seeds_phase(short, tmp_path / "prereg.md")
    assert json.loads((short / "run_meta.json").read_text(encoding="utf-8"))["underpowered"] is True
    assert json.loads((short / "seeds.json").read_text(encoding="utf-8"))["underpowered"] is True
    assert "underpowered" in capsys.readouterr().out

    monkeypatch.setattr(
        mod,
        "freeze_seeds",
        lambda ctx, candidates, *, count: [_fake_freeze(ctx, candidates, count=count)[0]] * count,
    )
    full = tmp_path / "full"
    mod.run_seeds_phase(full, tmp_path / "prereg.md")
    assert json.loads((full / "run_meta.json").read_text(encoding="utf-8"))["underpowered"] is False
    assert json.loads((full / "seeds.json").read_text(encoding="utf-8"))["underpowered"] is False
    assert "underpowered" not in capsys.readouterr().out


def test_run_seeds_phase_refuses_existing_run(tmp_path: Path) -> None:
    mod = _load()
    out = tmp_path / "run"
    out.mkdir()
    (out / "calls.jsonl").write_text("", encoding="utf-8")
    with pytest.raises(SystemExit, match="seeds 阶段不得写入已有运行产物的目录"):
        mod.run_seeds_phase(out, tmp_path / "prereg.md")
    (out / "calls.jsonl").unlink()
    (out / "run_meta.json").write_text(json.dumps({"phase": "full"}), encoding="utf-8")
    with pytest.raises(SystemExit, match="seeds 阶段不得写入已有运行产物的目录"):
        mod.run_seeds_phase(out, tmp_path / "prereg.md")


def test_fisher_and_criterion() -> None:
    mod = _load()
    assert mod.fisher_one_sided(5, 0, 30) == pytest.approx(0.0261, abs=5e-3)
    assert mod.criterion(5, 0) == "值得产品化"
    assert mod.criterion(4, 0) == "扩样再判"
    assert mod.criterion(6, 3) == "扩样再判"  # 差 3：不够 4，也不是 ≤2
    assert mod.criterion(3, 1) == "不做"
    assert mod.criterion(6, 5) == "不做"


def _write_summary_run(out: Path, *, with_underpowered: bool = True) -> None:
    """3 种子 × 2 臂 × 1 轮的完整正式跑目录（6 个 key；control:2:1 最终失败）。"""
    out.mkdir(parents=True, exist_ok=True)
    seeds_meta: dict = {"seeds": [{"factor_id": 1}, {"factor_id": 2}, {"factor_id": 3}]}
    if with_underpowered:
        seeds_meta["underpowered"] = False
    (out / "seeds.json").write_text(json.dumps(seeds_meta), encoding="utf-8")
    (out / "run_meta.json").write_text(
        json.dumps({"phase": "full", "run": {"aborted": None}, "rounds": 1}),
        encoding="utf-8",
    )
    call_keys = [
        ("treatment:1:1", True),
        ("control:1:1", True),
        ("treatment:2:1", True),
        ("control:2:1", False),
        ("treatment:3:1", True),
        ("control:3:1", True),
    ]
    calls = [
        {"key": key, "prompt": "p" * 10, "raw": {}, "parsed_ok": parsed}
        for key, parsed in call_keys
    ]
    (out / "calls.jsonl").write_text(
        "\n".join(json.dumps(call) for call in calls) + "\n", encoding="utf-8"
    )
    rows = [
        # 处理组种子 1：过闸（计分）
        {
            "arm": "treatment",
            "seed_id": 1,
            "parse_ok": True,
            "identical_to_seed": False,
            "all_passed": True,
            "first_fail": None,
        },
        # 处理组种子 1：与种子同构（过闸也不计分）
        {
            "arm": "treatment",
            "seed_id": 1,
            "parse_ok": True,
            "identical_to_seed": True,
            "all_passed": True,
            "first_fail": None,
        },
        # 对照组种子 2：首拒 g2_icir
        {
            "arm": "control",
            "seed_id": 2,
            "parse_ok": True,
            "identical_to_seed": False,
            "all_passed": False,
            "first_fail": "g2_icir",
        },
        # 处理组种子 3：首拒 g4_pool
        {
            "arm": "treatment",
            "seed_id": 3,
            "parse_ok": True,
            "identical_to_seed": False,
            "all_passed": False,
            "first_fail": "g4_pool",
        },
        # 对照组种子 3：解析失败（不计分）
        {
            "arm": "control",
            "seed_id": 3,
            "parse_ok": False,
            "identical_to_seed": False,
            "all_passed": False,
            "first_fail": "parse",
        },
    ]
    (out / "gate_results.jsonl").write_text(
        "\n".join(json.dumps(row) for row in rows) + "\n", encoding="utf-8"
    )


def test_summarize_metrics_and_criterion(tmp_path: Path) -> None:
    mod = _load()
    out = tmp_path / "run"
    _write_summary_run(out)
    summary = mod.summarize(out)
    treat = summary["per_arm"]["treatment"]
    control = summary["per_arm"]["control"]
    assert summary["seeds"] == 3 and summary["underpowered"] is False
    assert treat["variants"] == 2 and treat["passed_variants"] == 1
    assert treat["passed_seeds"] == [1] and treat["passed_seed_count"] == 1
    assert treat["first_fail"] == {"None": 1, "g4_pool": 1}
    assert control["variants"] == 1 and control["passed_variants"] == 0
    assert control["passed_seeds"] == [] and control["passed_seed_count"] == 0
    assert control["first_fail"] == {"g2_icir": 1}
    assert summary["calls"] == 6
    assert summary["failed_calls"] == 1 and summary["failed_attempts"] == 1
    # 6 个 key 中 1 个最终失败 → 1/6 ≈ 16.7% ≤ 20%。
    assert summary["stop_rule_2"] is False
    assert summary["chars"] == 6 * (len("p" * 10) + len(json.dumps({})))
    assert summary["estimated_tokens"] == round(summary["chars"] / 1.6)
    assert summary["incomplete"] is False and summary["missing_key_count"] == 0
    assert summary["criterion"] == "不做"
    assert 0 < summary["fisher_p"] <= 1
    assert summary["abort"] == {
        "aborted": False,
        "abort_reason": None,
        "calls_exceeded": False,
        "chars_exceeded": False,
    }

    mod.write_summary(out, summary)
    assert json.loads((out / "summary.json").read_text(encoding="utf-8")) == summary
    lines = (out / "summary.md").read_text(encoding="utf-8").splitlines()
    assert "处理组 1/3" in lines[0] and "对照组 0/3" in lines[0]
    assert "不做" in lines[0] and f"p={summary['fisher_p']}" in lines[0]
    assert any(
        "估算 tokens" in line and "失败 key 1 个" in line and "失败尝试 1 次" in line
        for line in lines
    )
    assert any("stop_rule_2=False" in line and "underpowered=False" in line for line in lines)

    (out / "seeds.json").write_text(
        json.dumps({"seeds": [{"factor_id": 1}, {"factor_id": 2}, {"factor_id": 3}]}),
        encoding="utf-8",
    )
    assert mod.summarize(out)["underpowered"] is None  # 冻结的 30 种子产物早于该键


def test_summarize_stop_rule_below_threshold(tmp_path: Path) -> None:
    mod = _load()
    out = tmp_path / "run"
    _write_summary_run(out)
    calls = [
        {"key": f"seed:{index}:1", "prompt": "x", "raw": {}, "parsed_ok": index != 0}
        for index in range(10)
    ]  # 10 个 key，1 个最终失败 = 10% ≤ 20%
    (out / "calls.jsonl").write_text(
        "\n".join(json.dumps(call) for call in calls) + "\n", encoding="utf-8"
    )
    summary = mod.summarize(out, allow_partial=True)  # 10 个 key 不覆盖预期 6 个 key
    assert summary["calls"] == 10 and summary["failed_calls"] == 1
    assert summary["stop_rule_2"] is False


def test_summarize_failed_keys_not_attempts(tmp_path: Path) -> None:
    mod = _load()
    out = tmp_path / "run"
    _write_summary_run(out)
    calls = [
        # key A：第一次失败、修复后成功 → 最终成功
        {"key": "treatment:1:1", "prompt": "p", "raw": {}, "parsed_ok": False},
        {"key": "treatment:1:1", "prompt": "p", "raw": {"variants": []}, "parsed_ok": True},
        {"key": "control:2:1", "prompt": "p", "raw": {}, "parsed_ok": True},
        {"key": "treatment:3:1", "prompt": "p", "raw": {}, "parsed_ok": True},
    ]
    (out / "calls.jsonl").write_text(
        "\n".join(json.dumps(call) for call in calls) + "\n", encoding="utf-8"
    )
    summary = mod.summarize(out, allow_partial=True)  # 3 个 key 不覆盖预期 6 个 key
    assert summary["calls"] == 4  # 尝试次数（预算口径）
    assert summary["failed_calls"] == 0  # 最终失败的 key 数
    assert summary["failed_attempts"] == 1  # 失败尝试数（诊断）
    # 旧口径 1/4 次尝试 = 25% 会误触发停跑；按最终 key 口径 0/3 = 0%
    assert summary["stop_rule_2"] is False


def test_summarize_missing_parsed_ok_counts_failed(tmp_path: Path) -> None:
    mod = _load()
    out = tmp_path / "run"
    _write_summary_run(out)
    calls = [
        {"key": "treatment:1:1", "prompt": "p", "raw": {}},  # parsed_ok 缺省 = 失败
        {"key": "control:2:1", "prompt": "p", "raw": {}, "parsed_ok": True},
    ]
    (out / "calls.jsonl").write_text(
        "\n".join(json.dumps(call) for call in calls) + "\n", encoding="utf-8"
    )
    summary = mod.summarize(out, allow_partial=True)
    assert summary["failed_calls"] == 1 and summary["failed_attempts"] == 1


def test_summarize_refuses_incomplete(tmp_path: Path) -> None:
    mod = _load()
    out = tmp_path / "run"
    _write_summary_run(out)
    (out / "calls.jsonl").write_text(
        json.dumps({"key": "treatment:1:1", "prompt": "p", "raw": {}, "parsed_ok": True})
        + "\n"
        + json.dumps({"key": "control:1:1", "prompt": "p", "raw": {}, "parsed_ok": True})
        + "\n",
        encoding="utf-8",
    )
    with pytest.raises(SystemExit, match="运行不完整：缺 4 个 key"):
        mod.summarize(out)


def test_summarize_allow_partial_marks_incomplete(tmp_path: Path) -> None:
    mod = _load()
    out = tmp_path / "run"
    _write_summary_run(out)
    (out / "calls.jsonl").write_text(
        json.dumps({"key": "treatment:1:1", "prompt": "p", "raw": {}, "parsed_ok": True})
        + "\n"
        + json.dumps({"key": "control:1:1", "prompt": "p", "raw": {}, "parsed_ok": True})
        + "\n",
        encoding="utf-8",
    )
    summary = mod.summarize(out, allow_partial=True)
    assert summary["incomplete"] is True and summary["missing_key_count"] == 4
    assert summary["criterion"] == "不判定（运行不完整）"
    mod.write_summary(out, summary)
    first = (out / "summary.md").read_text(encoding="utf-8").splitlines()[0]
    assert "运行未完成" in first and "不判定" in first
    assert "失败 key" in first and "失败尝试" in first


def test_summarize_refuses_wrong_lifecycle(tmp_path: Path) -> None:
    mod = _load()
    out = tmp_path / "run"
    _write_summary_run(out)
    meta_path = out / "run_meta.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    meta["phase"] = "seeds"
    meta_path.write_text(json.dumps(meta), encoding="utf-8")
    with pytest.raises(SystemExit, match="尚未正式跑"):
        mod.summarize(out)
    meta["phase"] = "full"
    meta["run"] = {"aborted": "calls"}
    meta_path.write_text(json.dumps(meta), encoding="utf-8")
    with pytest.raises(SystemExit, match="已中止"):
        mod.summarize(out)


def test_summarize_reports_abort_payload(tmp_path: Path) -> None:
    mod = _load()
    out = tmp_path / "run"
    _write_summary_run(out)
    (out / "abort.json").write_text(json.dumps({"reason": "calls"}), encoding="utf-8")
    abort = mod.summarize(out)["abort"]
    assert abort["aborted"] is True and abort["abort_reason"] == "calls"
    mod.write_summary(out, mod.summarize(out))
    first = (out / "summary.md").read_text(encoding="utf-8").splitlines()[0]
    assert "已中止" in first and "不判定" in first
    assert "失败 key" in first and "失败尝试" in first


def test_main_dispatch_summary_prints_json(tmp_path: Path, capsys) -> None:
    mod = _load()
    out = tmp_path / "run"
    _write_summary_run(out)
    args = argparse.Namespace(phase="summary", out=str(out), seeds="", allow_partial=False)
    assert mod.main_dispatch(args, {}, "0" * 64) == 0
    printed = json.loads(capsys.readouterr().out.strip())
    assert printed["criterion"] == "不做"
    assert (out / "summary.json").is_file() and (out / "summary.md").is_file()


def test_main_dispatch_refuses_finished_full(tmp_path: Path) -> None:
    mod = _load()
    out = tmp_path / "run"
    out.mkdir()
    (out / "run_meta.json").write_text(
        json.dumps({"phase": "full", "run": {"calls": 12, "aborted": None}}), encoding="utf-8"
    )
    args = argparse.Namespace(
        phase="full",
        out=str(out),
        seeds="",
        rounds=1,
        variants=1,
        seeds_limit=0,
        refresh_inputs=False,
    )
    with pytest.raises(SystemExit, match="本轮已结束"):
        mod.main_dispatch(args, {}, "0" * 64)


def test_main_dispatch_refuses_aborted_full(tmp_path: Path) -> None:
    mod = _load()
    out = tmp_path / "run"
    out.mkdir()
    (out / "run_meta.json").write_text(
        json.dumps({"phase": "full", "run": {"aborted": "calls"}}), encoding="utf-8"
    )
    (out / "abort.json").write_text(json.dumps({"reason": "calls"}), encoding="utf-8")
    args = argparse.Namespace(
        phase="full",
        out=str(out),
        seeds="",
        rounds=1,
        variants=1,
        seeds_limit=0,
        refresh_inputs=False,
    )
    with pytest.raises(SystemExit, match="中止 calls"):
        mod.main_dispatch(args, {}, "0" * 64)


def test_assert_frozen_rejects_changed_prereg() -> None:
    mod = _load()
    mod._assert_frozen({"prereg_sha256": "old", "inputs": {}}, {}, "old")  # 一致放行
    with pytest.raises(SystemExit, match="预登记"):
        mod._assert_frozen({"prereg_sha256": "old", "inputs": {}}, {}, "new")
    with pytest.raises(SystemExit, match="snapshot_sha256"):
        mod._assert_frozen(
            {"inputs": {"snapshot_sha256": "a", "library_sha256": "b"}},
            {"snapshot_sha256": "x", "library_sha256": "b"},
            "digest",
        )


def test_read_jsonl_skips_bad_lines(tmp_path: Path) -> None:
    mod = _load()
    path = tmp_path / "rows.jsonl"
    path.write_text(json.dumps({"a": 1}) + "\n\n{broken\n", encoding="utf-8")
    assert mod._read_jsonl(path) == [{"a": 1}]


def _patch_run_pipeline(monkeypatch, mod, *, inputs: dict) -> None:
    monkeypatch.setattr(mod, "prepare_inputs", lambda refresh=False: dict(inputs))
    monkeypatch.setattr(mod, "build_ctx", lambda: _synthetic_ctx())

    class _Client:
        profile = {"name": "test", "model": "test-model", "base_url": "http://test"}

    monkeypatch.setattr(mod, "GatewayRefinementClient", _Client)
    monkeypatch.setattr(
        mod, "run_all", lambda *args, **kwargs: {"calls": 0, "chars": 0, "aborted": None}
    )


def test_run_dry_or_full_merges_seeds_phase_meta(tmp_path: Path, monkeypatch) -> None:
    mod = _load()
    out = tmp_path / "run"
    out.mkdir()
    seeds_meta = {
        "seeds": [{"factor_id": 1, "expression": "close"}],
        "inputs": {"snapshot_sha256": "s", "library_sha256": "l"},
    }
    (out / "seeds.json").write_text(json.dumps(seeds_meta), encoding="utf-8")
    (out / "run_meta.json").write_text(
        json.dumps(
            {
                "pilot": "targeted-refinement/v1",
                "phase": "seeds",
                "prereg_sha256": "old",
                "prereg_fields": {"主指标": "旧"},
                "inputs": {"snapshot_sha256": "s", "library_sha256": "l"},
                "band": {"low": 0.22, "high": 0.3, "count": 30},
            }
        ),
        encoding="utf-8",
    )
    _patch_run_pipeline(
        monkeypatch,
        mod,
        inputs={"snapshot_sha256": "s", "library_sha256": "l", "as_of": "2026-12-04"},
    )
    mod.run_dry_or_full(
        out,
        seeds_path=out / "seeds.json",
        rounds=2,
        variants=3,
        seeds_limit=0,
        phase="full",
        prereg_digest="new",
        prereg_fields={"主指标": "新"},
    )
    meta = json.loads((out / "run_meta.json").read_text(encoding="utf-8"))
    assert meta["phase"] == "full" and meta["run"]["aborted"] is None
    assert meta["prereg_sha256"] == "new" and meta["prereg_fields"] == {"主指标": "新"}
    assert meta["band"] == {"low": 0.22, "high": 0.3, "count": 30}  # seeds 阶段键存活
    assert meta["inputs"]["as_of"] == "2026-12-04"
    assert meta["seeds"] == 1 and meta["rounds"] == 2 and meta["variants_per_call"] == 3


def test_run_dry_or_full_dry_uses_subdir(tmp_path: Path, monkeypatch) -> None:
    mod = _load()
    seeds_path = tmp_path / "seeds.json"
    seeds_path.write_text(
        json.dumps({"seeds": [{"factor_id": 1, "expression": "close"}]}), encoding="utf-8"
    )
    out = tmp_path / "run"
    _patch_run_pipeline(monkeypatch, mod, inputs={})
    mod.run_dry_or_full(
        out,
        seeds_path=seeds_path,
        rounds=1,
        variants=1,
        seeds_limit=0,
        phase="dry",
        prereg_digest="d",
        prereg_fields={},
    )
    assert (out / "dry" / "run_meta.json").is_file()
    assert not (out / "run_meta.json").exists()  # 干跑不污染正式跑目录
    meta = json.loads((out / "dry" / "run_meta.json").read_text(encoding="utf-8"))
    assert meta["phase"] == "dry"
    assert "band" not in meta  # 干跑不与 seeds 阶段元数据合并
