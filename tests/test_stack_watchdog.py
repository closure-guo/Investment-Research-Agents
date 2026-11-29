# tests/test_stack_watchdog.py
"""宿主级栈看门狗（incident 055 拍板实施）——决策真值表 + 脚本不变式。

背景：10 天内 Docker Desktop 引擎 4 次退出（11-19/11-25/11-27/11-28），栈内一切
自愈都运行在引擎之上，引擎死亡无人拉起，前两次数小时后才被人工发现。看门狗由
计划任务每 5 分钟以无窗口 helper 调起 ``scripts/stack_watchdog.py``（纯 stdlib，
只探 HTTP /api/health 与 docker CLI，MUST NOT 直接读任何 SQLite——WAL 红线）。

本文件不 import 后端任何模块（CI ubuntu 可跑）；C#/PS1 部分做文本级不变式钉死
（同 tests/scripts/spike/test_launcher_scripts.py 先例）。
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
SCRIPT = REPO / "scripts" / "stack_watchdog.py"
REGISTER = REPO / "scripts" / "register-stack-watchdog-task.ps1"
HELPER = REPO / "scripts" / "FinanceAgentStackWatchdog.cs"


def _load_module():
    spec = importlib.util.spec_from_file_location("stack_watchdog", SCRIPT)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="module")
def wd():
    assert SCRIPT.exists(), "scripts/stack_watchdog.py 不存在"
    return _load_module()


def _call(
    wd,
    *,
    api_ok: bool = False,
    engine_ok: bool = True,
    maintenance: bool = False,
    failures: int = 2,
    last_action: str | None = None,
    last_epoch: int = 0,
    now_epoch: int = 10_000,
):
    return wd.decide(
        api_ok=api_ok,
        engine_ok=engine_ok,
        maintenance=maintenance,
        consecutive_failures=failures,
        last_action=last_action,
        last_action_epoch=last_epoch,
        now_epoch=now_epoch,
    )


class TestDecideTruthTable:
    """分级自愈状态机：确认 → 引擎 → compose_up → restart_backend，动作间冷却。"""

    def test_api_healthy_is_noop(self, wd):
        assert _call(wd, api_ok=True, failures=0) == "none"

    def test_single_failure_confirms_first(self, wd):
        assert _call(wd, failures=1) == "none"

    def test_maintenance_always_noop_even_after_many_failures(self, wd):
        assert _call(wd, maintenance=True, failures=99) == "none"

    def test_engine_down_starts_desktop(self, wd):
        assert _call(wd, engine_ok=False) == "start_engine"

    def test_engine_start_has_cooldown(self, wd):
        assert (
            _call(
                wd,
                engine_ok=False,
                last_action="start_engine",
                last_epoch=10_000 - 60,
            )
            == "none"
        )

    def test_engine_start_retries_after_cooldown(self, wd):
        assert (
            _call(
                wd,
                engine_ok=False,
                last_action="start_engine",
                last_epoch=10_000 - 10_000,  # 远超冷却
            )
            == "start_engine"
        )

    def test_engine_up_first_remediation_is_compose_up(self, wd):
        assert _call(wd, engine_ok=True, last_action="start_engine", last_epoch=0) == "compose_up"

    def test_compose_up_has_cooldown(self, wd):
        assert (
            _call(
                wd,
                engine_ok=True,
                last_action="compose_up",
                last_epoch=10_000 - 60,
            )
            == "none"
        )

    def test_compose_up_escalates_to_backend_restart_after_cooldown(self, wd):
        assert (
            _call(
                wd,
                engine_ok=True,
                last_action="compose_up",
                last_epoch=10_000 - 10_000,
            )
            == "restart_backend"
        )

    def test_backend_restart_has_cooldown(self, wd):
        assert (
            _call(
                wd,
                engine_ok=True,
                last_action="restart_backend",
                last_epoch=10_000 - 60,
            )
            == "none"
        )

    def test_restart_falls_back_to_compose_up_after_cooldown(self, wd):
        """交替重试有界：restart 冷却过后回到 compose_up（不改状态就继续轮询）。"""
        assert (
            _call(
                wd,
                engine_ok=True,
                last_action="restart_backend",
                last_epoch=10_000 - 10_000,
            )
            == "compose_up"
        )

    def test_stuck_docker_desktop_escalates_to_force_restart(self, wd):
        """2026-11-29 实录：DD 进程在但 backend 起不来——start_engine 冷却过后
        引擎仍不就绪且失败数达阈值 → force-kill DD 再拉。"""
        assert (
            _call(
                wd,
                engine_ok=False,
                failures=6,
                last_action="start_engine",
                last_epoch=10_000 - 10_000,
            )
            == "restart_docker_desktop"
        )

    def test_stuck_docker_desktop_below_threshold_keeps_relaunching(self, wd):
        assert (
            _call(
                wd,
                engine_ok=False,
                failures=5,
                last_action="start_engine",
                last_epoch=10_000 - 10_000,
            )
            == "start_engine"
        )

    def test_docker_desktop_restart_has_cooldown(self, wd):
        assert (
            _call(
                wd,
                engine_ok=False,
                failures=7,
                last_action="restart_docker_desktop",
                last_epoch=10_000 - 60,
            )
            == "none"
        )

    def test_docker_desktop_restart_falls_back_to_relaunch_after_cooldown(self, wd):
        assert (
            _call(
                wd,
                engine_ok=False,
                failures=8,
                last_action="restart_docker_desktop",
                last_epoch=10_000 - 10_000,
            )
            == "start_engine"
        )


class TestScriptInvariants:
    def test_no_sqlite_access(self):
        """WAL 红线：看门狗只探 HTTP 与 docker CLI，MUST NOT 直接读任何 SQLite。"""
        text = SCRIPT.read_text(encoding="utf-8")
        assert "import sqlite" not in text
        assert "sqlite3" not in text
        assert "sessions.db" not in text

    def test_probe_targets_health_endpoint(self):
        text = SCRIPT.read_text(encoding="utf-8")
        assert "/api/health" in text

    def test_confirmation_requires_multiple_failures(self):
        wd = _load_module()
        assert wd.CONFIRM_FAILURES >= 2, "单次探活失败不得触发动作（瞬时抖动防误杀）"

    def test_maintenance_flag_documented_and_checked(self):
        text = SCRIPT.read_text(encoding="utf-8")
        assert "stack_watchdog.maintenance" in text

    def test_actions_bounded_and_logged(self):
        text = SCRIPT.read_text(encoding="utf-8")
        for action in ("start_engine", "compose_up", "restart_backend"):
            assert action in text
        assert "ACTION_COOLDOWN_S" in text

    def test_dd_force_restart_uses_startfile_and_taskkill(self):
        text = SCRIPT.read_text(encoding="utf-8")
        assert "os.startfile" in text  # ShellExecute "open"：Popen 分离启动曾卡 DD
        assert "taskkill" in text
        assert "DD_KILL_AFTER_FAILURES" in text

    def test_dry_run_mode_exists(self):
        """--dry-run：只探不动作（人工演练/上线前验证用）。"""
        text = SCRIPT.read_text(encoding="utf-8")
        assert "--dry-run" in text

    def test_repo_root_overridable(self):
        """仓库根经 --repo-root / env 显式定位——看门狗脚本拷到 LOCALAPPDATA 稳定
        位置后不再能从 __file__ 推仓库根（主检出切分支也不漂移）。"""
        text = SCRIPT.read_text(encoding="utf-8")
        assert "--repo-root" in text
        assert "STACK_WATCHDOG_REPO_ROOT" in text

    def test_compose_runs_from_explicit_repo_root(self):
        text = SCRIPT.read_text(encoding="utf-8")
        assert "cwd=str(repo_root)" in text


class TestRegisterScript:
    def test_register_script_invariants(self):
        text = REGISTER.read_text(encoding="utf-8")
        assert "Register-ScheduledTask" in text
        assert "-Force" in text
        assert "-Unregister" in text
        assert "stack_watchdog.py" in text
        assert "FinanceAgentStackWatchdog.cs" in text
        assert "New-ScheduledTaskAction -Execute $helperExe" in text
        assert "-Execute 'powershell.exe'" not in text, "Windows 11 默认终端会弹可见控制台"
        assert (REPO / "scripts" / "FinanceAgentStackWatchdog.cs").exists()

    def test_register_gates_python_on_docker_probe(self):
        """#564 家族：仓内 venv python 的子进程继承受限 token → docker npipe
        permission denied → 引擎探活恒 False。注册 MUST 用仓库外 python 并做
        docker 探针门禁，宁可不注册也不注册一个探不到引擎的看门狗。"""
        text = REGISTER.read_text(encoding="utf-8")
        assert "#564" in text
        assert "permission denied" in text
        assert "docker 探针" in text
        assert r"$candidates += (Join-Path $RepoRoot '.venv\Scripts\python.exe')" in text
        assert venv_last_candidate(text)

    def test_register_copies_script_to_stable_location(self):
        """脚本本体拷到 LOCALAPPDATA：看门狗不随主检出切分支/脏树漂移。"""
        text = REGISTER.read_text(encoding="utf-8")
        assert r"FinanceAgent\watchdog" in text
        assert "Copy-Item -Force $sourceScript $stableScript" in text
        assert "--repo-root" in text
        assert "[string]$RepoRoot" in text

    def test_helper_is_windowless_runner(self):
        text = HELPER.read_text(encoding="utf-8")
        assert "CreateNoWindow = true" in text
        assert "ProcessWindowStyle.Hidden" in text
        assert "stack_watchdog.py" in text


def venv_last_candidate(text: str) -> bool:
    """venv 候选必须是最后一个（探针门禁兜底），不得优先于仓库外解释器。"""
    path_pos = text.find("$candidates += $cmd.Source")
    sys_pos = text.find("$py312")
    venv_pos = text.find(r".venv\Scripts\python.exe")
    return path_pos != -1 and sys_pos != -1 and venv_pos != -1 and path_pos < sys_pos < venv_pos
