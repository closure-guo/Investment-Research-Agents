"""宿主级栈看门狗（incident 055 拍板实施，2026-11-29）。

背景：10 天内 Docker Desktop 引擎 4 次退出（11-19 整夜 / 11-25 全天 / 11-27 三宕 /
11-28 晚），栈内一切自愈（看门狗、重试、启动补跑）都运行在引擎**之上**，引擎死亡
无人拉起——前两次数小时后才被人工发现（docs/incidents/055）。本脚本由计划任务每
5 分钟经无窗口 helper（FinanceAgentStackWatchdog.exe）调起：

    探活 GET /api/health → 失败确认（连续 ≥2 次）→ 分级自愈
      引擎不在  → 启动 Docker Desktop（冷却内不重复拉）
      引擎在    → docker compose up -d →（冷却后仍失败）docker compose restart backend

红线与纪律
----------
- 只探 HTTP ``/api/health`` 与 docker CLI，MUST NOT 直接读任何 SQLite（WAL 红线）；
- 只在 API 不可达时才动作——此时不存在「运行中的分析可被杀」，与手动重建红线
  （交易日批窗口禁重启）不冲突：批窗口内引擎/API 死亡即批已死，恢复优先；
- 维护静默：``<repo>/tmp/stack_watchdog.maintenance`` 存在 → 零动作并清零失败计数
  （人工维护期不看门狗；移除后从零重新计数，不追溯恢复人工停掉的东西）；
- ``--dry-run``：只探不动作（人工演练/上线前验证）。

仓库根定位：脚本本体在注册时拷到 LOCALAPPDATA 稳定位置（不随主检出切分支漂移，
2026-11-29 主检出被并行会话切到 closeout/* 分支时暴露），仓库根经 ``--repo-root``
显式传入（env ``STACK_WATCHDOG_REPO_ROOT`` 可覆盖默认＝脚本 parents[1]）。

状态与日志：``<repo>/data/stack_watchdog/probe.json``（原子写，供人查/后续面板
消费）+ ``<repo>/data/stack_watchdog/watchdog.log``（2MB 轮换，同
FinanceAgentLauncher 纪律）。
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

API_URL = os.getenv("STACK_WATCHDOG_API_URL", "http://127.0.0.1:8000/api/health")

DOCKER_DESKTOP_EXE = os.getenv(
    "STACK_WATCHDOG_DOCKER_DESKTOP", r"C:\Program Files\Docker\Docker\Docker Desktop.exe"
)
_DOCKER_CANDIDATES = (
    os.getenv("STACK_WATCHDOG_DOCKER_EXE", ""),
    r"C:\Program Files\Docker\Docker\resources\bin\docker.exe",
    "docker",
)

# 失败确认：单次探活失败不动作（瞬时抖动防误杀）
CONFIRM_FAILURES = int(os.getenv("STACK_WATCHDOG_CONFIRM_FAILURES", "2"))
# 动作冷却：一次自愈后给足生效时间（backend healthcheck 启动需数十秒）
ACTION_COOLDOWN_S = int(os.getenv("STACK_WATCHDOG_COOLDOWN_S", "480"))
PROBE_TIMEOUT_S = int(os.getenv("STACK_WATCHDOG_PROBE_TIMEOUT_S", "10"))
COMMAND_TIMEOUT_S = int(os.getenv("STACK_WATCHDOG_COMMAND_TIMEOUT_S", "180"))
# 自愈告警 webhook（企业微信 text 格式；部署方用户级 env 注入，MUST NOT 入仓）
WEBHOOK_URL = os.getenv("STACK_WATCHDOG_WEBHOOK_URL", "")

ACTION_NONE = "none"
ACTION_START_ENGINE = "start_engine"
ACTION_COMPOSE_UP = "compose_up"
ACTION_RESTART_BACKEND = "restart_backend"
ACTION_RESTART_DOCKER_DESKTOP = "restart_docker_desktop"

# DD 卡启动升级：start_engine 后引擎持续不就绪达到该失败数 → force-kill DD 再拉
# （2026-11-29 实录：DD 进程在但 backend 起不来，卡了 ~13 分钟靠人工 kill 才恢复）
DD_KILL_AFTER_FAILURES = int(os.getenv("STACK_WATCHDOG_DD_KILL_AFTER_FAILURES", "6"))

_CREATE_NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0
_DETACHED_PROCESS = 0x00000008 if sys.platform == "win32" else 0


def decide(
    *,
    api_ok: bool,
    engine_ok: bool,
    maintenance: bool,
    consecutive_failures: int,
    last_action: str | None,
    last_action_epoch: int,
    now_epoch: int,
) -> str:
    """分级自愈决策（纯函数，真值表钉死于 tests/test_stack_watchdog.py）。

    状态机：api 健康或维护期 → none；失败未达确认数 → none；引擎不在 →
    start_engine →（拉起后引擎仍不就绪且失败数达 DD_KILL_AFTER_FAILURES）→
    restart_docker_desktop（force-kill 卡死的 DD 前端再拉——2026-11-29 实录：
    DD 进程在但 backend 起不来，人工 kill+relaunch 才恢复）；引擎在 →
    compose_up →（冷却后仍失败）restart_backend → 交替重试有界。
    所有动作共享一个冷却窗。
    """
    if maintenance or api_ok:
        return ACTION_NONE
    if consecutive_failures < CONFIRM_FAILURES:
        return ACTION_NONE

    in_grace = (
        last_action
        in (
            ACTION_START_ENGINE,
            ACTION_COMPOSE_UP,
            ACTION_RESTART_BACKEND,
            ACTION_RESTART_DOCKER_DESKTOP,
        )
        and last_action_epoch > 0
        and (now_epoch - last_action_epoch) < ACTION_COOLDOWN_S
    )
    if not engine_ok:
        if last_action == ACTION_RESTART_DOCKER_DESKTOP:
            return ACTION_NONE if in_grace else ACTION_START_ENGINE
        if last_action == ACTION_START_ENGINE:
            if in_grace:
                return ACTION_NONE
            if consecutive_failures >= DD_KILL_AFTER_FAILURES:
                # DD 进程在但长期不就绪（卡启动/更新弹窗）：force-kill 再拉
                return ACTION_RESTART_DOCKER_DESKTOP
        return ACTION_START_ENGINE
    if last_action in (ACTION_COMPOSE_UP, ACTION_RESTART_BACKEND) and in_grace:
        return ACTION_NONE
    if last_action == ACTION_COMPOSE_UP:
        # compose up 只补缺失/停止的容器，救不了 crash-loop 的运行容器 → 升级重启
        return ACTION_RESTART_BACKEND
    return ACTION_COMPOSE_UP


def probe_api() -> tuple[bool, str]:
    try:
        # URL 为部署方配置的固定常量（env 覆盖），仅 http(s) 本机端点，S310 审计通过
        request = urllib.request.Request(API_URL, method="GET")  # noqa: S310
        with urllib.request.urlopen(request, timeout=PROBE_TIMEOUT_S) as response:  # noqa: S310
            ok = response.status == 200
            return ok, f"status={response.status}"
    except urllib.error.HTTPError as exc:
        return False, f"HTTPError status={exc.code}"
    except Exception as exc:  # noqa: BLE001 - 探活侧一切失败都归「不健康」
        return False, f"{type(exc).__name__}: {exc}"


def _docker_exe() -> str:
    for candidate in _DOCKER_CANDIDATES:
        if not candidate:
            continue
        if candidate == "docker" or Path(candidate).exists():
            return candidate
    return "docker"


def probe_engine() -> bool:
    try:
        completed = subprocess.run(  # noqa: S603 - 固定白名单参数，无用户输入
            [_docker_exe(), "info", "--format", "{{.ServerVersion}}"],
            capture_output=True,
            timeout=COMMAND_TIMEOUT_S,
            creationflags=_CREATE_NO_WINDOW,
        )
        return completed.returncode == 0 and bool(completed.stdout.strip())
    except Exception:  # noqa: BLE001 - 探测失败一律按「引擎不在」处理
        return False


def _run_compose(repo_root: Path, args: list[str]) -> tuple[bool, str]:
    try:
        completed = subprocess.run(  # noqa: S603 - 固定白名单参数，无用户输入
            [_docker_exe(), "compose", *args],
            cwd=str(repo_root),
            capture_output=True,
            timeout=COMMAND_TIMEOUT_S,
            creationflags=_CREATE_NO_WINDOW,
        )
        detail = (completed.stderr or completed.stdout or b"").decode(errors="replace").strip()
        return completed.returncode == 0, detail[-200:] if detail else ""
    except Exception as exc:  # noqa: BLE001
        return False, f"{type(exc).__name__}: {exc}"


def execute(repo_root: Path, action: str) -> tuple[bool, str]:
    """执行自愈动作（调用方已过 decide 门控）；失败只返回明细，不抛出。"""
    if action in (ACTION_START_ENGINE, ACTION_RESTART_DOCKER_DESKTOP):
        if not Path(DOCKER_DESKTOP_EXE).exists():
            return False, f"Docker Desktop 不存在: {DOCKER_DESKTOP_EXE}"
        try:
            detail = ""
            if action == ACTION_RESTART_DOCKER_DESKTOP:
                # force-kill 卡死的 DD 全家（引擎未就绪，无在跑容器可伤）
                subprocess.run(  # noqa: S603 - 固定白名单参数
                    ["taskkill", "/F", "/IM", "Docker Desktop.exe"],  # noqa: S607
                    capture_output=True,
                    timeout=60,
                    creationflags=_CREATE_NO_WINDOW,
                )
                detail = "已 force-kill 旧 DD 进程；"
            # os.startfile = ShellExecute "open"（与 cmd start 同路）。2026-11-29 实测
            # Popen 分离启动有概率让 DD 卡在前端、backend 起不来；startfile 路径当日
            # 人工恢复成功
            if sys.platform == "win32":
                os.startfile(DOCKER_DESKTOP_EXE)  # noqa: S606
                return True, detail + "Docker Desktop 已拉起（引擎就绪由下一节拍确认）"
            subprocess.Popen(  # noqa: S603 - 非 Windows 回退
                [DOCKER_DESKTOP_EXE], close_fds=True
            )
            return True, detail + "Docker Desktop 已拉起（引擎就绪由下一节拍确认）"
        except Exception as exc:  # noqa: BLE001
            return False, f"{type(exc).__name__}: {exc}"
    if action == ACTION_COMPOSE_UP:
        return _run_compose(repo_root, ["up", "-d"])
    if action == ACTION_RESTART_BACKEND:
        return _run_compose(repo_root, ["restart", "backend"])
    return False, f"未知动作: {action}"


def load_state(state_path: Path) -> dict:
    try:
        raw = json.loads(state_path.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            return raw
    except (OSError, ValueError):
        pass
    return {}


def write_state(state_path: Path, state: dict) -> None:
    try:
        state_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = state_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, state_path)
    except OSError:
        pass  # 状态写失败不得影响看护节拍（fail-safe）


def log(log_path: Path, message: str) -> None:
    try:
        log_path.parent.mkdir(parents=True, exist_ok=True)
        if log_path.exists() and log_path.stat().st_size > 2 * 1024 * 1024:
            log_path.unlink()
        log_path.open("a", encoding="utf-8").write(
            f"{time.strftime('%Y-%m-%d %H:%M:%S')} {message}\n"
        )
    except OSError:
        pass


def notify(log_path: Path, message: str) -> None:
    """可选自愈告警：``STACK_WATCHDOG_WEBHOOK_URL`` 配置时 POST 企业微信 text 格式；
    未配置静默跳过，任何失败只记日志（告警旁路 MUST NOT 影响自愈节拍）。
    URL 由部署方经用户级环境变量注入（含密钥，MUST NOT 入仓——扫描器已覆盖
    qyapi webhook 形态）。"""
    if not WEBHOOK_URL:
        return
    try:
        payload = json.dumps({"msgtype": "text", "text": {"content": message}}).encode("utf-8")
        request = urllib.request.Request(  # noqa: S310 - 部署方配置的固定 webhook
            WEBHOOK_URL,
            data=payload,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        urllib.request.urlopen(request, timeout=15)  # noqa: S310 - 部署方配置的固定 webhook
        log(log_path, "NOTIFY ok")
    except Exception as exc:  # noqa: BLE001 - 告警失败不得影响自愈
        log(log_path, f"NOTIFY-FAIL {type(exc).__name__}: {exc}")


def run(argv: list[str]) -> int:
    dry_run = "--dry-run" in argv
    repo_root = Path(
        os.getenv(
            "STACK_WATCHDOG_REPO_ROOT",
            str(Path(__file__).resolve().parents[1]),
        )
    )
    if "--repo-root" in argv:
        repo_root = Path(argv[argv.index("--repo-root") + 1]).resolve()

    maintenance_flag = repo_root / "tmp" / "stack_watchdog.maintenance"
    state_path = Path(
        os.getenv("STACK_WATCHDOG_STATE", str(repo_root / "data" / "stack_watchdog" / "probe.json"))
    )
    log_path = Path(
        os.getenv("STACK_WATCHDOG_LOG", str(repo_root / "data" / "stack_watchdog" / "watchdog.log"))
    )

    now_epoch = int(time.time())
    maintenance = maintenance_flag.exists()

    api_ok, api_detail = probe_api()
    state = load_state(state_path)
    previous_failures = int(state.get("consecutive_failures") or 0)
    last_action = state.get("last_action")
    last_action_epoch = int(state.get("last_action_epoch") or 0)

    # 维护期清零：移除后从零重新计数，不追溯恢复人工停掉的东西
    consecutive_failures = 0 if (api_ok or maintenance) else previous_failures + 1

    engine_ok: bool | None = None
    if not api_ok:
        engine_ok = probe_engine()

    action = decide(
        api_ok=api_ok,
        engine_ok=bool(engine_ok),
        maintenance=maintenance,
        consecutive_failures=consecutive_failures,
        last_action=last_action,
        last_action_epoch=last_action_epoch,
        now_epoch=now_epoch,
    )

    action_detail = ""
    if action != ACTION_NONE and not dry_run and not maintenance:
        ok, action_detail = execute(repo_root, action)
        # 动作已发起即记账（成败都冷却：失败重试等下一冷却窗，避免每节拍轰炸）
        last_action, last_action_epoch = action, now_epoch
        action_detail = ("ok" if ok else "fail") + (f" {action_detail}" if action_detail else "")
        log(log_path, f"ACTION {action}: {action_detail}")
        notify(log_path, f"栈看门狗触发 {action}: {action_detail}")
    elif dry_run and action != ACTION_NONE:
        action_detail = "dry-run 未执行"

    write_state(
        state_path,
        {
            "probed_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "probed_at_epoch": now_epoch,
            "api_ok": api_ok,
            "api_detail": api_detail,
            "engine_ok": engine_ok,
            "maintenance": maintenance,
            "consecutive_failures": consecutive_failures,
            "last_action": last_action,
            "last_action_epoch": last_action_epoch,
            "action": action,
            "dry_run": dry_run,
        },
    )
    log(
        log_path,
        f"api_ok={api_ok} engine_ok={engine_ok} maintenance={maintenance} "
        f"failures={consecutive_failures} action={action} {api_detail} {action_detail}".rstrip(),
    )
    return 0


if __name__ == "__main__":
    sys.exit(run(sys.argv[1:]))
