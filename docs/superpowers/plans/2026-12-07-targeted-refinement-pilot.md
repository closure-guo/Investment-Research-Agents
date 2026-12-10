# 定向改进双臂试点实施计划（Targeted Refinement Pilot）

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 在沙箱里用双臂对照验证一件事——把「弱在哪一科 + 训练段读数」告诉模型，能否比盲改造出更多能过五道闸的因子；预注册判据达到才谈产品化。

**Architecture:** 单个实验脚本 `scripts/factor_refinement_pilot.py` 在 backend 容器内运行（容器是唯一同时具备生产数据卷与生产 LLM 档案（`env:openai/deepseek-v4.1-flash`）的环境）。五道闸逐闸调用 `finance_agent.factors.validate` 的生产函数（`check_*` / `_dedup_gate`），**绝不调用** `admit_candidates` / `_persist_rejection`；快照库与因子库先经 SQLite backup API 拷到容器 `/tmp` 副本，全部读写落在副本上，生产库零写入。两臂唯一差异 = 体检单与轮间读数；prompt 里的数字只来自训练段。产物写 `/app/reports/...`（bind mount 回宿主 `reports/`，该目录已 gitignore）。

**Tech Stack:** Python 3.12 / pandas / SQLite backup API / `finance_agent.factors`（`eval_engine`、`validate`、`dsl`、`library`、`monthly`、`propose` 的合同校验）/ `finance_agent.llm`（`gateway.complete_text`、`resolver`、`router`、`contracts.extract_json`）。

## 全局约束

- **五道闸与阈值一字不改**：只引用 `factors/constraints.py` 常量（`MIN_ABS_ICIR=0.3`、`MIN_DECILE_MONOTONICITY=0.6`、`MAX_IC_CORRELATION=0.7`、`MAX_MISSING_RATE=0.2`、`TRAIN_FRACTION=0.7`、`ADMISSION_PANEL_LOOKBACK_DAYS=500`）；不降阈值、不改 category 枚举、不新增 DSL 字段/算子。
- **生产库零写入**：脚本源码中不得出现 `admit_candidates(` / `_persist_rejection(` / `record_rejected_factor(` 的调用（有守卫测试）；源库一律 `sqlite3.connect("file:...?mode=ro", uri=True)` + `backup()` 到 `/tmp/factor_refinement_pilot/`，所有闸门/查重/IC 序列读取都用副本路径。
- **泄漏纪律**：prompt 中出现的任何数字只能来自训练段（`train_validation_split` 前 70% 再 `_purge_boundary_dates(horizon=1)`）；验证段数字不进入任何 prompt；种子选择也只用训练段读数。终评用生产口径（闸②全样本、闸④验证段增量、闸⑤验证段）。
- **单变量**：两臂模型档位（`route_proposal_call("deep").primary`）、合同、轮数、变体数、修复策略完全一致；唯一差异 = 处理组有体检单/轮间读数。
- **预登记门禁**：`--prereg` 文件必须存在且含 7 个门禁字段（主指标 / MDE / 决策阈值 / 样本量依据 / 停止规则 / 成本分型 / 泄漏控制），`决策阈值` 必须含「依据/换算」字样；不满足直接退出码 2、不跑批。
- **预算**：调用 ≤ 200 次、prompt+输出字符 ≤ 320 万（≈200 万 token 上界）、墙钟 ≤ 4 小时；超限写 `abort.json` 并停跑。
- **运行窗口**：避开交易日 09:00–21:00 的分析/作业窗口（与日批、池分析、日报共享 provider 额度）；正式跑建议 21:30 后或周末。启动前只读检查 `GET /api/sessions` 与 `GET /api/v1/ops/jobs` 零 running；不重启任何服务。
- **提交纪律**：本计划不自动 `git commit` / `git push`（未获授权）；工作树只新增文件，不改 `src/`、不改 `prompts/`、不改 `openspec/specs/`。
- **范围**：本计划只做试点（实验，无生产行为变更，按 eval SOP 走预登记，不立 OpenSpec delta）。产品化（新增「改进工位」进月批）与轨道 C（FSA/多样性反馈进生产提示词）各自另立计划与 delta，见文末「后续」。

---

## 文件结构

| 文件 | 职责 | 状态 |
|---|---|---|
| `evals/ablation/preregister/2026-12-07-targeted-refinement-pilot.md` | 预登记：判据/口径/停止规则冻结（跑批门禁读它） | 新建 |
| `scripts/factor_refinement_pilot.py` | 实验脚本：预登记门禁、输入副本、面板/池、种子选择、体检单、提示词、两臂回路、沙箱评测、汇总、CLI | 新建（唯一实现文件） |
| `tests/evals/test_factor_refinement_pilot.py` | 单测：纯函数 + 合成面板 + stub 客户端（零网络、零生产库） | 新建 |
| `reports/evals/2026-12-07-targeted-refinement/` | 运行产物（gitignored）：`prereg.md`、`run_meta.json`、`pool_snapshot.json`、`seeds.json`、`calls.jsonl`、`variants.jsonl`、`gate_results.jsonl`、`summary.json`、`summary.md` | 运行生成 |
| `tests/validation/2026-12-XX-targeted-refinement-audit.md` | 全部过闸变体逐条人工终裁表（运行后写） | 运行后新建 |
| `docs/evals/2026-12-XX-定向改进试点读数.md` | 读数报告（人话首句 + 分桶表；运行后写） | 运行后新建 |

`scripts/factor_refinement_pilot.py` 内部结构（单文件、按节组织；不改其他 src 文件）：

```
§0 常量与预登记门禁      §1 输入副本（backup）
§2 面板/远期收益/池快照   §3 种子扫描与冻结
§4 训练段体检单          §5 提示词（处理/对照/轮间历史）
§6 客户端（gateway 薄包）  §7 两臂回路（调用/修复/断点续跑）
§8 沙箱评测（五道闸）     §9 汇总与判据
§10 CLI
```

---

### Task 1: 预登记文档 + 门禁校验

**Files:**
- Create: `evals/ablation/preregister/2026-12-07-targeted-refinement-pilot.md`
- Create: `scripts/factor_refinement_pilot.py`（§0 常量与 `parse_preregister` / `check_preregister`）
- Test: `tests/evals/test_factor_refinement_pilot.py`

**Interfaces:**
- Consumes: 无（独立）。
- Produces: `PREREG_REQUIRED: tuple[str, ...]`；`parse_preregister(text: str) -> dict[str, str]`；`check_preregister(path: Path) -> tuple[dict[str, str], str]`（返回字段表与 sha256；无效抛 `SystemExit`）。

- [ ] **Step 1: 写失败测试**

