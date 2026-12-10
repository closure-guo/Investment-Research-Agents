"""定向改进双臂试点（沙箱实验；backend 容器内运行，cwd=/app）。

用法：
  python scripts/factor_refinement_pilot.py seeds    --out /app/reports/evals/2026-12-07-targeted-refinement
  python scripts/factor_refinement_pilot.py dry      --out ... --seeds-limit 2 --rounds 1 --variants 1
  python scripts/factor_refinement_pilot.py full     --out ...
  python scripts/factor_refinement_pilot.py evaluate --out ...
  python scripts/factor_refinement_pilot.py summary  --out ...

安全边界：快照库/因子库先 backup 到 /tmp/factor_refinement_pilot 副本，全部读写落在副本；
不写生产库；不调用 admit_candidates / _persist_rejection / record_rejected_factor。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import numbers
import re
import sqlite3
import sys
import time
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

PREREG_REQUIRED: tuple[str, ...] = (
    "主指标",
    "MDE",
    "决策阈值",
    "样本量依据",
    "停止规则",
    "成本分型",
    "泄漏控制",
)
_FIELD_RE = re.compile(r"^-\s*(?P<key>[^:：]+)[:：]\s*(?P<value>.+)$")
_RATIONALE_MARKERS = ("依据", "换算")

PILOT_DIR = Path("/tmp/factor_refinement_pilot")  # noqa: S108 — 容器内固定工作副本目录
SNAPSHOT_SRC = Path("data/market_snapshot.db")
LIBRARY_SRC = Path("data/factor_library.db")

SEED_BAND_LOW = 0.22
SEED_BAND_HIGH = 0.30
SEED_BAND_FALLBACK_LOW = 0.18
SEED_COUNT = 30
ROUNDS = 2
VARIANTS_PER_CALL = 3
MAX_REPAIR_ATTEMPTS = 1
GATE3_SEED = 20261207
BUDGET_CALLS = 200
BUDGET_CHARS = 3_200_000
WALL_CLOCK_SECONDS = 4 * 3600
MODEL_MODE = "deep"


def parse_preregister(text: str) -> dict[str, str]:
    fields: dict[str, str] = {}
    for line in (text or "").splitlines():
        match = _FIELD_RE.match(line.strip())
        if match:
            fields[match.group("key").strip()] = match.group("value").strip()
    return fields


def check_preregister(path: Path) -> tuple[dict[str, str], str]:
    if not path.is_file():
        raise SystemExit(f"预登记缺失：{path}（无预登记不得跑批）")
    raw = path.read_bytes()
    fields = parse_preregister(raw.decode("utf-8"))
    missing = [key for key in PREREG_REQUIRED if not fields.get(key, "").strip()]
    if missing:
        raise SystemExit(f"预登记无效：缺字段 {missing}")
    threshold = fields["决策阈值"]
    if not any(marker in threshold for marker in _RATIONALE_MARKERS):
        raise SystemExit("预登记无效：决策阈值缺「依据/换算」说明")
    return fields, hashlib.sha256(raw).hexdigest()


# ── §1 输入副本（只读源 + backup）─────────────────────────────────────────
def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _backup(src: Path, dst: Path) -> None:
    if not src.is_file():
        raise SystemExit(f"源库不存在：{src}")
    dst.parent.mkdir(parents=True, exist_ok=True)
    for suffix in ("", "-wal", "-shm"):
        Path(str(dst) + suffix).unlink(missing_ok=True)
    source = sqlite3.connect(f"file:{src.as_posix()}?mode=ro", uri=True, timeout=15.0)
    target = sqlite3.connect(dst)
    try:
        source.backup(target)
    finally:
        target.close()
        source.close()


def prepare_inputs(*, refresh: bool = False) -> dict[str, Any]:
    """输入冻结：副本已存在则复用（跨阶段同一份数据）；refresh=True 才重拷。"""
    PILOT_DIR.mkdir(parents=True, exist_ok=True)
    snapshot_copy = PILOT_DIR / "market_snapshot.db"
    library_copy = PILOT_DIR / "factor_library.db"
    if refresh or not snapshot_copy.is_file():
        _backup(SNAPSHOT_SRC, snapshot_copy)
    if refresh or not library_copy.is_file():
        _backup(LIBRARY_SRC, library_copy)
    from finance_agent.data.snapshot import latest_snapshot_date

    return {
        "snapshot_sha256": _sha256(snapshot_copy),
        "library_sha256": _sha256(library_copy),
        "as_of": latest_snapshot_date(snapshot_copy),
    }


# ── §2 面板 / 远期收益 / 池快照 ──────────────────────────────────────────
@dataclass
class Ctx:
    panel: Any
    fwd: Any
    pool: list[dict[str, Any]]
    pool_train_ic: dict[int, Any]
    train_dates: list[str]
    val_dates: list[str]
    lib: Path = field(default_factory=lambda: PILOT_DIR / "factor_library.db")


def build_ctx() -> Ctx:
    from finance_agent.factors.dsl import parse
    from finance_agent.factors.eval_engine import evaluate, forward_returns, rank_ic_series
    from finance_agent.factors.library import list_active_factors
    from finance_agent.factors.monthly import _panel_from_snapshot
    from finance_agent.factors.validate import _purge_boundary_dates, train_validation_split

    snapshot_copy = PILOT_DIR / "market_snapshot.db"
    library_copy = PILOT_DIR / "factor_library.db"
    panel = _panel_from_snapshot(snapshot_copy)
    fwd = forward_returns(panel.fields["close"])
    dates = list(panel.fields["close"].index)
    train, val = train_validation_split(dates)
    train = _purge_boundary_dates(train)
    pool = [
        {"id": int(row["id"]), "expression": str(row["expression"])}
        for row in list_active_factors(db_path=library_copy)
    ]
    pool_train_ic: dict[int, Any] = {}
    for row in pool:
        frame = evaluate(parse(row["expression"]), panel)
        pool_train_ic[int(row["id"])] = rank_ic_series(frame.loc[train], fwd.loc[train])
    return Ctx(
        panel=panel,
        fwd=fwd,
        pool=pool,
        pool_train_ic=pool_train_ic,
        train_dates=train,
        val_dates=val,
        lib=library_copy,
    )


# ── §3 种子扫描与冻结 ────────────────────────────────────────────────────
def pick_band_seeds(
    candidates: list[dict[str, Any]], *, low: float, high: float, count: int
) -> list[dict[str, Any]]:
    picked = [row for row in candidates if low <= abs(float(row["train_icir"])) < high]
    picked.sort(key=lambda row: (-abs(float(row["train_icir"])), int(row["factor_id"])))
    return picked[:count]


def scan_seed_candidates(ctx: Ctx) -> list[dict[str, Any]]:
    """拒绝池全量读数（覆盖率 + 训练段 ICIR）；band 过滤由 pick_band_seeds 负责。"""
    from finance_agent.factors.constraints import MIN_IC_SAMPLES
    from finance_agent.factors.dsl import (
        DSLParseError,
        FactorComplexityError,
        parse,
        serialize,
    )
    from finance_agent.factors.eval_engine import evaluate, rank_ic_series
    from finance_agent.factors.library import find_structural_duplicate, list_factors
    from finance_agent.factors.validate import _ic_stats, _panel_precheck, check_computability

    active_ids = {int(row["id"]) for row in ctx.pool}
    out: list[dict[str, Any]] = []
    for row in list_factors(status="rejected", db_path=ctx.lib):
        expression = str(row.get("expression") or "").strip()
        if not expression:
            continue
        try:
            node = parse(expression)
        except (DSLParseError, FactorComplexityError):
            continue
        duplicate = find_structural_duplicate(serialize(node), db_path=ctx.lib)
        if duplicate is not None and duplicate in active_ids:
            continue
        # 与变体评测同口径：可选字段/分组缺失不得抛裸异常中断整批扫描。
        if _panel_precheck(node, ctx.panel) is not None:
            continue
        values = evaluate(node, ctx.panel)
        if not check_computability(values, data_mask=ctx.panel.rows_present).passed:
            continue
        ic = rank_ic_series(values.loc[ctx.train_dates], ctx.fwd.loc[ctx.train_dates])
        mean, _, icir, n = _ic_stats(ic)
        if not math.isfinite(icir) or n < MIN_IC_SAMPLES:
            continue
        out.append(
            {
                "factor_id": int(row["id"]),
                "expression": expression,
                "category": str(row.get("category") or ""),
                "train_ic_mean": round(float(mean), 6),
                "train_icir": round(float(icir), 6),
                "train_n": int(n),
            }
        )
    return out


def freeze_seeds(ctx: Ctx, candidates: list[dict[str, Any]], *, count: int) -> list[dict[str, Any]]:
    """全链基线：今日仍失败者才作种子（今日已全过 = 复苏，剔除）。"""
    from finance_agent.factors.dsl import parse
    from finance_agent.factors.eval_engine import evaluate, rank_ic_series
    from finance_agent.factors.validate import _ic_stats, _PoolEvalCache

    cache = _PoolEvalCache()
    seeds: list[dict[str, Any]] = []
    for candidate in candidates:
        outcome = evaluate_expression(candidate["expression"], ctx=ctx, pool_cache=cache)
        if not outcome["parse_ok"] or outcome["all_passed"]:
            continue
        values = evaluate(parse(candidate["expression"]), ctx.panel)
        mean, _, icir, n = _ic_stats(rank_ic_series(values, ctx.fwd))
        seeds.append(
            {
                **candidate,
                "baseline_first_fail": outcome["first_fail"],
                "baseline_gates": outcome["gates"],
                "full_ic_mean": round(float(mean), 6),
                "full_icir": round(float(icir), 6),
                "full_n": int(n),
            }
        )
        if len(seeds) >= count:
            break
    return seeds


# ── §4 训练段体检单 ──────────────────────────────────────────────────────
def compute_deficits(
    *, icir: float, spearman: float, ic_mean: float, max_corr: float | None
) -> dict[str, float]:
    """三维归一化缺口（越大越弱）；阈值只引用 ``constraints`` 常量。"""
    from finance_agent.factors.constraints import (
        MAX_IC_CORRELATION,
        MIN_ABS_ICIR,
        MIN_DECILE_MONOTONICITY,
    )

    icir_deficit = max(0.0, MIN_ABS_ICIR - abs(icir)) / MIN_ABS_ICIR
    sign_ok = (
        math.isfinite(spearman)
        and math.isfinite(ic_mean)
        and ic_mean != 0
        and (spearman > 0) == (ic_mean > 0)
    )
    if not sign_ok:
        mono_deficit = 1.0
    else:
        mono_deficit = max(0.0, MIN_DECILE_MONOTONICITY - abs(spearman)) / MIN_DECILE_MONOTONICITY
    red_deficit = (
        0.0
        if max_corr is None
        else max(0.0, (abs(max_corr) - MAX_IC_CORRELATION) / MAX_IC_CORRELATION)
    )
    return {"icir": icir_deficit, "monotonicity": mono_deficit, "redundancy": red_deficit}


def weakest_of(deficits: dict[str, float]) -> str:
    return max(deficits, key=lambda key: deficits[key])


def _train_missing_rate(values: Any, panel: Any, train_dates: list[str]) -> float:
    """训练段缺失率（只数训练日）。

    分母口径复用生产闸① ``check_computability``（``rows_present`` 给定时以
    「当日有行」cell 计，缺数空洞不进分母）；空面板 fail-closed 记 1.0，不出现
    0/0。该读数只作诊断——闸①本身的判定仍走全样本口径，见 ``evaluate_expression``。
    """
    from finance_agent.factors.validate import check_computability

    train_values = values.loc[train_dates]
    data_mask = panel.rows_present.loc[train_dates] if panel.rows_present is not None else None
    return float(check_computability(train_values, data_mask=data_mask).detail["missing_rate"])


def compute_scorecard(expression: str, *, ctx: Ctx) -> dict[str, Any]:
    """训练段体检单——所有统计量（含 ``missing_rate``）只取 ``ctx.train_dates`` 与
    ``ctx.pool_train_ic``；验证段任何数字都不进入返回值（预登记泄漏纪律：体检单
    只含训练段读数）。闸①的全样本 0.20 口径仍由 ``evaluate_expression`` 判定。

    验证段仅存在于 ``ctx.fwd`` 的后续行，本函数从不切到验证日期，故验证段数值
    不影响任何返回值。
    """
    from finance_agent.factors.dsl import parse
    from finance_agent.factors.eval_engine import evaluate, rank_ic_series
    from finance_agent.factors.validate import (
        _aligned_pearson,
        _ic_stats,
        check_monotonicity,
    )

    node = parse(expression)
    values = evaluate(node, ctx.panel)
    missing_rate = _train_missing_rate(values, ctx.panel, ctx.train_dates)
    ic = rank_ic_series(values.loc[ctx.train_dates], ctx.fwd.loc[ctx.train_dates])
    mean, _, icir, n = _ic_stats(ic)
    mono = check_monotonicity(values.loc[ctx.train_dates], ctx.fwd.loc[ctx.train_dates], ic)
    spearman = float(mono.detail.get("spearman", math.nan))
    best_corr: float | None = None
    best_id: int | None = None
    for pool_id, pool_ic in ctx.pool_train_ic.items():
        corr = _aligned_pearson(ic, pool_ic)
        if corr is not None and (best_corr is None or abs(corr) > abs(best_corr)):
            best_corr, best_id = float(corr), int(pool_id)
    deficits = compute_deficits(icir=icir, spearman=spearman, ic_mean=mean, max_corr=best_corr)
    pool_expr = next((row["expression"] for row in ctx.pool if int(row["id"]) == best_id), None)
    return {
        "ic_mean_train": round(float(mean), 6),
        "icir_train": round(float(icir), 6),
        "n_train": int(n),
        "monotonicity_train": None if math.isnan(spearman) else round(spearman, 6),
        "missing_rate": round(float(missing_rate), 6),
        "max_pool_corr_train": None if best_corr is None else round(best_corr, 6),
        "nearest_pool_id": best_id,
        "nearest_pool_expression": pool_expr,
        "deficits": {key: round(value, 6) for key, value in deficits.items()},
        "weakest": weakest_of(deficits),
    }


# ── §5 提示词（两臂唯一差异 = 体检单 / 轮间读数）──────────────────────────
_DSL_OPS = (
    "ts_mean / ts_std / ts_corr / ts_rank / delta / rank / zscore / add / sub / mul / div / "
    "max / min / abs / log / ref / ts_sum / sqrt / sign / ts_max / ts_min / gt / lt / ge / "
    "le / eq / ne / if_else / ts_median / ts_skew / ts_kurt / ts_quantile / ts_count / "
    "ts_decay_linear / ts_arg_max / ts_arg_min / ts_resid / cs_mean / ind_neutralize / exp"
)
_FIELDS = (
    "open / high / low / close / volume / amount（前复权价量）/ float_cap / turnover / listed_days"
)
_PROMPT_HEADER = (
    "你是 A 股量化因子改进器。给定一个在准入评估中被拒的因子表达式，产出改进版本。"
    "你的产出是可由回测引擎执行的表达式，不是投资建议。"
)
_PROMPT_CONTRACT = f"""# 输出合同
只输出一个 JSON 对象：{{"variants": [{{"expression": "...", "hypothesis": "不少于30字的经济学假设", "category": "九选一", "change_note": "一句话：改了什么、为什么"}}]}}
- expression 只用这些算子：{_DSL_OPS}
- 只用这些字段：{_FIELDS}
- 窗口参数必须是正整数数字字面量；复杂度上限：AST 深度 ≤8、自由参数 ≤3（去重后的数字字面量个数）、字段种类 ≤3
- category 九选一：价量 / 反转 / 动量 / 流动性 / 波动率 / 事件状态 / 规模 / 残差 / 行业相对
- 只输出 JSON，不要额外解释文本"""
_PROMPT_INSTRUCTION = (
    "请输出 {variants} 个改进版本。要求：与其它在册因子保持差异；不要只改窗口数字而不改结构；"
    "每个版本给出 change_note。"
)
_WEAKEST_LABEL = {
    "icir": "预测力（训练段 |ICIR|）",
    "monotonicity": "分层单调性（训练段）",
    "redundancy": "与在册因子的相关（训练段）",
}


def _format_scorecard(scorecard: dict[str, Any]) -> str:
    """体检单（仅处理组）：全部读数来自训练段；验证段数字不出现。

    「线」值一律取自 ``constraints``（与生产闸口同源），不在此硬编码。
    """
    from finance_agent.factors.constraints import (
        MAX_IC_CORRELATION,
        MIN_ABS_ICIR,
        MIN_DECILE_MONOTONICITY,
    )

    mono = scorecard["monotonicity_train"]
    corr = scorecard["max_pool_corr_train"]
    mono_text = "N/A" if mono is None else f"{mono:+.3f}"
    if corr is None:
        corr_line = (
            f"- 与在册因子最大相关：N/A（在册池无可比 IC 序列；线 {MAX_IC_CORRELATION:.2f}）"
        )
    else:
        corr_line = (
            f"- 与在册因子最大相关：{corr:+.3f}（对象 #{scorecard['nearest_pool_id']} "
            f"{scorecard['nearest_pool_expression']}；线 {MAX_IC_CORRELATION:.2f}）"
        )
    weakest = scorecard["weakest"]
    return f"""# 体检单（只用训练段最近 {scorecard["n_train"]} 个交易日；验证段数字不提供）
