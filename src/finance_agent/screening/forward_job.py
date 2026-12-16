"""L2 前向记账日频作业（add-l2-forward-scorecard）。

职责边界：

- **只读**快照库（``?mode=ro``，前复权收盘）与 screening 库的分布/记账表；
- 纯计算在 ``screening.forward``（无时钟、无 IO），本模块只做编排与落库；
- 不调 LLM、不改打分/池/批次语义。

幂等：逐日逐档逐 horizon upsert；重复运行覆盖同键行。失败语义：单日异常上抛
（``run_job`` 记 failed），单日行先在内存算完再一次性 upsert（不写部分行）。
"""

from __future__ import annotations

import logging
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from finance_agent.data.snapshot import read_close_qfq_map, read_trade_date_axis
from finance_agent.screening.forward import (
    ARREARS_TRADING_DAYS,
    compute_day_scorecard,
    missing_horizons,
)
from finance_agent.screening.store import (
    POOLS,
    list_score_distribution,
    list_score_distribution_dates,
    upsert_forward_scorecard,
)
from finance_agent.screening.verdict_forward import run_pool_verdict_forward

_logger = logging.getLogger(__name__)
_TZ = ZoneInfo("Asia/Shanghai")


def run_l2_forward_scorecard(
    *,
    db_path: str | Path | None = None,
    snapshot_db_path: str | Path | None = None,
    as_of: str | None = None,
    arrears_days: int = ARREARS_TRADING_DAYS,
) -> dict[str, Any]:
    """对最近 ``arrears_days`` 个有打分分布的交易日记账；返回作业摘要。

    ``as_of`` 缺省 = 今日（Asia/Shanghai）——日期轴由快照表实际行封顶，故「今日
    收盘尚不可得」自动降级为「昨日可算的 horizon」。``pending`` = 因 t+h 超出
    快照轴而跳过的 ``(date, pool, horizon)`` 数（未到期，后续回补）。
    """
    if isinstance(arrears_days, bool) or not isinstance(arrears_days, int) or arrears_days < 1:
        raise ValueError(f"arrears_days 必须是正整数: {arrears_days!r}")
    # 13.x：同批为池分析裁决前向记账补算 fwd_t1/t5/t20（无新分布日也照跑，幂等）
    verdict_backfill = run_pool_verdict_forward(
        db_path=db_path, snapshot_db_path=snapshot_db_path, as_of=as_of
    )
    verdict_rows_updated = int(verdict_backfill.get("rows_updated", 0))
    dates = list_score_distribution_dates(limit=arrears_days, db_path=db_path)
    if not dates:
        return {
            "distribution_dates": 0,
            "dates_written": 0,
            "rows_written": 0,
            "pending": 0,
            "verdict_rows_updated": verdict_rows_updated,
        }

    end = as_of or datetime.now(_TZ).date().isoformat()
    axis = read_trade_date_axis(dates[-1], end, db_path=snapshot_db_path)
    closes = read_close_qfq_map(axis, db_path=snapshot_db_path) if axis else {}
    computed_at = datetime.now(_TZ).replace(microsecond=0).isoformat()

    dates_written = 0
    rows_written = 0
    pending = 0
    for trade_date in dates:
        day_rows: list[dict[str, Any]] = []
        for pool in POOLS:
            distribution_rows = list_score_distribution(trade_date, db_path=db_path, pool=pool)
            if not distribution_rows:
                continue
            pending += len(missing_horizons(trade_date, axis))
            day_rows.extend(
                compute_day_scorecard(
                    trade_date=trade_date,
                    pool=pool,
                    distribution=[
                        (row["symbol"], row["composite_score"]) for row in distribution_rows
                    ],
                    close_by_date=closes,
                    trade_dates=axis,
                )
            )
        if not day_rows:
            continue
        for row in day_rows:
            row["computed_at"] = computed_at
        rows_written += upsert_forward_scorecard(day_rows, db_path=db_path)
        dates_written += 1

    summary = {
        "distribution_dates": len(dates),
        "dates_written": dates_written,
        "rows_written": rows_written,
        "pending": pending,
        "verdict_rows_updated": verdict_rows_updated,
    }
    _logger.info("L2 前向记账完成: %s", summary)
    return summary