```python
# tests/evals/test_factor_refinement_pilot.py
from __future__ import annotations

import importlib.util
import json
import re
import sqlite3
from pathlib import Path

import pytest

_SCRIPT = Path(__file__).parents[2] / "scripts" / "factor_refinement_pilot.py"
_PREREG = (
    Path(__file__).parents[2]
    / "evals/ablation/preregister/2026-12-07-targeted-refinement-pilot.md"
)


def _load():
    spec = importlib.util.spec_from_file_location("factor_refinement_pilot", _SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_prereg_accepts_real_file() -> None:
    mod = _load()
    fields, digest = mod.check_preregister(_PREREG)
    for key in mod.PREREG_REQUIRED:
        assert fields[key].strip()
    assert len(digest) == 64


def test_prereg_rejects_missing_field(tmp_path: Path) -> None:
    mod = _load()
    text = _PREREG.read_text(encoding="utf-8").replace(
        "- 泄漏控制:", "- 【删去】泄漏控制:"
    )
    target = tmp_path / "prereg.md"
    target.write_text(text, encoding="utf-8")
    with pytest.raises(SystemExit):
        mod.check_preregister(target)


def test_prereg_rejects_bare_threshold(tmp_path: Path) -> None:
    mod = _load()
    text = _PREREG.read_text(encoding="utf-8")
    lines = [
        "- 决策阈值: 5" if line.startswith("- 决策阈值:") else line
        for line in text.splitlines()
    ]
    target = tmp_path / "prereg.md"
    target.write_text("\n".join(lines), encoding="utf-8")
    with pytest.raises(SystemExit):
        mod.check_preregister(target)
```

- [ ] **Step 2: 运行确认失败**

Run: `uv run pytest tests/evals/test_factor_refinement_pilot.py -v`
Expected: FAIL（`FileNotFoundError`：`scripts/factor_refinement_pilot.py` 不存在）

- [ ] **Step 3: 写预登记文件**（逐字，日期/判据已冻结）

```markdown
# 定向改进双臂试点预登记（targeted-refinement-pilot）

> 关联研究笔记：`docs/superpowers/research/2026-12-06-alpha-jungle-mcts-feasibility-research.md` §5。
> 本文件先于跑批冻结；跑批脚本启动时校验（缺字段/裸阈值 → 拒绝跑批）并把 sha256 记入 run_meta。

## 0. 门禁字段（机器可读）

- 主指标: 两臂各自「至少 1 个变体通过全部五道闸」的种子数（每臂 30 个种子；推断单元 = 种子，同一因子的变体不按独立处理）；判定量 = 处理组种子数 − 对照组种子数
- MDE: 30 种子/臂；在对照组 0/30 基线下，处理组 5/30 的 Fisher 单侧精确检验 p≈0.026，4/30 时 p≈0.056；故最小可判定效应取 5 个种子（16.7pp）
- 决策阈值: 处理组过闸种子 ≥5 且比对照组多 ≥4 → 值得产品化；差 ≤2 → 不做；其余 → 扩样再判。依据：5 vs 0 的 Fisher 单侧 p≈0.026（C(30,5)/C(60,5)=0.0261），4 vs 0 的 p≈0.056 不达 0.05，故阈值取 5
- 样本量依据: 种子 = 拒绝池中「当前面板训练段 |ICIR| ∈ [0.22,0.30) 且全链评估今日仍失败」的因子，按 |ICIR| 降序取 30 条（不足时下限放宽到 0.18 并在报告披露）；每种子每臂 2 轮 × 3 变体 = 6 个变体，共 360 个变体
- 停止规则: ① 本预登记缺失/无效 → 不跑批；② LLM 调用最终失败率（含修复后仍失败）>20% → 停跑，修管道后原参数重跑一次并披露；③ 调用 >200 次或 prompt+输出字符 >320 万或墙钟 >4 小时 → 停跑并落 abort.json；④ 干跑未过（任一臂 0 个合法变体 / 评测首拒闸序与生产不一致）→ 不进正式跑；⑤ 正式跑只判一次，不因结果换种子、改轮数或重跑
- 成本分型: 真跑型；约 120 次 LLM 调用（30 种子 × 2 臂 × 2 轮；每条至多 1 次修复重试另计），单次输入约 3.5k、输出约 2k token，合计估 50 万~100 万 token；本地评测 360 变体 × 约 5~13 秒 ≈ 30~80 分钟；判定零 LLM
- 泄漏控制: 体检单与轮间反馈只含训练段（2024-11-14 ~ 2026-04-24，剔除末端 1 日）读数；验证段（2026-04-27 ~ 2026-12-04）数字不进入任何 prompt；种子选择亦只用训练段读数；终评用生产五道闸原口径（闸②全样本、闸④验证段增量、闸⑤验证段）；生产库零写入（只读打开 + backup 到 /tmp 副本）；面板日期、池快照、预登记 sha256 记入 run_meta

## 1. 假设与偏离

假设：把「哪一科弱 + 训练段具体读数」告诉模型，能比同样次数的盲改产生更多过闸因子（论文多样性/定向反馈机制的因果检验）。

与论文的显式偏离：不做 MCTS 树搜索；不做 LightGBM 融合；最弱维取确定性最大缺口（论文按 Softmax 抽样）；每轮 3 个变体对应论文的 3 组参数候选值；模型为容器生产档案（`env:openai/deepseek-v4.1-flash`），两臂同档；不引入换手率与 LLM 过拟合打分两个维度（我方无对应闸门）。

## 2. 两臂定义

处理组：合同 + 种子表达式 + 训练段体检单（IC 均值 / ICIR / 单调性 / 覆盖率 / 与池最大相关及对象 / 最弱一维）+ 轮间历史（含训练段读数）。

对照组：合同 + 种子表达式 + 轮间历史（仅表达式，无任何读数）。

两臂共同：每轮要求输出 3 个变体（`expression` / `hypothesis` / `category` / `change_note`）；DSL 解析或合同失败给 1 次修复机会（附错误原文）；变体与种子结构完全相同（`serialize` 相等）记 `identical_to_seed`，不计入过闸；闸③按单候选批次（K=1，999 次置换，seed 固定）评估，两臂一致，不模拟批量 BH-FDR（生产批量 20~40 条时 K≤100 才满足分辨率守卫）。

## 3. 产物

`reports/evals/2026-12-07-targeted-refinement/` 下：预登记副本、run_meta、池快照、种子表、逐调用记录、逐变体记录、逐变体闸门结果、汇总 JSON/MD。原始产物本地留存不入库。

## 4. 状态

待 owner 批准后执行；干跑不产读数。
```

- [ ] **Step 4: 写最小实现（`scripts/factor_refinement_pilot.py` §0）**

```python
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
import re
import shutil
import sqlite3
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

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

PILOT_DIR = Path("/tmp/factor_refinement_pilot")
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
    args = parser.parse_args(argv)
    fields, digest = check_preregister(Path(args.prereg))
    print(json.dumps({"prereg_sha256": digest, "phase": args.phase}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
```

- [ ] **Step 5: 运行确认通过**

Run: `uv run pytest tests/evals/test_factor_refinement_pilot.py -v && uv run ruff check scripts/factor_refinement_pilot.py tests/evals/test_factor_refinement_pilot.py && uv run ruff format --check scripts/factor_refinement_pilot.py tests/evals/test_factor_refinement_pilot.py`
Expected: 3 passed；ruff 无输出

---

### Task 2: 输入副本 + 面板/池快照 + 种子扫描与冻结

**Files:**
- Modify: `scripts/factor_refinement_pilot.py`（§1 输入副本、§2 面板/池、§3 种子）
- Modify: `tests/evals/test_factor_refinement_pilot.py`

