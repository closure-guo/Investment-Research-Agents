"""会话生命周期单一 owner 守卫（refactor-session-lifecycle-owner-completion）。

静态扫描 `src/finance_agent`：
- 除 `session_store.py` / `sessions/lifecycle.py` 外，禁止引用或调用
  `update_session_status` / `update_session_for_clarify`（只读状态除外）；
- 除 `session_store.py` / `sessions/lifecycle.py` 及显式白名单
  （`testing_seed.py`、`outcome/cohort/runner.py`）外，分析会话
  `create_session` 直调必须带 `# session-lifecycle-exempt:` 标记；
- `_run_graph_streaming` 的 `session_id` 必填（不得隐式建会话）。
"""

from __future__ import annotations

import ast
import inspect
from pathlib import Path

SRC_ROOT = Path(__file__).resolve().parents[2] / "src" / "finance_agent"
FORBIDDEN_STATUS_SETTERS = {"update_session_status", "update_session_for_clarify"}
STATUS_SETTER_ALLOWED = {"session_store.py", "sessions/lifecycle.py"}
CREATE_SESSION_DEFAULT_ALLOWED = {
    "session_store.py",
    "sessions/lifecycle.py",
    "testing_seed.py",
    "outcome/cohort/runner.py",
}
EXEMPT_MARKER = "# session-lifecycle-exempt:"


def _iter_py_files():
    for path in sorted(SRC_ROOT.rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        yield path


def _scan_violations() -> tuple[list[str], list[str]]:
    status_violations: list[str] = []
    create_violations: list[str] = []
    for path in _iter_py_files():
        rel = path.relative_to(SRC_ROOT).as_posix()
        source = path.read_text(encoding="utf-8")
        lines = source.splitlines()
        tree = ast.parse(source, filename=str(path))
        for node in ast.walk(tree):
            name: str | None = None
            if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
                name = node.id
            elif isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Load):
                name = node.attr
            if name is None:
                continue
            loc = f"{rel}:{node.lineno}"
            if name in FORBIDDEN_STATUS_SETTERS and rel not in STATUS_SETTER_ALLOWED:
                status_violations.append(f"{loc} -> {name}")
            elif name == "create_session" and rel not in CREATE_SESSION_DEFAULT_ALLOWED:
                line = lines[node.lineno - 1] if 0 < node.lineno <= len(lines) else ""
                if EXEMPT_MARKER not in line:
                    create_violations.append(f"{loc} -> create_session (missing {EXEMPT_MARKER})")
    return status_violations, create_violations


def test_status_setters_only_in_lifecycle_owner():
    status_violations, _ = _scan_violations()
    assert status_violations == [], (
        "状态 setter 必须经 sessions/lifecycle；发现直调/引用：\n" + "\n".join(status_violations)
    )


def test_create_session_only_in_owner_or_marked_exempt():
    _, create_violations = _scan_violations()
    assert create_violations == [], (
        "分析会话建会话必须经 lifecycle.begin_analysis（或显式豁免标记）：\n"
        + "\n".join(create_violations)
    )


def test_run_graph_streaming_requires_session_id():
    from finance_agent.api import _run_graph_streaming

    param = inspect.signature(_run_graph_streaming).parameters["session_id"]
    assert param.default is inspect.Parameter.empty, "session_id 必须显式传入，禁止隐式建会话"