- 预测力：IC 均值 {scorecard["ic_mean_train"]:+.4f}，ICIR {scorecard["icir_train"]:+.3f}（准入线 |ICIR| ≥ {MIN_ABS_ICIR:.2f}）
- 分层单调性：Spearman {mono_text}（线 |ρ| ≥ {MIN_DECILE_MONOTONICITY:.2f} 且与 IC 同号）
{corr_line}
- 训练段缺失率：{scorecard["missing_rate"]:.4f}（仅诊断；闸①按全样本口径，本行不是闸①读数）
- 最弱一维：{_WEAKEST_LABEL[weakest]}（缺口 {scorecard["deficits"][weakest]:.3f}）"""


def _format_history(history: list[dict[str, Any]], *, with_numbers: bool) -> str:
    """轮间历史：表达式两臂都出现；逐版本训练段读数只给处理组。"""
    lines = ["# 上一轮你提交的版本"]
    for entry in history:
        for variant in entry["variants"]:
            line = f"- {variant['expression']}"
            if with_numbers and variant.get("train_scorecard"):
                card = variant["train_scorecard"]
                readings = []
                if card.get("icir_train") is not None:
                    readings.append(f"训练段 ICIR {card['icir_train']:+.3f}")
                if card.get("monotonicity_train") is not None:
                    readings.append(f"单调性 {card['monotonicity_train']:+.3f}")
                if readings:
                    line += "（" + "，".join(readings) + "）"
            lines.append(line)
    return "\n".join(lines)


def build_prompt(
    arm: str,
    seed: dict[str, Any],
    round_no: int,
    history: list[dict[str, Any]],
    *,
    scorecard: dict[str, Any] | None,
    variants: int = VARIANTS_PER_CALL,
) -> str:
    """单次提案 prompt。两臂共享 header/合同/种子/指令；差异只在体检单与轮间读数。

    ``arm == "control"`` 时 ``scorecard`` 被忽略（对照臂不得看到任何读数）；
    ``round_no`` 由调用方保留用于记账——轮次信息已在 ``history`` 内，不进 prompt。
    """
    if arm not in ("treatment", "control"):
        raise ValueError(f"未知臂 {arm!r}（仅 treatment/control）")
    parts = [_PROMPT_HEADER, _PROMPT_CONTRACT, f"# 种子因子\n{seed['expression']}"]
    if arm == "treatment" and scorecard is not None:
        parts.append(_format_scorecard(scorecard))
    if history:
        parts.append(_format_history(history, with_numbers=(arm == "treatment")))
    parts.append(_PROMPT_INSTRUCTION.format(variants=variants))
    return "\n\n".join(parts)


# ── §6 客户端（gateway 薄包；唯一 LLM 入口）──────────────────────────────
class PayloadError(ValueError):
    """响应不可解析为 JSON 对象；``raw_text`` 保留原文供排障。"""

    def __init__(self, message: str, raw_text: str) -> None:
        super().__init__(message)
        self.raw_text = raw_text


@dataclass
class GatewayRefinementClient:
    """gateway ``complete_text`` 薄适配：档位经 ``route_proposal_call``，profile 钉死。

    构造即解析路由（``__post_init__``）；模块导入不触碰 gateway/路由，便于单测
    只测 prompt 而不发任何网络调用。
    """

    mode: str = MODEL_MODE

    def __post_init__(self) -> None:
        from finance_agent.factors.propose import route_proposal_call

        self._route = route_proposal_call(self.mode)

    @property
    def profile(self) -> dict[str, Any]:
        primary = self._route.primary
        return {
            "name": primary.name,
            "model": primary.model,
            "base_url": primary.base_url,
        }

    def complete_json(self, prompt: str, *, metadata: dict[str, Any]) -> tuple[dict, dict]:
        """返回 ``(payload, gateway_meta)``；不可解析抛 ``PayloadError``（带原文）。"""
        from finance_agent.llm.contracts import extract_json
        from finance_agent.llm.gateway import complete_text

        text, meta = complete_text(
            [{"role": "user", "content": prompt}],
            purpose="factor_proposal",
            profile=self._route.primary,
            trace={"name": "factor_refinement.pilot", "metadata": metadata},
        )
        try:
            return extract_json(text), meta
        except json.JSONDecodeError as exc:
            raise PayloadError(f"响应不是合法 JSON：{exc}", raw_text=text) from exc


# ── §7 两臂回路 ──────────────────────────────────────────────────────────
def _json_safe(value: Any) -> Any:
    """递归把非有限 float 换成 None，保证 json.dumps 输出严格合法 JSON。"""
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if isinstance(value, dict):
        return {key: _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_json_safe(item) for item in value]
    return value


def validate_variants(
    payload: dict[str, Any], *, seed_expression: str
) -> tuple[list[dict[str, Any]], list[str]]:
    from finance_agent.factors.dsl import parse, serialize
    from finance_agent.factors.propose import validate_proposal_payload

    raw_variants = payload.get("variants") if isinstance(payload, dict) else None
    if not isinstance(raw_variants, list):
        return [], ["payload 缺 variants 列表"]
    seed_canonical = serialize(parse(seed_expression))
    valid: list[dict[str, Any]] = []
    errors: list[str] = []
    for index, item in enumerate(raw_variants):
        proposal, error = validate_proposal_payload(item)
        if proposal is None:
            errors.append(f"variants[{index}]: {error}")
            continue
        canonical = serialize(parse(proposal.expression))
        valid.append(
            {
                "expression": proposal.expression,
                "hypothesis": proposal.hypothesis,
                "category": proposal.category,
                "change_note": str(item.get("change_note") or "") if isinstance(item, dict) else "",
                "identical_to_seed": canonical == seed_canonical,
            }
        )
    return valid, errors


def call_with_repair(
    client: Any,
    prompt: str,
    *,
    metadata: dict[str, Any],
    max_repairs: int,
    seed_expression: str,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[str]]:
    from finance_agent.llm.errors import LLMError

    calls: list[dict[str, Any]] = []
    variants: list[dict[str, Any]] = []
    errors: list[str] = []
    current = prompt
    for attempt in range(max_repairs + 1):
        started = time.time()
        raw_text = ""
        error_type = ""
        retry_same_prompt = False
        try:
            payload, meta = client.complete_json(current, metadata=metadata)
            parsed_ok = True
            attempt_errors: list[str] = []
            attempt_variants, attempt_errors = validate_variants(
                payload, seed_expression=seed_expression
            )
        except PayloadError as exc:
            payload, meta = {}, {}
            parsed_ok = False
            raw_text = exc.raw_text
            error_type = type(exc).__name__
            attempt_variants, attempt_errors = [], [f"{error_type}: {exc}"]
        except LLMError as exc:
            payload, meta = {}, {}
            parsed_ok = False
            error_type = type(exc).__name__
            attempt_variants, attempt_errors = [], [f"{error_type}: {exc}"]
            retry_same_prompt = True
        except ValueError as exc:
            payload, meta = {}, {}
            parsed_ok = False
            error_type = type(exc).__name__
            attempt_variants, attempt_errors = [], [f"{error_type}: {exc}"]
        calls.append(
            {
                "attempt": attempt,
                "prompt_sha256": hashlib.sha256(current.encode("utf-8")).hexdigest(),
                "prompt": current,
                "raw": payload,
                "parsed_ok": parsed_ok,
                "errors": attempt_errors,
                "error_type": error_type,
                "raw_text": raw_text[:2000],
                "usage_estimated": True,
                "meta_subset": {
                    key: meta.get(key) for key in ("finish_reason", "resume_count") if key in meta
                },
                "ts": round(time.time() - started, 3),
            }
        )
        variants, errors = attempt_variants, attempt_errors
        if variants or attempt >= max_repairs:
            break
        if retry_same_prompt:
            continue
        current = (
            prompt
            + "\n\n上一次输出未通过校验：\n- "
            + "\n- ".join(attempt_errors)
            + "\n请只输出 JSON，并修正上述问题。"
        )
    return variants, calls, errors


def completed_keys(path: Path) -> set[str]:
    keys: set[str] = set()
    if not path.is_file():
        return keys
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            continue
        if record.get("key"):
            keys.add(str(record["key"]))
    return keys


def _budget_used(path: Path) -> tuple[int, int]:
    """已落盘调用的 (次数, prompt+原始输出字符数)；坏行跳过（与 completed_keys 同款）。"""
    calls = chars = 0
    if not path.is_file():
        return calls, chars
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            continue
        calls += 1
        chars += len(str(record.get("prompt") or "")) + len(
            json.dumps(record.get("raw") or {}, ensure_ascii=False)
        )
    return calls, chars


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    """读 JSONL：空行与坏行跳过（截断行不得中断汇总）；文件缺失仍抛错。"""
    records: list[dict[str, Any]] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            records.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return records


def run_single(
    arm: str,
    seed: dict[str, Any],
    round_no: int,
    ctx: Ctx,
    client: Any,
    out: Path,
    *,
    rounds: int,
    variants: int,
    resume_keys: set[str],
) -> dict[str, int]:
    key = f"{arm}:{seed['factor_id']}:{round_no}"
    if key in resume_keys:
        return {"calls": 0, "variants": 0, "chars": 0}
    calls_path = out / "calls.jsonl"
    variants_path = out / "variants.jsonl"
    history = _load_history(variants_path, arm, seed["factor_id"], round_no)
    scorecard = compute_scorecard(seed["expression"], ctx=ctx) if arm == "treatment" else None
    prompt = build_prompt(arm, seed, round_no, history, scorecard=scorecard, variants=variants)
    generated, calls, _errors = call_with_repair(
        client,
        prompt,
        metadata={"arm": arm, "seed_id": seed["factor_id"], "round": round_no},
        max_repairs=MAX_REPAIR_ATTEMPTS,
        seed_expression=seed["expression"],
    )
    with calls_path.open("a", encoding="utf-8") as handle:
        for call in calls:
            handle.write(
                json.dumps(
                    _json_safe(
                        {
                            **call,
                            "key": key,
                            "arm": arm,
                            "seed_id": seed["factor_id"],
                            "round": round_no,
                        }
                    ),
                    ensure_ascii=False,
                )
                + "\n"
            )
    for index, variant in enumerate(generated):
        train_scorecard = (
            compute_scorecard(variant["expression"], ctx=ctx)
            if arm == "treatment" and round_no < rounds
            else None
        )
        record = {
            **variant,
            "key": key,
            "arm": arm,
            "seed_id": seed["factor_id"],
            "round": round_no,
            "index": index,
            "train_scorecard": train_scorecard,
        }
        with variants_path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(_json_safe(record), ensure_ascii=False) + "\n")
    chars = sum(
        len(str(call.get("prompt") or ""))
        + len(json.dumps(call.get("raw") or {}, ensure_ascii=False))
        for call in calls
    )
    return {"calls": len(calls), "variants": len(generated), "chars": chars}


def run_all(
    seeds: list[dict[str, Any]],
    ctx: Ctx,
    client: Any,
    out: Path,
    *,
    rounds: int,
    variants: int,
    phase: str = "full",
) -> dict[str, Any]:
    """seed → round → arm 交错：两臂在同一时间窗内相邻调用（控制 provider 漂移）。

    已完成（全部预期 key 都在 calls.jsonl）时立即返回，不做预算/墙钟检查——
    已完成轮次的重入不得写 abort.json。干跑（phase="dry"）每次重设
    ``budget_started_at``；正式跑保留起点（进程被杀后续跑需按 run_dry_or_full
    文档手动重置并留痕）。
    """
    out.mkdir(parents=True, exist_ok=True)
    (out / "abort.json").unlink(missing_ok=True)
    resume = completed_keys(out / "calls.jsonl")
    calls_done, chars_done = _budget_used(out / "calls.jsonl")
    expected_keys = {
        f"{arm}:{int(seed['factor_id'])}:{round_no}"
        for seed in seeds
        for round_no in range(1, rounds + 1)
        for arm in ("treatment", "control")
    }
    if expected_keys <= resume:
        return {
            "calls": calls_done,
            "chars": chars_done,
            "aborted": None,
            "already_complete": True,
        }
    started_path = out / "budget_started_at"
    if phase == "dry":
        started = time.time()
        started_path.write_text(str(started), encoding="utf-8")
    elif started_path.is_file():
        started = float(started_path.read_text(encoding="utf-8").strip())
    else:
        started = time.time()
        started_path.write_text(str(started), encoding="utf-8")
    for seed in seeds:
        for round_no in range(1, rounds + 1):
            for arm in ("treatment", "control"):
                if time.time() - started > WALL_CLOCK_SECONDS:
                    return _write_abort(out, "wall_clock", calls_done, chars_done)
                if calls_done >= BUDGET_CALLS:
                    return _write_abort(out, "calls", calls_done, chars_done)
                if chars_done >= BUDGET_CHARS:
                    return _write_abort(out, "chars", calls_done, chars_done)
                stats = run_single(
                    arm,
                    seed,
                    round_no,
                    ctx,
                    client,
                    out,
                    rounds=rounds,
                    variants=variants,
                    resume_keys=resume,
                )
                calls_done += stats["calls"]
                chars_done += stats["chars"]
    return {"calls": calls_done, "chars": chars_done, "aborted": None}


def _write_abort(out: Path, reason: str, calls: int, chars: int) -> dict[str, Any]:
    payload = {
        "reason": reason,
        "calls": calls,
        "chars": chars,
        "ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
    }
    (out / "abort.json").write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return {"calls": calls, "chars": chars, "aborted": reason}


def _load_history(
    variants_path: Path, arm: str, seed_id: int, until_round: int
) -> list[dict[str, Any]]:
    rounds: dict[int, list[dict[str, Any]]] = {}
    if variants_path.is_file():
        for line in variants_path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            try:
                record = json.loads(line)
            except json.JSONDecodeError:
                continue
            if (
                record.get("arm") == arm
                and int(record.get("seed_id", -1)) == seed_id
                and int(record.get("round", 0)) < until_round
            ):
                rounds.setdefault(int(record["round"]), []).append(record)
    return [{"round": round_no, "variants": rounds[round_no]} for round_no in sorted(rounds)]


# ── §8 沙箱评测（五道闸；全部生产函数，零写入）───────────────────────────
GATE_ORDER: tuple[str, ...] = (
    "g0_dedup",
    "g1_field_precheck",
    "g1_coverage",
    "g2_icir",
    "g2_monotonicity",
    "g3_significance",
    "g4_pool",
    "g5_oos",
)
_DETAIL_KEEP = (
    "missing_rate",
    "missing_fields",
    "missing_groups",
    "mean",
    "icir",
    "n_samples",
    "spearman",
    "increment",
    "correlation",
    "duplicate_of",
    "icir_train",
    "icir_val",
    "p_adj",
    "q10_q1",
    "valid_days",
)


def _gate_record(result: Any) -> dict[str, Any]:
    """闸口结果 → 严格 JSON 可写的记录（detail 走白名单 + 数值归一）。

    生产闸口可能把 numpy 标量放进 ``detail``（``np.float64`` 是 ``float`` 子类，
    但 ``np.float32`` / ``np.int64`` 不是 ``int``），直接 ``json.dumps`` 会失败；
    这里把 ``numbers.Real``（排除 ``bool``）统一成 ``float`` 并保留 6 位，非有限值落
    ``None``。
    """
    detail = result.detail or {}
    record: dict[str, Any] = {}
    for key, value in detail.items():
        if key not in _DETAIL_KEEP:
            continue
        if isinstance(value, numbers.Real) and not isinstance(value, bool):
            number = float(value)
            record[key] = round(number, 6) if math.isfinite(number) else None
        else:
            record[key] = value
    return {
        "passed": bool(result.passed),
        "reason": None if result.reason is None else str(result.reason),
        "detail": record,
    }


def evaluate_expression(expression: str, *, ctx: Ctx, pool_cache: Any) -> dict[str, Any]:
    from finance_agent.factors.dsl import (
        DSLParseError,
        FactorComplexityError,
        parse,
        serialize,
    )
    from finance_agent.factors.eval_engine import evaluate, rank_ic_series
    from finance_agent.factors.validate import (
        _dedup_gate,
        _panel_precheck,
        check_computability,
        check_monotonicity,
        check_out_of_sample,
        check_pool_increment,
        check_significance,
        check_single_factor,
    )

    try:
        node = parse(expression)
    except (DSLParseError, FactorComplexityError) as exc:
        return {
            "parse_ok": False,
            "gates": {},
            "first_fail": "parse",
            "all_passed": False,
            "error": str(exc),
        }
    ast_json = serialize(node)
    gates: dict[str, Any] = {}
    gates["g0_dedup"] = _gate_record(_dedup_gate(ast_json, db_path=ctx.lib))
    # 生产 admit_candidates 在 evaluate 之前做字段预检：合法但当前面板缺失的
    # 可选字段（float_cap / turnover / listed_days）不得抛裸 ValueError 中断整批。
    precheck = _panel_precheck(node, ctx.panel)
    if precheck is not None:
        gates["g1_field_precheck"] = _gate_record(precheck)
        for name in GATE_ORDER[2:]:
            gates[name] = {"passed": False, "reason": "not_evaluated", "detail": {}}
        # 闸 0 命中时首拒闸是 g0_dedup——预检只是首个「已求值且失败」的闸，不能越过闸 0。
        first_fail = "g0_dedup" if not gates["g0_dedup"]["passed"] else "g1_field_precheck"
        return {
            "parse_ok": True,
            "gates": gates,
            "first_fail": first_fail,
            "all_passed": False,
        }
    gates["g1_field_precheck"] = {"passed": True, "reason": None, "detail": {}}
    values = evaluate(node, ctx.panel)
    ic = rank_ic_series(values, ctx.fwd)
    gates["g1_coverage"] = _gate_record(
        check_computability(values, data_mask=ctx.panel.rows_present)
    )
    gates["g2_icir"] = _gate_record(check_single_factor(ic))
    gates["g2_monotonicity"] = _gate_record(check_monotonicity(values, ctx.fwd, ic))
    gates["g3_significance"] = _gate_record(
        check_significance({"candidate": ic}, seed=GATE3_SEED)["candidate"]
    )
    gates["g4_pool"] = _gate_record(
        check_pool_increment(
            ic, values, ctx.pool, ctx.panel, db_path=ctx.lib, pool_cache=pool_cache
        )
    )
    gates["g5_oos"] = _gate_record(check_out_of_sample(values, ctx.fwd))
    first_fail = next((name for name in GATE_ORDER if not gates[name]["passed"]), None)
    return {
        "parse_ok": True,
        "gates": gates,
        "first_fail": first_fail,
        "all_passed": first_fail is None,
    }


def run_evaluate_phase(out: Path, *, prereg_digest: str) -> dict[str, Any]:
    """读 ``variants.jsonl`` → 逐条过五道闸 → 覆写 ``gate_results.jsonl``（严格 JSON）。

    先与 seeds 冻结核对（输入副本 sha + 预登记 sha）再建面板——防止用错快照或改过
    的预登记产出闸门读数。``variants.jsonl`` 缺失仍报错（正式跑没产出就无从评测）；
    但单行截断/坏 JSON 只跳过该行——整批中断会让已跑完的调用无法出读数。
    """
    from finance_agent.factors.validate import _PoolEvalCache

    seeds_meta = json.loads((out / "seeds.json").read_text(encoding="utf-8"))
    _assert_frozen(seeds_meta, prepare_inputs(), prereg_digest)
    ctx = build_ctx()
    cache = _PoolEvalCache()
    variants: list[dict[str, Any]] = []
    for line in (out / "variants.jsonl").read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            variants.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    results: list[dict[str, Any]] = []
    for variant in variants:
        outcome = evaluate_expression(variant["expression"], ctx=ctx, pool_cache=cache)
        results.append(
            {
                **outcome,
                **{
                    name: variant[name]
                    for name in ("key", "arm", "seed_id", "round", "index", "expression")
                },
                "identical_to_seed": bool(variant.get("identical_to_seed")),
            }
        )
    with (out / "gate_results.jsonl").open("w", encoding="utf-8") as handle:
        for record in results:
            handle.write(json.dumps(_json_safe(record), ensure_ascii=False) + "\n")
    return {"variants": len(results), "passed": sum(r["all_passed"] for r in results)}


# ── §9 汇总与判据 ────────────────────────────────────────────────────────
def fisher_one_sided(treatment: int, control: int, n_per_arm: int) -> float:
    """Fisher 精确检验单侧 p（超几何尾概率）：处理组过闸数 ≥ 观测值的概率。"""
    total = treatment + control
    denominator = math.comb(2 * n_per_arm, total)
    upper = min(n_per_arm, total)
    numerator = sum(
        math.comb(n_per_arm, k) * math.comb(n_per_arm, total - k)
        for k in range(treatment, upper + 1)
    )
    return numerator / denominator


def criterion(treatment: int, control: int) -> str:
    """预登记判据：≥5 且领先 ≥4 → 值得产品化；差 ≤2 → 不做；其余扩样再判。"""
    if treatment >= 5 and treatment - control >= 4:
        return "值得产品化"
    if treatment - control <= 2:
        return "不做"
    return "扩样再判"


def summarize(out: Path, *, allow_partial: bool = False) -> dict[str, Any]:
    """读正式跑目录产物 → 两臂读数 + 预登记判定 + 预算/失败率。

    生命周期门禁（`allow_partial=False` 时）：`run_meta.phase` 必须是 ``full``；
    不得是停止规则中止的运行；`calls.jsonl` 必须覆盖全部预期 key
    （seeds × 2 臂 × run_meta.rounds）。任何一条不满足都拒绝出判定——
    半截读数不得冒充正式结论。``allow_partial=True`` 仅用于诊断：照常输出
    计数与 Fisher p，但判定固定为「不判定（运行不完整）」。

    计分口径：``parse_ok`` 为真且 ``identical_to_seed`` 为假（同构副本不算改进）；
    ``first_fail`` 直方图只统计计分变体。``underpowered`` 缺键记 ``None``——
    冻结的 30 种子产物早于该键。

    失败率按预登记停止规则②的「**最终**失败率（含修复后仍失败）」：以 key 的最后
    一次尝试判定，``failed_calls`` = 最终失败的 key 数；``calls`` 仍是尝试数
    （预算口径），``failed_attempts`` 只作诊断（修复成功的调用不计失败）。
    """
    run_meta = json.loads((out / "run_meta.json").read_text(encoding="utf-8"))
    if run_meta.get("phase") != "full" and not allow_partial:
        raise SystemExit("尚未正式跑：run_meta.phase != full")
    aborted = (run_meta.get("run") or {}).get("aborted")
    if aborted is not None and not allow_partial:
        raise SystemExit(f"运行已中止（{aborted}）；诊断可加 --allow-partial")
    gate_results = _read_jsonl(out / "gate_results.jsonl")
    calls = _read_jsonl(out / "calls.jsonl")
    seeds_meta = json.loads((out / "seeds.json").read_text(encoding="utf-8"))
    seeds = seeds_meta["seeds"]
    rounds = int(run_meta.get("rounds") or ROUNDS)
    expected_keys = {
        f"{arm}:{int(seed['factor_id'])}:{round_no}"
        for arm in ("treatment", "control")
        for seed in seeds
        for round_no in range(1, rounds + 1)
    }
    missing = expected_keys - completed_keys(out / "calls.jsonl")
    if missing and not allow_partial:
        raise SystemExit(f"运行不完整：缺 {len(missing)} 个 key")
    incomplete = bool(missing)
    per_arm: dict[str, Any] = {}
    for arm in ("treatment", "control"):
        rows = [row for row in gate_results if row.get("arm") == arm]
        counted = [row for row in rows if row.get("parse_ok") and not row.get("identical_to_seed")]
        passed = [row for row in counted if row.get("all_passed")]
        first_fail: dict[str, int] = {}
        for row in counted:
            label = str(row.get("first_fail"))
            first_fail[label] = first_fail.get(label, 0) + 1
        passed_seeds = sorted({int(row["seed_id"]) for row in passed})
        per_arm[arm] = {
            "variants": len(counted),
            "passed_variants": len(passed),
            "passed_seeds": passed_seeds,
            "passed_seed_count": len(passed_seeds),
            "first_fail": first_fail,
        }
    chars = sum(
        len(str(call.get("prompt") or ""))
        + len(json.dumps(call.get("raw") or {}, ensure_ascii=False))
        for call in calls
    )
    # 同一 key 的尝试在 calls.jsonl 中连续写入：最后一次覆盖即「最终结果」。
    final_by_key: dict[str, dict[str, Any]] = {}
    for call in calls:
        final_by_key[str(call["key"])] = call
    failed_keys = sum(1 for call in final_by_key.values() if not call.get("parsed_ok", False))
    failed_attempts = sum(1 for call in calls if not call.get("parsed_ok", False))
    abort_path = out / "abort.json"
    abort_payload: dict[str, Any] = {}
    if abort_path.is_file():
        try:
            abort_payload = json.loads(abort_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            abort_payload = {}
    abort = {
        "aborted": abort_path.is_file(),
        "abort_reason": abort_payload.get("reason"),
        "calls_exceeded": len(calls) >= BUDGET_CALLS,
        "chars_exceeded": chars >= BUDGET_CHARS,
    }
    treatment = per_arm["treatment"]["passed_seed_count"]
    control = per_arm["control"]["passed_seed_count"]
    verdict = criterion(treatment, control)
    if allow_partial and (aborted is not None or incomplete):
        verdict = "不判定（运行不完整）"
    return {
        "pilot": "targeted-refinement/v1",
        "seeds": len(seeds),
        "underpowered": seeds_meta.get("underpowered"),
        "per_arm": per_arm,
        "criterion": verdict,
        "fisher_p": round(fisher_one_sided(treatment, control, max(len(seeds), 1)), 6),
        "calls": len(calls),
        "chars": chars,
        "estimated_tokens": round(chars / 1.6),
        "failed_calls": failed_keys,
        "failed_attempts": failed_attempts,
        "stop_rule_2": failed_keys / max(len(final_by_key), 1) > 0.20,
        "incomplete": incomplete,
        "missing_key_count": len(missing),
        "abort": abort,
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
    }


def write_summary(out: Path, summary: dict[str, Any]) -> None:
    """落 ``summary.json`` + ``summary.md``；md 首行是一句人话（读数 + 判定 + p）。

    中止/不完整的运行首行必须显式写「运行已中止 / 未完成，不判定」，不得把半截
    读数包装成正式结论；预算行同时给出失败 key 数与失败尝试数。
    """
    (out / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    treat = summary["per_arm"]["treatment"]
    control = summary["per_arm"]["control"]
    underpowered = summary["underpowered"]
    underpowered_text = "None（seeds.json 未记录）" if underpowered is None else str(underpowered)
    counts = (
        f"处理组 {treat['passed_seed_count']}/{summary['seeds']} 个种子过闸、"
        f"对照组 {control['passed_seed_count']}/{summary['seeds']} 个"
    )
    if summary["abort"]["aborted"] or summary.get("incomplete"):
        aborted = summary["abort"]["aborted"]
        status = "已中止" if aborted else "未完成"
        reason = summary["abort"].get("abort_reason")
        reason_text = f"（原因 {reason}）" if aborted and reason else ""
        first_line = (
            f"定向改进试点读数：运行{status}{reason_text}，不判定——{counts}；"
            f"缺 {summary.get('missing_key_count', 0)} 个 key，"
            f"失败 key {summary['failed_calls']} 个、失败尝试 {summary['failed_attempts']} 次。"
        )
    else:
        first_line = (
            f"定向改进试点读数：本轮测量 {summary['seeds']} 个被拒因子经改进后能否通过生产五道闸——"
            f"{counts}；预登记判定 = {summary['criterion']}"
            f"（Fisher 单侧 p={summary['fisher_p']}）。"
        )
    lines = [
        first_line,
        "",
        "| 臂 | 计分变体 | 过闸变体 | 过闸种子数 | 首拒闸分布 |",
        "|---|---|---|---|---|",
        f"| 处理 | {treat['variants']} | {treat['passed_variants']} | "
        f"{treat['passed_seed_count']} | {treat['first_fail']} |",
        f"| 对照 | {control['variants']} | {control['passed_variants']} | "
        f"{control['passed_seed_count']} | {control['first_fail']} |",
        "",
        (
            f"预算：调用 {summary['calls']} 次，prompt+输出字符 {summary['chars']}，"
            f"估算 tokens {summary['estimated_tokens']}；"
            f"失败 key {summary['failed_calls']} 个（失败尝试 {summary['failed_attempts']} 次），"
            f"stop_rule_2={summary['stop_rule_2']}，underpowered={underpowered_text}。"
            "token 用量由字符数 ÷1.6 估算，真实用量以 Langfuse trace 为准。"
        ),
    ]
    (out / "summary.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


# ── §3 CLI：seeds 阶段产物 ───────────────────────────────────────────────
def run_seeds_phase(out: Path, prereg: Path, *, refresh_inputs: bool = False) -> None:
    """扫描/冻结种子；不得写入已有运行产物的目录（防覆盖正式跑的 calls/variants）。"""
    run_meta_path = out / "run_meta.json"
    existing_phase = (
        json.loads(run_meta_path.read_text(encoding="utf-8")).get("phase")
        if run_meta_path.is_file()
        else None
    )
    if (
        (out / "calls.jsonl").is_file()
        or (out / "variants.jsonl").is_file()
        or existing_phase == "full"
    ):
        raise SystemExit("seeds 阶段不得写入已有运行产物的目录（换 --out）")
    fields, digest = check_preregister(prereg)
    meta = prepare_inputs(refresh=refresh_inputs)
    ctx = build_ctx()
    scanned = scan_seed_candidates(ctx)
    band_low = SEED_BAND_LOW
    candidates = pick_band_seeds(scanned, low=band_low, high=SEED_BAND_HIGH, count=len(scanned))
    if len(candidates) < SEED_COUNT:
        band_low = SEED_BAND_FALLBACK_LOW
        candidates = pick_band_seeds(scanned, low=band_low, high=SEED_BAND_HIGH, count=len(scanned))
    seeds = freeze_seeds(ctx, candidates, count=SEED_COUNT)
    underpowered = len(seeds) < SEED_COUNT
    if underpowered:
        print(
            f"WARNING: 种子不足（{len(seeds)}/{SEED_COUNT}），本批 underpowered——"
            "统计功效不足，结论只能作诊断信号，不得用于决策"
        )
    out.mkdir(parents=True, exist_ok=True)
    run_meta = {
        "pilot": "targeted-refinement/v1",
        "phase": "seeds",
        "started_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "prereg_sha256": digest,
        "prereg_fields": fields,
        "inputs": meta,
        "panel": {
            "days": len(ctx.panel.fields["close"].index),
            "codes": int(ctx.panel.fields["close"].shape[1]),
            "first": str(ctx.panel.fields["close"].index[0]),
            "last": str(ctx.panel.fields["close"].index[-1]),
            "train_days": len(ctx.train_dates),
            "val_days": len(ctx.val_dates),
        },
        "pool": {"size": len(ctx.pool), "sha256": _sha_json(ctx.pool)},
        "band": {"low": band_low, "high": SEED_BAND_HIGH, "count": len(seeds)},
        "underpowered": underpowered,
    }
    (out / "run_meta.json").write_text(
        json.dumps(run_meta, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (out / "pool_snapshot.json").write_text(
        json.dumps(ctx.pool, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    (out / "seeds.json").write_text(
        json.dumps(
            {
                "seeds": seeds,
                "band": run_meta["band"],
                "panel": run_meta["panel"],
                "inputs": meta,
                "prereg_sha256": digest,
                "underpowered": underpowered,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    print(
        json.dumps(
            {
                "phase": "seeds",
                "seeds": len(seeds),
                "band": [band_low, SEED_BAND_HIGH],
                "first_fail": _count_first_fail(seeds),
            },
            ensure_ascii=False,
        )
    )


def _count_first_fail(seeds: Iterable[dict[str, Any]]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for seed in seeds:
        key = str(seed["baseline_first_fail"])
        counts[key] = counts.get(key, 0) + 1
    return counts


def _sha_json(payload: Any) -> str:
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


# ── §10 CLI（把 phases 接到实现）─────────────────────────────────────────
def _assert_frozen(seeds_meta: dict[str, Any], inputs: dict[str, Any], prereg_digest: str) -> None:
    """seeds 冻结一致性：输入副本 sha 与预登记 sha 都必须与当前运行一致。"""
    frozen = seeds_meta.get("inputs") or {}
    for key in ("snapshot_sha256", "library_sha256"):
        if frozen.get(key) and frozen[key] != inputs[key]:
            raise SystemExit(
                f"输入副本与 seeds 冻结时不一致（{key}）：请换新 --out 后 --refresh-inputs 重跑 seeds"
            )
    frozen_digest = seeds_meta.get("prereg_sha256")
    if frozen_digest and frozen_digest != prereg_digest:
        raise SystemExit("预登记与 seeds 冻结时不一致")


def run_dry_or_full(
    out: Path,
    *,
    seeds_path: Path,
    rounds: int,
    variants: int,
    seeds_limit: int,
    phase: str,
    prereg_digest: str,
    prereg_fields: dict[str, str],
    refresh_inputs: bool = False,
) -> None:
    """干跑/正式跑共用入口；干跑落 ``out/dry``（不与正式跑共享 calls.jsonl 续跑键）。

    正式跑与 seeds 阶段的 ``run_meta.json`` 合并（``band`` 等键存活），并拒绝在
    已结束的正式跑目录上再跑一次（预登记⑤「只判一次」）。

    中止即终止：calls/chars/wall_clock 任一停止规则触发后写 ``abort.json``，该目录
    不得续跑——续跑会突破预登记上限。进程/容器被杀（run_meta 仍停在 seeds 阶段、
    无 full 记录）时，可在**重置 ``budget_started_at`` 并在 ``resume_note.json``
    记录原因**之后用原命令续跑（calls.jsonl 的 key 去重）；重置是刻意且留痕的
    动作，不是默认行为。
    """
    run_dir = out / "dry" if phase == "dry" else out
    meta_path = run_dir / "run_meta.json"
    existing: dict[str, Any] = {}
    if phase == "full" and meta_path.is_file():
        existing = json.loads(meta_path.read_text(encoding="utf-8"))
        if existing.get("phase") == "full" and "run" in existing:
            status = "完成"
            abort_path = run_dir / "abort.json"
            if abort_path.is_file():
                reason = None
                try:
                    reason = json.loads(abort_path.read_text(encoding="utf-8")).get("reason")
                except json.JSONDecodeError:
                    reason = None
                if reason:
                    status = f"中止 {reason}"
            raise SystemExit(f"本轮已结束（{status}）；重跑请换 --out 目录")
    seeds_meta = json.loads(seeds_path.read_text(encoding="utf-8"))
    meta = prepare_inputs(refresh=refresh_inputs)
    _assert_frozen(seeds_meta, meta, prereg_digest)
    ctx = build_ctx()
    seeds = seeds_meta["seeds"]
    if seeds_limit:
        seeds = seeds[:seeds_limit]
    client = GatewayRefinementClient()
    outcome = run_all(seeds, ctx, client, run_dir, rounds=rounds, variants=variants, phase=phase)
    run_meta = {
        **existing,
        "pilot": "targeted-refinement/v1",
        "phase": phase,
        "started_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "prereg_sha256": prereg_digest,
        "prereg_fields": prereg_fields,
        "inputs": meta,
        "model": client.profile,
        "panel": {
            "days": len(ctx.panel.fields["close"].index),
            "codes": int(ctx.panel.fields["close"].shape[1]),
            "first": str(ctx.panel.fields["close"].index[0]),
            "last": str(ctx.panel.fields["close"].index[-1]),
            "train_days": len(ctx.train_dates),
            "val_days": len(ctx.val_dates),
        },
        "pool": {"size": len(ctx.pool), "sha256": _sha_json(ctx.pool)},
        "seeds": len(seeds),
        "rounds": rounds,
        "variants_per_call": variants,
        "run": outcome,
    }
    run_dir.mkdir(parents=True, exist_ok=True)
    meta_path.write_text(json.dumps(run_meta, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"phase": phase, **outcome, "seeds": len(seeds)}, ensure_ascii=False))


def main_dispatch(args: argparse.Namespace, fields: dict[str, str], digest: str) -> int:
    out = Path(args.out)
    if args.phase == "seeds":
        run_seeds_phase(out, Path(args.prereg), refresh_inputs=args.refresh_inputs)
    elif args.phase in ("dry", "full"):
        seeds_path = Path(args.seeds) if args.seeds else out / "seeds.json"
        run_dry_or_full(
            out,
            seeds_path=seeds_path,
            rounds=args.rounds,
            variants=args.variants,
            seeds_limit=args.seeds_limit,
            phase=args.phase,
            prereg_digest=digest,
            prereg_fields=fields,
            refresh_inputs=args.refresh_inputs,
        )
    elif args.phase == "evaluate":
        print(json.dumps(run_evaluate_phase(out, prereg_digest=digest), ensure_ascii=False))
    elif args.phase == "summary":
        summary = summarize(out, allow_partial=bool(getattr(args, "allow_partial", False)))
        write_summary(out, summary)
        print(json.dumps(summary, ensure_ascii=False))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="定向改进双臂试点")
    sub = parser.add_subparsers(dest="phase", required=True)
    for phase in ("seeds", "dry", "full", "evaluate", "summary"):
        cmd = sub.add_parser(phase)
        cmd.add_argument("--out", required=True)
        cmd.add_argument(
            "--prereg",
            default="/app/reports/evals/2026-12-07-targeted-refinement/prereg.md",
        )
        cmd.add_argument("--refresh-inputs", action="store_true")
        if phase in ("dry", "full"):
            cmd.add_argument("--seeds-limit", type=int, default=0)
            cmd.add_argument("--rounds", type=int, default=ROUNDS)
            cmd.add_argument("--variants", type=int, default=VARIANTS_PER_CALL)
        if phase in ("dry", "full", "evaluate", "summary"):
            cmd.add_argument("--seeds", default="")
        if phase == "summary":
            cmd.add_argument("--allow-partial", action="store_true")
    args = parser.parse_args(argv)
    fields, digest = check_preregister(Path(args.prereg))
    print(json.dumps({"prereg_sha256": digest, "phase": args.phase}, ensure_ascii=False))
    return main_dispatch(args, fields, digest)


if __name__ == "__main__":
    sys.exit(main())