**Interfaces:**
- Consumes: Task 1 的常量与 `--out` 目录约定。
- Produces:
  - `prepare_inputs() -> dict[str, Any]`：`{"snapshot_sha256", "library_sha256", "as_of"}`；副本路径 `PILOT_DIR/"market_snapshot.db"`、`PILOT_DIR/"factor_library.db"`。
  - `@dataclass Ctx`：字段 `panel`、`fwd`、`pool: list[dict]`、`pool_train_ic: dict[int, pd.Series]`、`train_dates`、`val_dates`、`lib: Path`。
  - `build_ctx() -> Ctx`。
  - `pick_band_seeds(candidates: list[dict], *, low: float, high: float, count: int) -> list[dict]`（纯函数，供测试）。
  - `scan_seed_candidates(ctx: Ctx, *, low: float, high: float) -> list[dict]`。
  - `freeze_seeds(ctx: Ctx, candidates: list[dict], *, count: int) -> list[dict]`（含全链基线；写 `seeds.json`）。
  - `evaluate_expression(expression: str, *, ctx: Ctx, pool_cache: Any) -> dict`（§8 的雏形，Task 6 扩展为完整闸门表；本任务先实现闸①+闸②+首拒闸）。

- [ ] **Step 1: 写失败测试**

```python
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


def test_prepare_inputs_uses_readonly_backup(tmp_path: Path) -> None:
    mod = _load()
    src = tmp_path / "src.db"
    conn = sqlite3.connect(src)
    conn.execute("CREATE TABLE t (v INTEGER)")
    conn.execute("INSERT INTO t VALUES (1)")
    conn.commit()
    conn.close()
    mod.SNAPSHOT_SRC = src  # 测试替换源
    mod.LIBRARY_SRC = src
    mod.PILOT_DIR = tmp_path / "pilot"
    meta = mod.prepare_inputs()
    assert meta["snapshot_sha256"] == meta["library_sha256"]
    copy = tmp_path / "pilot" / "market_snapshot.db"
    assert sqlite3.connect(copy).execute("SELECT v FROM t").fetchone()[0] == 1
```

- [ ] **Step 2: 运行确认失败**

Run: `uv run pytest tests/evals/test_factor_refinement_pilot.py -v -k "band or inputs"`
Expected: FAIL（`AttributeError: module has no attribute 'pick_band_seeds'`）

- [ ] **Step 3: 写实现（§1–§3）**

```python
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
    from finance_agent.factors.eval_engine import forward_returns, rank_ic_series
    from finance_agent.factors.library import list_active_factors
    from finance_agent.factors.monthly import _panel_from_snapshot
    from finance_agent.factors.validate import (
        _purge_boundary_dates,
        train_validation_split,
    )
    from finance_agent.factors.dsl import parse
    from finance_agent.factors.eval_engine import evaluate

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
        pool_train_ic[int(row["id"])] = rank_ic_series(
            frame.loc[train], fwd.loc[train]
        )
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
    from finance_agent.factors.validate import _ic_stats, check_computability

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


def freeze_seeds(
    ctx: Ctx, candidates: list[dict[str, Any]], *, count: int
) -> list[dict[str, Any]]:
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
```

- [ ] **Step 4: 运行确认通过**

Run: `uv run pytest tests/evals/test_factor_refinement_pilot.py -v -k "band or inputs"`
Expected: 2 passed

- [ ] **Step 5: 补种子 CLI 与产物（在 `main()` 的 `seeds` 分支接通）**

```python
def run_seeds_phase(out: Path, prereg: Path, *, refresh_inputs: bool = False) -> None:
    fields, digest = check_preregister(prereg)
    meta = prepare_inputs(refresh=refresh_inputs)
    ctx = build_ctx()
    scanned = scan_seed_candidates(ctx)
    band_low = SEED_BAND_LOW
    candidates = pick_band_seeds(
        scanned, low=band_low, high=SEED_BAND_HIGH, count=len(scanned)
    )
    if len(candidates) < SEED_COUNT:
        band_low = SEED_BAND_FALLBACK_LOW
        candidates = pick_band_seeds(
            scanned, low=band_low, high=SEED_BAND_HIGH, count=len(scanned)
        )
    seeds = freeze_seeds(ctx, candidates, count=SEED_COUNT)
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
```

并在 `main()` 里把 `seeds` 分支接到 `run_seeds_phase(Path(args.out), Path(args.prereg), refresh_inputs=args.refresh_inputs)`（`--refresh-inputs` 见 Task 7）。

> 说明：`evaluate_expression` 在 Task 6 才实现完整闸门表；本任务先返回 `{"parse_ok", "gates", "first_fail", "all_passed"}`，其中闸①（coverage）+ 闸②（ICIR）+ 闸②单调性已接生产函数，闸③④⑤在 Task 6 补齐。为避免返工，本任务可直接按 Task 6 的最终形态实现该函数，Task 6 只补测试。

- [ ] **Step 6: 运行 seeds 阶段（真数据、只读）**

Run: `docker compose exec -T backend python scripts/factor_refinement_pilot.py seeds --out /app/reports/evals/2026-12-07-targeted-refinement --prereg /app/reports/evals/2026-12-07-targeted-refinement/prereg.md`
（先在宿主执行 `cp evals/ablation/preregister/2026-12-07-targeted-refinement-pilot.md reports/evals/2026-12-07-targeted-refinement/prereg.md` 并 `mkdir -p`）
Expected: 打印 `{"phase": "seeds", "seeds": 30, "band": [0.22, 0.3], "first_fail": {...}}`；`seeds.json` 中 30 条且 `baseline_first_fail` 非空

---

### Task 3: 训练段体检单（scorecard）与最弱维

**Files:**
- Modify: `scripts/factor_refinement_pilot.py`（§4）
- Modify: `tests/evals/test_factor_refinement_pilot.py`

**Interfaces:**
- Consumes: `Ctx`（`panel` / `fwd` / `train_dates` / `pool_train_ic` / `pool`）。
- Produces:
  - `compute_deficits(*, icir: float, spearman: float, ic_mean: float, max_corr: float | None) -> dict[str, float]`（纯函数）。
  - `weakest_of(deficits: dict[str, float]) -> str`。
  - `compute_scorecard(expression: str, *, ctx: Ctx) -> dict[str, Any]`：键 `ic_mean_train`、`icir_train`、`n_train`、`monotonicity_train`、`missing_rate`、`max_pool_corr_train`、`nearest_pool_id`、`nearest_pool_expression`、`deficits`、`weakest`。

- [ ] **Step 1: 写失败测试**

先把合成面板 helper 加到测试文件（顶部 import 区补 `import numpy as np` 与 `import pandas as pd`；helper 放在 `_load()` 之后）：

```python
def _synthetic_ctx(*, val_noise: bool = False, n_days: int = 80, n_stocks: int = 40):
    """40 只 × 80 个交易日的合成面板（训练 56 / 验证 24）；val_noise 只改验证段远期收益。"""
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
        fwd.iloc[int(n_days * 0.7) :] = 0.0
    train, val = train_validation_split(dates)
    return mod.Ctx(
        panel=panel,
        fwd=fwd,
        pool=[],
        pool_train_ic={},
        train_dates=_purge_boundary_dates(train),
        val_dates=val,
        lib=Path("/tmp/nonexistent.db"),
    )


def _synthetic_library(path: Path) -> Path:
    from finance_agent.factors.library import init_library

    init_library(path)
    return path


def test_compute_deficits_and_weakest() -> None:
    mod = _load()
    strong = mod.compute_deficits(icir=0.29, spearman=0.9, ic_mean=-0.03, max_corr=0.3)
    assert strong["icir"] > 0 and strong["monotonicity"] == 0 and strong["redundancy"] == 0
    assert mod.weakest_of(strong) == "icir"

    weak_mono = mod.compute_deficits(icir=0.29, spearman=0.2, ic_mean=-0.03, max_corr=0.3)
    assert mod.weakest_of(weak_mono) == "monotonicity"

    redundant = mod.compute_deficits(icir=0.28, spearman=0.9, ic_mean=-0.03, max_corr=0.85)
    assert mod.weakest_of(redundant) == "redundancy"

    sign_broken = mod.compute_deficits(icir=0.28, spearman=-0.9, ic_mean=-0.03, max_corr=0.3)
    assert sign_broken["monotonicity"] == 1.0  # 与 IC 反号 = 单调性作废


def test_scorecard_ignores_validation_numbers() -> None:
    mod = _load()
    clean = _synthetic_ctx()
    noisy = _synthetic_ctx(val_noise=True)  # 验证段远期收益整体改掉
    expression = "sub(div(volume, ts_mean(volume, 20)), 1)"
    assert mod.compute_scorecard(expression, ctx=clean) == mod.compute_scorecard(
        expression, ctx=noisy
    )
```

