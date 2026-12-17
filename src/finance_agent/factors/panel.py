"""快照库 → ``MarketPanel`` 的公共 interface（候选 3）。

集中管理日期选择（``recent_trade_dates``）、区间读面板（``load_panel``，含 LRU 缓存，
缓存键含 resolved 库路径 + dates + mtime_ns + size）与准入面板窗口
（``load_panel_window``，含准入深度下限 fail-loud）。因子链路与选股链路共用同一实现，
禁止再跨模块导入私有加载器或另写逐日拼装。
"""

from __future__ import annotations

from collections import OrderedDict
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pandas as pd

from finance_agent.data.snapshot import (
    SnapshotEmptyError,
    _connect,  # noqa: PLC2701 - snapshot 连接纪律单一来源（同 monitor 既有先例）
    _default_db_path,  # noqa: PLC2701
    _parse_date_param,  # noqa: PLC2701
    init_snapshot_db,
    latest_snapshot_date,
    read_universe_range,
)
from finance_agent.factors.constraints import ADMISSION_PANEL_LOOKBACK_DAYS
from finance_agent.factors.eval_engine import MarketPanel, build_panel_from_rows

# 面板进程内缓存：键 (resolved 库路径, dates 元组, 库 mtime_ns, size)，LRU 上限 4——
# 同批多次 query_factor_library（incident 053 的 50 倍塌陷根因）复用同一面板；
# 路径纳入键防止不同快照库同日期/同 mtime/size 碰撞（候选 3）。
_PANEL_CACHE: OrderedDict[tuple[Any, ...], MarketPanel] = OrderedDict()
_PANEL_CACHE_MAX = 4


def _resolve_db_path(snapshot_db_path: str | Path | None) -> Path:
    raw = Path(snapshot_db_path) if snapshot_db_path else _default_db_path()
    try:
        return raw.resolve()
    except OSError:
        return raw


def recent_trade_dates(snapshot_db_path: str | Path | None, *, as_of: str, limit: int) -> list[str]:
    """快照库中 ``≤ as_of`` 的最近 ``limit`` 个交易日（升序；无数据 → ``[]``）。"""
    normalized = _parse_date_param(as_of, param="as_of").isoformat()
    conn = _connect(snapshot_db_path)
    try:
        rows = conn.execute(
            "SELECT DISTINCT trade_date FROM market_snapshot WHERE trade_date <= ? "
            "ORDER BY trade_date DESC LIMIT ?",
            (normalized, limit),
        ).fetchall()
    finally:
        conn.close()
    return sorted(str(row[0]) for row in rows)


def load_panel(snapshot_db_path: str | Path | None, *, dates: Sequence[str]) -> MarketPanel:
    """区间一次读取快照行 → 单次构面板（harden-sqlite-connection-discipline ③）。

    逐日 N 连接收敛为单连接；并按 ``(resolved path, dates, 库 mtime_ns, size)``
    键控 LRU 缓存（``_PANEL_CACHE``，上限 ``_PANEL_CACHE_MAX``），同键重复加载零连接
    直返同一实例。消费者约定只读（缓存实例共享，调用方不得原地变异 fields）。
    任一请求日期无行 → ``SnapshotEmptyError``（保留逐日 fail-loud）。
    """
    date_list = list(dates)
    if not date_list:
        raise SnapshotEmptyError("面板日期序列为空")
    resolved_path = _resolve_db_path(snapshot_db_path)
    cache_key: tuple[Any, ...] = (str(resolved_path), tuple(date_list), None, None)
    try:
        stat = resolved_path.stat()
        cache_key = (str(resolved_path), tuple(date_list), stat.st_mtime_ns, stat.st_size)
    except OSError:
        cache_key = (str(resolved_path), tuple(date_list), None, None)
    cached = _PANEL_CACHE.get(cache_key)
    if cached is not None:
        _PANEL_CACHE.move_to_end(cache_key)
        return cached
    rows = read_universe_range(date_list[0], date_list[-1], db_path=resolved_path)
    frame = pd.DataFrame(rows)
    present_dates = set(frame["trade_date"].astype(str))
    missing = [d for d in date_list if d not in present_dates]
    if missing:
        # 逐日语义锚点：read_universe 对无行日期 fail-loud，不静默跳过
        raise SnapshotEmptyError(f"该日期无快照记录: {missing[0]}")
    panel = build_panel_from_rows(frame)
    _PANEL_CACHE[cache_key] = panel
    while len(_PANEL_CACHE) > _PANEL_CACHE_MAX:
        _PANEL_CACHE.popitem(last=False)
    return panel


def load_panel_window(
    snapshot_db_path: str | Path | None,
    *,
    as_of: str | None = None,
    limit: int = ADMISSION_PANEL_LOOKBACK_DAYS,
    min_days: int | None = None,
) -> MarketPanel:
    """快照库 → 准入面板（默认 ``ADMISSION_PANEL_LOOKBACK_DAYS`` 窗口，含深度下限）。

    fail loud：空库 / ``as_of`` 前无数据 / 深度不足 → ``ValueError``；默认要求窗口
    深度 ≥ ``limit``（可用 ``min_days`` 覆盖）。旧 ``monthly._panel_from_snapshot``
    包装此函数以保留既有 monkeypatch 面。
    """
    init_snapshot_db(snapshot_db_path)  # 幂等建表：空库读也确定（不抛 no such table）
    resolved = as_of
    if resolved is None:
        resolved = latest_snapshot_date(snapshot_db_path)
        if resolved is None:
            raise ValueError("快照库为空：无法构造因子准入面板（先跑 market_snapshot_daily）")
    else:
        resolved = _parse_date_param(resolved, param="as_of").isoformat()
    dates = recent_trade_dates(snapshot_db_path, as_of=resolved, limit=limit)
    if not dates:
        raise ValueError(f"快照库在 {resolved} 前无数据：无法构造因子准入面板")
    required = limit if min_days is None else min_days
    if len(dates) < required:
        raise ValueError(
            f"准入面板深度不足：可用 {len(dates)} 个交易日 < 下限 {required}"
            "（先补历史回填：scripts/backfill_market_snapshot.py）"
        )
    return load_panel(snapshot_db_path, dates=dates)
