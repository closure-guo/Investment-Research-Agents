"""A 股市场时钟与交易日历/新鲜度公共规则（候选 7）。

统一北京时区（``beijing_now`` / ``to_beijing``）、交易日元数据解析
（``parse_trade_calendar``）、三种缺失策略 loader（strict / tolerant / or-empty）
与期望交易日推导；旧模块（snapshot / kline_freshness / screening.pipeline）保留薄委托，
buffer 与文案保持不变。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

BEIJING_TZ = ZoneInfo("Asia/Shanghai")


@dataclass(frozen=True)
class SnapshotPolicy:
    """快照新鲜度策略：18:00（北京）后按期望交易日判定；无日历时工作日回退。"""

    stale_after: time = time(18, 0)
    weekday_fallback: bool = True


SNAPSHOT_POLICY = SnapshotPolicy()


@dataclass(frozen=True)
class KlinePolicy:
    """K 线末根新鲜度策略：15:10 收盘缓冲；缺最新一日按 soft stale 分类。"""

    close_buffer: time = time(15, 10)
    missing_latest_stale: str = "soft"


KLINE_POLICY = KlinePolicy()


def beijing_now() -> datetime:
    """当前北京时间（调用期取时钟，便于测试 monkeypatch）。"""
    return datetime.now(BEIJING_TZ)


def to_beijing(now: datetime | None) -> datetime:
    """``now`` 归一到北京时区：None→当前北京；aware→转北京；naive→视为北京墙钟。"""
    if now is None:
        return beijing_now()
    if now.tzinfo is not None:
        return now.astimezone(BEIJING_TZ)
    return now


def parse_trade_calendar(raw: str | None) -> list[str]:
    """``trade_calendar`` 原始 JSON → 规范 ``YYYY-MM-DD`` 升序去重列表。

    缺失/空/坏 JSON/非数组/无有效规范日期项 → ``[]``；不可解析项跳过。
    """
    days: list[str] = []
    if raw:
        try:
            decoded = json.loads(raw)
        except (TypeError, ValueError):
            return []
        if isinstance(decoded, list):
            for entry in decoded:
                text = str(entry)
                try:
                    parsed = date.fromisoformat(text)
                except ValueError:
                    continue
                if parsed.isoformat() == text:
                    days.append(text)
    return sorted(set(days))


def _read_raw_calendar(snapshot_db_path: str | Path | None) -> str | None:
    from finance_agent.data.snapshot import get_all_meta  # 局部导入避免 snapshot↔clock 环

    return get_all_meta(snapshot_db_path).get("trade_calendar")


def load_trade_calendar_strict(snapshot_db_path: str | Path | None = None) -> list[str]:
    """严格版：缺失/不可解析/无有效项 → ``ValueError``（日批缺历 fail loud）。"""
    days = parse_trade_calendar(_read_raw_calendar(snapshot_db_path))
    if not days:
        raise ValueError(
            "快照 meta 缺 trade_calendar（交易日历）：拒绝在没有交易日轴的情况下跑日批"
        )
    return days


def load_trade_calendar_tolerant(snapshot_db_path: str | Path | None = None) -> list[str] | None:
    """容错版：缺失/不可解析/无有效项 → ``None``（分析前时效性校验退化保守下限）。"""
    return parse_trade_calendar(_read_raw_calendar(snapshot_db_path)) or None


def load_trade_calendar_or_empty(snapshot_db_path: str | Path | None = None) -> list[str]:
    """守卫版：任何读取/解析失败（含库不可达）→ ``[]``（K 线守卫不告警不阻断）。"""
    try:
        raw = _read_raw_calendar(snapshot_db_path)
    except Exception:  # noqa: BLE001 - 日历只作守卫输入，任何读取失败降级为空
        return []
    return parse_trade_calendar(raw)


def expected_trade_date(
    raw_calendar: str | None,
    today: date,
    *,
    policy: SnapshotPolicy | None = None,
) -> date:
    """日历中 ``<= today`` 的最后一个交易日；无日历时按 weekday fallback 回退。"""
    active = policy or SNAPSHOT_POLICY
    days = parse_trade_calendar(raw_calendar)
    candidates: list[date] = []
    for text in days:
        try:
            parsed = date.fromisoformat(text)
        except ValueError:
            continue
        if parsed <= today:
            candidates.append(parsed)
    if candidates:
        return max(candidates)
    day = today
    if active.weekday_fallback:
        while day.weekday() >= 5:  # 周六/周日回退至最近工作日
            day -= timedelta(days=1)
    return day