（`test_compute_deficits_and_weakest` 与 `test_scorecard_ignores_validation_numbers` 共用上面的 helper；`_synthetic_library` 供 Task 6 使用。）

- [ ] **Step 2: 运行确认失败**

Run: `uv run pytest tests/evals/test_factor_refinement_pilot.py -v -k "deficit or scorecard"`
Expected: FAIL（`AttributeError: compute_deficits`）

- [ ] **Step 3: 写实现（§4）**

```python
# ── §4 训练段体检单 ──────────────────────────────────────────────────────
def compute_deficits(
    *, icir: float, spearman: float, ic_mean: float, max_corr: float | None
) -> dict[str, float]:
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
        mono_deficit = max(
            0.0, MIN_DECILE_MONOTONICITY - abs(spearman)
        ) / MIN_DECILE_MONOTONICITY
    red_deficit = (
        0.0
        if max_corr is None
        else max(0.0, (abs(max_corr) - MAX_IC_CORRELATION) / MAX_IC_CORRELATION)
    )
    return {"icir": icir_deficit, "monotonicity": mono_deficit, "redundancy": red_deficit}


def weakest_of(deficits: dict[str, float]) -> str:
    return max(deficits, key=lambda key: deficits[key])


def compute_scorecard(expression: str, *, ctx: Ctx) -> dict[str, Any]:
    from finance_agent.factors.dsl import parse
    from finance_agent.factors.eval_engine import evaluate, rank_ic_series
    from finance_agent.factors.validate import (
        _aligned_pearson,
        _ic_stats,
        check_computability,
        check_monotonicity,
    )

    node = parse(expression)
    values = evaluate(node, ctx.panel)
    coverage = check_computability(values, data_mask=ctx.panel.rows_present)
    ic = rank_ic_series(values.loc[ctx.train_dates], ctx.fwd.loc[ctx.train_dates])
    mean, _, icir, n = _ic_stats(ic)
    mono = check_monotonicity(
        values.loc[ctx.train_dates], ctx.fwd.loc[ctx.train_dates], ic
    )
    spearman = float(mono.detail.get("spearman", math.nan))
    best_corr: float | None = None
    best_id: int | None = None
    for pool_id, pool_ic in ctx.pool_train_ic.items():
        corr = _aligned_pearson(ic, pool_ic)
        if corr is not None and (best_corr is None or abs(corr) > abs(best_corr)):
            best_corr, best_id = float(corr), int(pool_id)
    deficits = compute_deficits(
        icir=icir, spearman=spearman, ic_mean=mean, max_corr=best_corr
    )
    pool_expr = next(
        (row["expression"] for row in ctx.pool if int(row["id"]) == best_id), None
    )
    return {
        "ic_mean_train": round(float(mean), 6),
        "icir_train": round(float(icir), 6),
        "n_train": int(n),
        "monotonicity_train": None if math.isnan(spearman) else round(spearman, 6),
        "missing_rate": round(float(coverage.detail.get("missing_rate", math.nan)), 6),
        "max_pool_corr_train": None if best_corr is None else round(best_corr, 6),
        "nearest_pool_id": best_id,
        "nearest_pool_expression": pool_expr,
        "deficits": {key: round(value, 6) for key, value in deficits.items()},
        "weakest": weakest_of(deficits),
    }
```

- [ ] **Step 4: 运行确认通过**

Run: `uv run pytest tests/evals/test_factor_refinement_pilot.py -v -k "deficit or scorecard"`
Expected: 2 passed

---

### Task 4: 提示词（两臂）与 gateway 客户端

**Files:**
- Modify: `scripts/factor_refinement_pilot.py`（§5 提示词、§6 客户端）
- Modify: `tests/evals/test_factor_refinement_pilot.py`

**Interfaces:**
- Consumes: `compute_scorecard` 的返回结构；`route_proposal_call` / `complete_text` / `extract_json`。
- Produces:
  - `build_prompt(arm: str, seed: dict, round_no: int, history: list[dict], *, scorecard: dict | None) -> str`。
  - `@dataclass GatewayRefinementClient`：`complete_json(prompt: str, *, metadata: dict) -> tuple[dict, dict]`；属性 `profile` 暴露 `name/model/base_url`。

- [ ] **Step 1: 写失败测试**

```python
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
    treatment = mod.build_prompt(
        "treatment", seed, 1, [], scorecard=scorecard
    )
    control = mod.build_prompt("control", seed, 1, [], scorecard=None)
    assert "体检单" in treatment
    assert "-0.270" in treatment  # 训练段 ICIR 读数只在处理组出现
    assert "单调性" in treatment  # 最弱一维标签
    assert "体检单" not in control and "-0.270" not in control
    assert seed["expression"] in treatment and seed["expression"] in control
    assert '"variants"' in treatment and '"variants"' in control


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
```

- [ ] **Step 2: 运行确认失败**

Run: `uv run pytest tests/evals/test_factor_refinement_pilot.py -v -k "prompt"`
Expected: FAIL（`AttributeError: build_prompt`）

- [ ] **Step 3: 写实现（§5–§6）**

```python
# ── §5 提示词 ────────────────────────────────────────────────────────────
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
    mono = scorecard["monotonicity_train"]
    corr = scorecard["max_pool_corr_train"]
    return f"""# 体检单（只用训练段最近 {scorecard['n_train']} 个交易日；验证段数字不提供）
- 预测力：IC 均值 {scorecard['ic_mean_train']:+.4f}，ICIR {scorecard['icir_train']:+.3f}（准入线 |ICIR| ≥ 0.30）
- 分层单调性：Spearman {mono if mono is None else f'{mono:+.3f}'}（线 |ρ| ≥ 0.60 且与 IC 同号）
- 与在册因子最大相关：{corr if corr is None else f'{corr:+.3f}'}（对象 #{scorecard['nearest_pool_id']} {scorecard['nearest_pool_expression']}；线 0.70）
- 覆盖率：缺失率 {scorecard['missing_rate']:.4f}（线 0.20）
- 最弱一维：{_WEAKEST_LABEL[scorecard['weakest']]}（缺口 {scorecard['deficits'][scorecard['weakest']]:.3f}）"""


def _format_history(history: list[dict[str, Any]], *, with_numbers: bool) -> str:
    lines = ["# 上一轮你提交的版本"]
    for entry in history:
        for variant in entry["variants"]:
            line = f"- {variant['expression']}"
            if with_numbers and variant.get("train_scorecard"):
                card = variant["train_scorecard"]
                line += f"（训练段 ICIR {card['icir_train']:+.3f}，单调性 {card['monotonicity_train']}）"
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
    parts = [_PROMPT_HEADER, _PROMPT_CONTRACT, f"# 种子因子\n{seed['expression']}"]
    if arm == "treatment" and scorecard is not None:
        parts.append(_format_scorecard(scorecard))
    if history:
        parts.append(_format_history(history, with_numbers=(arm == "treatment")))
    parts.append(_PROMPT_INSTRUCTION.format(variants=variants))
    return "\n\n".join(parts)


# ── §6 客户端（gateway 薄包）──────────────────────────────────────────────
class PayloadError(ValueError):
    def __init__(self, message: str, raw_text: str) -> None:
        super().__init__(message)
        self.raw_text = raw_text


@dataclass
class GatewayRefinementClient:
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
```

- [ ] **Step 4: 运行确认通过**

Run: `uv run pytest tests/evals/test_factor_refinement_pilot.py -v -k "prompt"`
Expected: 2 passed

---

### Task 5: 两臂回路（调用 / 修复 / 变体校验 / 断点续跑）

**Files:**
- Modify: `scripts/factor_refinement_pilot.py`（§7）
- Modify: `tests/evals/test_factor_refinement_pilot.py`

**Interfaces:**
- Consumes: `build_prompt`、`compute_scorecard`、客户端协议（`complete_json`）。
- Produces:
  - `validate_variants(payload: dict, *, seed_expression: str) -> tuple[list[dict], list[str]]`（`(合法变体, 错误列表)`；合法变体含 `identical_to_seed`）。
  - `call_with_repair(client, prompt, *, metadata, max_repairs) -> tuple[list[dict], list[dict], list[dict]]`（合法变体 / 调用记录 / 错误）。
  - `completed_keys(path: Path) -> set[str]`（从 `calls.jsonl` 读 `key`）。
  - `run_single(arm, seed, round_no, ctx, client, out, *, rounds, variants, resume_keys) -> dict`：一次调用（含修复），追加写 `calls.jsonl` / `variants.jsonl`；`arm:seed_id:round` 已完成则跳过。
  - `run_all(seeds, ctx, client, out, *, rounds, variants) -> dict`：seed → round → arm 交错循环，预算检查（调用/字符/墙钟）与 `abort.json`。

- [ ] **Step 1: 写失败测试**

```python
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
    good = {"variants": [{"expression": "div(close, ref(close, 3))", "hypothesis": "h" * 30, "category": "价量"}]}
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
```

- [ ] **Step 2: 运行确认失败**

Run: `uv run pytest tests/evals/test_factor_refinement_pilot.py -v -k "repair or variants or resume"`
Expected: FAIL（`AttributeError: validate_variants`）

- [ ] **Step 3: 写实现（§7）**

```python
# ── §7 两臂回路 ──────────────────────────────────────────────────────────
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
    calls: list[dict[str, Any]] = []
    variants: list[dict[str, Any]] = []
    errors: list[str] = []
    current = prompt
    for attempt in range(max_repairs + 1):
        started = time.time()
        try:
            payload, meta = client.complete_json(current, metadata=metadata)
            parsed_ok = True
            attempt_errors: list[str] = []
            attempt_variants, attempt_errors = validate_variants(
                payload, seed_expression=seed_expression
            )
        except (PayloadError, ValueError) as exc:
            payload, meta = {}, {}
            parsed_ok = False
            attempt_variants, attempt_errors = [], [f"{type(exc).__name__}: {exc}"]
        calls.append(
            {
                "attempt": attempt,
                "prompt_sha256": hashlib.sha256(current.encode("utf-8")).hexdigest(),
                "prompt": current,
                "raw": payload,
                "parsed_ok": parsed_ok,
                "errors": attempt_errors,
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
        current = (
            prompt
            + "\n\n上一次输出未通过校验：\n- "
            + "\n- ".join(attempt_errors)
            + '\n请只输出 JSON，并修正上述问题。'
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
    scorecard = (
        compute_scorecard(seed["expression"], ctx=ctx) if arm == "treatment" else None
    )
    prompt = build_prompt(
        arm, seed, round_no, history, scorecard=scorecard, variants=variants
    )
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
                    {
                        **call,
                        "key": key,
                        "arm": arm,
                        "seed_id": seed["factor_id"],
                        "round": round_no,
                    },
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
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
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
) -> dict[str, Any]:
    """seed → round → arm 交错：两臂在同一时间窗内相邻调用（控制 provider 漂移）。"""
    out.mkdir(parents=True, exist_ok=True)
    resume = completed_keys(out / "calls.jsonl")
    calls_done = len(resume)
    chars_done = 0
    started = time.time()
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


def _write_abort(
    out: Path, reason: str, calls: int, chars: int
) -> dict[str, Any]:
    payload = {
        "reason": reason,
        "calls": calls,
        "chars": chars,
        "ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
    }
    (out / "abort.json").write_text(
        json.dumps(payload, ensure_ascii=False), encoding="utf-8"
    )
    return {"calls": calls, "chars": chars, "aborted": reason}


def _load_history(
    variants_path: Path, arm: str, seed_id: int, until_round: int
) -> list[dict[str, Any]]:
    rounds: dict[int, list[dict[str, Any]]] = {}
    if variants_path.is_file():
        for line in variants_path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            record = json.loads(line)
            if (
                record.get("arm") == arm
                and int(record.get("seed_id", -1)) == seed_id
                and int(record.get("round", 0)) < until_round
            ):
                rounds.setdefault(int(record["round"]), []).append(record)
    return [
        {"round": round_no, "variants": rounds[round_no]}
        for round_no in sorted(rounds)
    ]
```

> 注意：预算（调用数 / 字符 / 墙钟）由 `run_all` 统一检查并写 `abort.json`；`variants` 参数经 CLI → `run_all` → `run_single` → `build_prompt` 逐层传入，干跑用 `--variants 1`。`resume_keys` 在 `run_all` 启动时读一次，`run_single` 按 `arm:seed:round` 跳过已完成项；`_load_history` 从 `variants.jsonl` 重建前几轮（断点续跑时第 2 轮仍能看到第 1 轮）。

- [ ] **Step 4: 运行确认通过**

Run: `uv run pytest tests/evals/test_factor_refinement_pilot.py -v -k "repair or variants or resume"`
Expected: 3 passed

---

### Task 6: 沙箱评测（五道闸，零写入）

**Files:**
- Modify: `scripts/factor_refinement_pilot.py`（§8）
- Modify: `tests/evals/test_factor_refinement_pilot.py`

**Interfaces:**
- Consumes: `Ctx`（panel/fwd/pool/lib）；`dsl.parse/serialize`；`validate` 的 `_dedup_gate`、`_panel_precheck`、`check_computability`、`check_single_factor`、`check_monotonicity`、`check_significance`、`check_pool_increment`、`check_out_of_sample`。
- Produces:
  - `GATE_ORDER: tuple[str, ...]`。
  - `evaluate_expression(expression: str, *, ctx: Ctx, pool_cache: Any) -> dict`：`{"parse_ok", "gates": {name: {"passed", "reason", "detail_subset"}}, "first_fail", "all_passed"}`。
  - `run_evaluate_phase(out: Path) -> dict`：读 `variants.jsonl` → 写 `gate_results.jsonl`。
  - `source_guard()`：源码守卫（`admit_candidates(` 等调用不存在）。

- [ ] **Step 1: 写失败测试**

```python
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
    text = _SCRIPT.read_text(encoding="utf-8")
    assert not re.search(r"\b(admit_candidates|_persist_rejection|record_rejected_factor)\s*\(", text)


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
```

- [ ] **Step 2: 运行确认失败**

Run: `uv run pytest tests/evals/test_factor_refinement_pilot.py -v -k "gate_order or persists or all_gates"`
Expected: FAIL（`AttributeError: GATE_ORDER`）

- [ ] **Step 3: 写实现（§8）**

```python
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
    detail = result.detail or {}
    return {
        "passed": bool(result.passed),
        "reason": None if result.reason is None else str(result.reason),
        "detail": {
            key: (round(value, 6) if isinstance(value, float) else value)
            for key, value in detail.items()
            if key in _DETAIL_KEEP
        },
    }


def evaluate_expression(
    expression: str, *, ctx: Ctx, pool_cache: Any
) -> dict[str, Any]:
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
    values = evaluate(node, ctx.panel)
    ic = rank_ic_series(values, ctx.fwd)
    gates: dict[str, Any] = {}
    gates["g0_dedup"] = _gate_record(_dedup_gate(ast_json, db_path=ctx.lib))
    precheck = _panel_precheck(node, ctx.panel)
    gates["g1_field_precheck"] = {
        "passed": precheck is None,
        "reason": None if precheck is None else str(precheck.reason),
        "detail": {},
    }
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
    first_fail = next(
        (name for name in GATE_ORDER if not gates[name]["passed"]), None
    )
    return {
        "parse_ok": True,
        "gates": gates,
        "first_fail": first_fail,
        "all_passed": first_fail is None,
    }


def run_evaluate_phase(out: Path) -> dict[str, Any]:
    from finance_agent.factors.validate import _PoolEvalCache

    ctx = build_ctx()
    cache = _PoolEvalCache()
    variants = [
        json.loads(line)
        for line in (out / "variants.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    results: list[dict[str, Any]] = []
    for variant in variants:
        outcome = evaluate_expression(
            variant["expression"], ctx=ctx, pool_cache=cache
        )
        results.append({**outcome, **{
            k: variant[k] for k in ("key", "arm", "seed_id", "round", "index", "expression")
        }, "identical_to_seed": bool(variant.get("identical_to_seed"))})
    with (out / "gate_results.jsonl").open("w", encoding="utf-8") as handle:
        for record in results:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
    return {"variants": len(results), "passed": sum(r["all_passed"] for r in results)}
```

- [ ] **Step 4: 运行确认通过**

Run: `uv run pytest tests/evals/test_factor_refinement_pilot.py -v -k "gate_order or persists or all_gates"`
Expected: 3 passed

---

### Task 7: 汇总、判据与 CLI 接通

**Files:**
- Modify: `scripts/factor_refinement_pilot.py`（§9 汇总、§10 CLI）
- Modify: `tests/evals/test_factor_refinement_pilot.py`

**Interfaces:**
- Consumes: `gate_results.jsonl`、`calls.jsonl`、`seeds.json`。
- Produces:
  - `fisher_one_sided(treatment: int, control: int, n_per_arm: int) -> float`。
  - `summarize(out: Path) -> dict[str, Any]`：两臂 `variants / passed_variants / passed_seeds / first_fail`、`criterion`（`值得产品化` / `不做` / `扩样再判`）、`fisher_p`、`calls`、`chars`、`abort`。
  - `write_summary(out: Path, summary: dict) -> None`（`summary.json` + `summary.md`，`summary.md` 首句人话）。

- [ ] **Step 1: 写失败测试**

```python
def test_fisher_and_criterion() -> None:
    mod = _load()
    assert mod.fisher_one_sided(5, 0, 30) == pytest.approx(0.0261, abs=5e-3)
    assert mod.criterion(5, 0) == "值得产品化"
    assert mod.criterion(4, 0) == "扩样再判"
    assert mod.criterion(6, 3) == "扩样再判"  # 差 3：不够 4，也不是 ≤2
    assert mod.criterion(3, 1) == "不做"
    assert mod.criterion(6, 5) == "不做"
```

- [ ] **Step 2: 运行确认失败**

Run: `uv run pytest tests/evals/test_factor_refinement_pilot.py -v -k "fisher"`
Expected: FAIL（`AttributeError: fisher_one_sided`）

- [ ] **Step 3: 写实现（§9–§10）**

```python
# ── §9 汇总与判据 ────────────────────────────────────────────────────────
def fisher_one_sided(treatment: int, control: int, n_per_arm: int) -> float:
    total = treatment + control
    denominator = math.comb(2 * n_per_arm, total)
    upper = min(n_per_arm, total)
    numerator = sum(
        math.comb(n_per_arm, k) * math.comb(n_per_arm, total - k)
        for k in range(treatment, upper + 1)
    )
    return numerator / denominator


def criterion(treatment: int, control: int) -> str:
    if treatment >= 5 and treatment - control >= 4:
        return "值得产品化"
    if treatment - control <= 2:
        return "不做"
    return "扩样再判"


def summarize(out: Path) -> dict[str, Any]:
    gate_results = [
        json.loads(line)
        for line in (out / "gate_results.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    calls = [
        json.loads(line)
        for line in (out / "calls.jsonl").read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    seeds_meta = json.loads((out / "seeds.json").read_text(encoding="utf-8"))
    seeds = seeds_meta["seeds"]
    per_arm: dict[str, Any] = {}
    for arm in ("treatment", "control"):
        rows = [r for r in gate_results if r["arm"] == arm]
        counted = [r for r in rows if not r["identical_to_seed"] and r["parse_ok"]]
        passed = [r for r in counted if r["all_passed"]]
        first_fail: dict[str, int] = {}
        for row in counted:
            first_fail[str(row["first_fail"])] = first_fail.get(str(row["first_fail"]), 0) + 1
        per_arm[arm] = {
            "variants": len(counted),
            "passed_variants": len(passed),
            "passed_seeds": sorted({int(r["seed_id"]) for r in passed}),
            "passed_seed_count": len({int(r["seed_id"]) for r in passed}),
            "first_fail": first_fail,
        }
    chars = sum(len(str(call.get("prompt") or "")) + len(json.dumps(call.get("raw") or {}, ensure_ascii=False)) for call in calls)
    abort = {
        "calls_exceeded": len(calls) > BUDGET_CALLS,
        "chars_exceeded": chars > BUDGET_CHARS,
    }
    treatment = per_arm["treatment"]["passed_seed_count"]
    control = per_arm["control"]["passed_seed_count"]
    return {
        "pilot": "targeted-refinement/v1",
        "seeds": len(seeds),
        "per_arm": per_arm,
        "criterion": criterion(treatment, control),
        "fisher_p": round(fisher_one_sided(treatment, control, max(len(seeds), 1)), 6),
        "calls": len(calls),
        "chars": chars,
        "abort": abort,
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
    }


def write_summary(out: Path, summary: dict[str, Any]) -> None:
    (out / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    treat = summary["per_arm"]["treatment"]
    control = summary["per_arm"]["control"]
    lines = [
        "# 定向改进试点读数",
        "",
        (
            f"一句话：处理组 {treat['passed_seed_count']}/{summary['seeds']} 个种子过闸、"
            f"对照组 {control['passed_seed_count']}/{summary['seeds']} 个；预登记判定 = "
            f"{summary['criterion']}（Fisher 单侧 p={summary['fisher_p']}）。"
        ),
        "",
        "| 臂 | 计分变体 | 过闸变体 | 过闸种子数 | 首拒闸分布 |",
        "|---|---|---|---|---|",
        f"| 处理 | {treat['variants']} | {treat['passed_variants']} | {treat['passed_seed_count']} | {treat['first_fail']} |",
        f"| 对照 | {control['variants']} | {control['passed_variants']} | {control['passed_seed_count']} | {control['first_fail']} |",
        "",
        f"调用 {summary['calls']} 次，prompt+输出字符 {summary['chars']}；预算告警 {summary['abort']}。",
    ]
    (out / "summary.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


# ── §10 CLI（把 phases 接到实现）─────────────────────────────────────────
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
    seeds_meta = json.loads(seeds_path.read_text(encoding="utf-8"))
    meta = prepare_inputs(refresh=refresh_inputs)
    frozen = seeds_meta.get("inputs") or {}
    for key in ("snapshot_sha256", "library_sha256"):
        if frozen.get(key) and frozen[key] != meta[key]:
            raise SystemExit(
                f"输入副本与 seeds 冻结时不一致（{key}）：请 --refresh-inputs 重跑 seeds"
            )
    ctx = build_ctx()
    seeds = seeds_meta["seeds"]
    if seeds_limit:
        seeds = seeds[:seeds_limit]
    run_dir = out / "dry" if phase == "dry" else out
    client = GatewayRefinementClient()
    outcome = run_all(seeds, ctx, client, run_dir, rounds=rounds, variants=variants)
    run_meta = {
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
    (run_dir / "run_meta.json").write_text(
        json.dumps(run_meta, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(json.dumps({"phase": phase, **outcome, "seeds": len(seeds)}, ensure_ascii=False))


def main_dispatch(args: argparse.Namespace, fields: dict[str, str], digest: str) -> int:
    out = Path(args.out)
    if args.phase == "seeds":
        run_seeds_phase(
            out, Path(args.prereg), refresh_inputs=args.refresh_inputs
        )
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
        print(json.dumps(run_evaluate_phase(out), ensure_ascii=False))
    elif args.phase == "summary":
        write_summary(out, summarize(out))
        print(json.dumps({"phase": "summary", "out": str(out)}, ensure_ascii=False))
    return 0
```

`main()` 在 Task 1 的版本末尾把校验结果交给分发（下面是要换进去的代码片段，替换原来的 `return 0`，缩进保持与 `main()` 一致）：

```python
    fields, digest = check_preregister(Path(args.prereg))
    print(json.dumps({"prereg_sha256": digest, "phase": args.phase}, ensure_ascii=False))
    return main_dispatch(args, fields, digest)
```

> 实现提示：预算（调用 / 字符 / 墙钟）与断点续跑都在 `run_all` 内；`key` 以 `arm:seed:round` 去重，重跑同一 key 时 `run_single` 直接跳过（不覆盖）；干跑与正式跑目录分离（`out/dry` vs `out`），`evaluate/summary` 只服务正式跑目录。

- [ ] **Step 4: 运行确认通过**

Run: `uv run pytest tests/evals/test_factor_refinement_pilot.py -v -k "fisher"`
Expected: PASS

- [ ] **Step 5: 全量单测 + lint**

Run: `uv run pytest tests/evals/test_factor_refinement_pilot.py -v && uv run ruff check scripts/factor_refinement_pilot.py tests/evals/test_factor_refinement_pilot.py && uv run ruff format --check scripts/factor_refinement_pilot.py tests/evals/test_factor_refinement_pilot.py`
Expected: 全部 passed；ruff 无输出

---

### Task 8: 干跑（真 LLM 4~8 次调用，只验管道，不产读数）

**Files:**
- 运行产物：`reports/evals/2026-12-07-targeted-refinement/dry/`

- [ ] **Step 1: 前置检查（只读）**

```bash
curl -s -m 10 http://127.0.0.1:8000/api/sessions | grep -c '"status": *"running"' || true
curl -s -m 10 http://127.0.0.1:8000/api/v1/ops/jobs | grep -c '"status":"running"' || true
docker compose ps backend --format "{{.State}}"
```
Expected: 两个计数均为 0；backend 为 `running`

- [ ] **Step 2: 冻结预登记副本并跑 seeds**

```bash
mkdir -p reports/evals/2026-12-07-targeted-refinement
cp evals/ablation/preregister/2026-12-07-targeted-refinement-pilot.md \
   reports/evals/2026-12-07-targeted-refinement/prereg.md
docker compose exec -T backend python scripts/factor_refinement_pilot.py seeds \
  --out /app/reports/evals/2026-12-07-targeted-refinement \
  --prereg /app/reports/evals/2026-12-07-targeted-refinement/prereg.md
```
Expected: `seeds: 30`（若 <30 检查 band 回退与拒绝池规模）；`seeds.json` 写入宿主。**预计耗时 15~25 分钟**：输入副本约 10s（953MB backup + sha256）、面板约 40~70s、拒绝池全量扫描约 309 条 × 1~2s、band 幸存者全链基线约 30~60 条 × 5~13s

- [ ] **Step 3: 干跑**

```bash
docker compose exec -T backend python scripts/factor_refinement_pilot.py dry \
  --out /app/reports/evals/2026-12-07-targeted-refinement \
  --prereg /app/reports/evals/2026-12-07-targeted-refinement/prereg.md \
  --seeds /app/reports/evals/2026-12-07-targeted-refinement/seeds.json \
  --seeds-limit 2 --rounds 1 --variants 1
```
Expected: `dry/calls.jsonl` 4~8 行、`dry/variants.jsonl` 2~8 行；`dry/run_meta.json` 记录模型 `env:openai/deepseek-v4.1-flash`

- [ ] **Step 4: 干跑验收（三条硬检查）**

```bash
python - <<'PY'
import json
from pathlib import Path
out = Path("reports/evals/2026-12-07-targeted-refinement/dry")
calls = [json.loads(l) for l in (out/"calls.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
variants = [json.loads(l) for l in (out/"variants.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
assert calls, "无调用记录"
assert all(c["prompt_sha256"] for c in calls)
assert any(v["expression"] for v in variants), "无合法变体"
print("calls", len(calls), "variants", len(variants))
PY
```
Expected: 断言全过。**若四臂有一臂 0 合法变体，或解析失败率 >50%，按预登记停止规则 ④ 不进正式跑，先修管道。**

- [ ] **Step 5: 干跑结论落档**

把干跑的 `calls/变体/用量` 摘要写进 `reports/evals/2026-12-07-targeted-refinement/dry/summary.md`（手工一行），并在下一步前请 owner 确认预算（实测使用量 × 3 作为正式跑预估）。

---

### Task 9: 正式跑（30 种子 × 2 臂 × 2 轮 × 3 变体）

**Files:**
- 运行产物：`reports/evals/2026-12-07-targeted-refinement/{calls,variants}.jsonl`

- [ ] **Step 1: 窗口确认与启动（21:30 后或周末）**

```bash
date "+%F %H:%M %A"
docker compose exec -T backend python scripts/factor_refinement_pilot.py full \
  --out /app/reports/evals/2026-12-07-targeted-refinement \
  --prereg /app/reports/evals/2026-12-07-targeted-refinement/prereg.md \
  --seeds /app/reports/evals/2026-12-07-targeted-refinement/seeds.json
```
Expected: 逐 key 追加 `calls.jsonl`/`variants.jsonl`；中断后可原命令重跑（`completed_keys` 跳过已完成 key）

- [ ] **Step 2: 监控（只看文件行数，不碰 DB）**

```bash
watch -n 60 'wc -l reports/evals/2026-12-07-targeted-refinement/{calls,variants}.jsonl'
```
Expected: calls 单调增，最终约 120（+修复重试）；出现 `abort.json` 立即停并记录原因

- [ ] **Step 3: 评测**

```bash
docker compose exec -T backend python scripts/factor_refinement_pilot.py evaluate \
  --out /app/reports/evals/2026-12-07-targeted-refinement \
  --prereg /app/reports/evals/2026-12-07-targeted-refinement/prereg.md
```
Expected: `{"variants": 360, "passed": <n>}`；`gate_results.jsonl` 每行含 8 个闸

- [ ] **Step 4: 汇总**

```bash
docker compose exec -T backend python scripts/factor_refinement_pilot.py summary \
  --out /app/reports/evals/2026-12-07-targeted-refinement \
  --prereg /app/reports/evals/2026-12-07-targeted-refinement/prereg.md
```
Expected: `summary.json` 含 `per_arm` / `criterion` / `fisher_p`

---

### Task 10: 分析、人工终裁与报告（决策门）

**Files:**
- Create: `tests/validation/2026-12-XX-targeted-refinement-audit.md`（过闸变体逐条终裁表）
- Create: `docs/evals/2026-12-XX-定向改进试点读数.md`（读数报告）
- Modify: `docs/evals/metrics.md`（§2 时间线加一行）
- Modify: `docs/evals/metrics/runs.jsonl`（追加一条 `type: factor-refinement-pilot`）

- [ ] **Step 1: 生成待终裁清单**

```bash
python - <<'PY'
import json
from pathlib import Path
out = Path("reports/evals/2026-12-07-targeted-refinement")
rows = [json.loads(l) for l in (out/"gate_results.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
seeds = {s["factor_id"]: s for s in json.loads((out/"seeds.json").read_text(encoding="utf-8"))["seeds"]}
passed = [r for r in rows if r["all_passed"] and not r["identical_to_seed"]]
for r in passed:
    seed = seeds[r["seed_id"]]
    print(r["arm"], r["seed_id"], "| 种子:", seed["expression"], "| 变体:", r["expression"])
print("passed:", len(passed))
PY
```
Expected: 列出全部过闸变体（处理组与对照组分开）

- [ ] **Step 2: 逐条人工终裁（三关：通读 / 跨层一致 / 整齐得可疑先解释）**

对每个过闸变体填 `tests/validation/2026-12-XX-targeted-refinement-audit.md`，每行含：臂 / 种子 id / 种子表达式 / 变体表达式 / 五闸读数 / 与种子的差异类型（真结构改动 / 仅窗口改动 / 与种子同构 / 与在册因子同构）/ 终裁（真改进 / 存疑 / 不算）/ 依据。**判定写法**：只有「真改进」计入「值得产品化」的证据；「仅窗口改动」单列，不并入。另用 `finance_agent.factors.library.find_rejected_duplicate(serialize(parse(expr)))` 查一遍「与任何旧被拒因子同构」的变体，单独标「旧被拒同构」——这类不计入反馈增益证据（重提旧公式不是改进）。

- [ ] **Step 3: 写读数报告（人话首句）**

`docs/evals/2026-12-XX-定向改进试点读数.md` 首句必须回答：测了什么、结果数字、怎么读（例：「处理组 6/30 个种子过闸、对照组 1/30；差 5 个，Fisher p≈0.006；但其中 2 个变体只改了窗口，终裁后计入 4 个 → 判『扩样再判』」）。其余各节：分闸死因、token 用量、异常、与论文对照。

- [ ] **Step 4: 台账追加**

`docs/evals/metrics.md` §2 时间线加一行（run / HEAD / 关键变更 / report_rel）；`docs/evals/metrics/runs.jsonl` 追加：

```json
{"run": "targeted-refinement-20261207", "started_at": "<ISO>", "git_head": "<sha>", "type": "factor-refinement-pilot", "notes": "<两臂过闸种子数 / 判据 / 终裁后计入数 / token 估算 / 预登记路径>", "means": {"treatment_passed_seeds": 0, "control_passed_seeds": 0, "fisher_p": 0.0, "calls": 0, "chars": 0}}
```

（`means` 用实测值替换；数值四舍五入到 3 位。）

- [ ] **Step 5: 决策门**

按预登记判据 + 终裁结果给出结论，三选一并记录在报告末尾：

- **值得产品化** → 另立 OpenSpec delta `add-targeted-refinement-loop`（产品化：改进工位进月批、试验次数记账、闸③多重检验扩到变体数），走 `project-workflow.md` §3 完整管线；本计划到此结束。
- **扩样再判** → 写「扩样方案」（种子数 30→60、band 调整、预算），回到 Task 9。
- **不做** → 在报告末尾写明「反馈设计在本系统未显示增益」，并把 FSA 通道（轨道 C）作为独立 delta 另议。

---

## 后续（不在本计划实施）

1. **轨道 C：FSA / 多样性反馈进生产提示词**（我原建议里「可以不等试点直接做」的那部分）。它是生产行为变更（`src/finance_agent/prompts/factor_proposal.md` + `propose.py` 注入 + `scripts/deploy_prompts.py` 发布 + prompt-deploy-consistency 门禁），须另立 OpenSpec delta（建议 `add-factor-motif-diversity-feedback`，与 `optimize-factor-supply-funnel` 的 B3 批次去同族化同方向但不重叠：B3 管批次组成，C 管生成反馈）。实施前需一份独立计划。
2. **产品化**（若试点达到判据）：`add-targeted-refinement-loop`，核心是把「体检单 + 定向改进」做成月批深度改进批的一个工位，并新增「每个种子的变体数」记账列，闸③ 的 BH-FDR 分母扩展到变体数（防挑选抬升）。
3. **C2 多 horizon 裁决**：本试点全部用 T+1 口径；研究笔记 §3 的持有期读数（P4/P5/P6 在 T+10 的 ICIR 更大）只是旁证，不替代 C2 的独立裁决。

---

## 附：全局验收清单

- [ ] `uv run pytest tests/evals/test_factor_refinement_pilot.py -v` 全绿
- [ ] `uv run ruff check scripts/factor_refinement_pilot.py tests/evals/test_factor_refinement_pilot.py` 无输出
- [ ] `uv run ruff format --check` 同两文件无输出
- [ ] 脚本源码守卫测试通过（无 `admit_candidates(` / `_persist_rejection(` / `record_rejected_factor(` 调用）
- [ ] 生产库零写入：`seeds`/`full` 前后 `data/factor_library.db` 与 `data/market_snapshot.db` 的 mtime 不变（容器内 `stat`）
- [ ] 干跑三检查过（调用有记录 / 有合法变体 / 模型档记录正确）
- [ ] 正式跑 `calls.jsonl` 完整、`abort.json` 不存在
- [ ] `gate_results.jsonl` 行数 = 计分变体数；`summary.json` 判据字段齐全
- [ ] 人工终裁表齐（全部过闸变体）、报告首句人话、台账两处追加
- [ ] `git status` 只含新增文件（预登记、脚本、测试、报告）；无 `src/`、`prompts/`、`openspec/specs/` 改动
