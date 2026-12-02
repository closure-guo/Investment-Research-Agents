"""全市场日频行情快照日批编排（add-market-snapshot T6）。

编排顺序钉死（顺序本身是防错设计，不得自行调整）：

1. 解析 ``trade_date``（缺省 = 北京时区今天）与 ``client``（缺省 ``AKShareClient``）；
2. 日历守卫（D4）：拉全历史交易日历；``trade_date`` 不在日历内 → 返回
   ``{"skipped": "non_trading_day", ...}`` 且**不触碰 meta**；日历不可得时，
   显式传入日期 → 继续跑（摘要 ``calendar="unavailable"``），未显式传入 → 抛错；
3. spot 拉取（``fetch_market_spot``，一次全市场，禁止逐票循环）：双源皆败 →
   65s 冷却后同 run 重试一轮（有界，issue #602）；仍败 → 抛错（消息含源级
   失败明细：源名/形态/尝试次数，流入 job_runs.error 与 meta.last_error）；
4. 读上一交易日行（``latest_snapshot_date(before=trade_date)``）与证券主表。
   同日重跑必须取**严格早于**当日的行：拿当日已写行当 rebase 基准会把
   ``k = 昨收 / 当日收盘`` 误判成复权事件，二次复权整段历史 qfq；
5. D1 rebase：``compute_rebase_factors`` → 逐票 ``apply_rebase``，并同步更新
   内存 prev 行的 ``close_qfq``（本轮合成停牌行要承载复权后的基准）；
6. ``build_snapshot_rows``（D2 合成 + D3 状态位）→ ``write_snapshot_rows``（幂等）；
7. master 刷新：名单为空或每周一 → ``fetch_listing_info`` + upsert，并在**同一分支**
   同频抓取退市清单（``fetch_delist_lists`` + ``upsert_delisted_masters``，
   add-microcap-lane-guardrails）；随后对 ``industry_l1`` 为空的代码增量补抓行业
   （``_refresh_missing_industry``，≤50 只/次，extend-factor-library-coverage §8）。
   任一拉取失败只 WARN，不失败整批；
8. 成功 meta：``last_success_date`` / ``last_attempt_at`` / ``trade_calendar``
   （本次拉到才写）与清 ``last_error``/``last_error_date`` 合并为**一次**
   ``set_meta_many(..., delete_keys=...)``（单事务「先删后写」，无中间态）；
9. 失败路径：2–8 任一步异常 → 写 ``last_error``/``last_error_date``/
   ``last_attempt_at`` 后**重抛**（交 ops ``run_job`` 记 failed、scheduler 重试；
   重试成功则 meta 被成功路径覆盖）。

``MARKET_SNAPSHOT_SCHEDULE`` 是 ops 注册表（``outcome/ops/jobs.py`` 的
``SCHEDULES``）与 scheduler 共用的 cron 规格。旁路铁律：本模块只抛错、不吞错。
"""

from __future__ import annotations

import json
import logging
import os
import time
from datetime import date, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from finance_agent.data.akshare_client import AKShareClient
from finance_agent.data.snapshot import (
    SnapshotError,
    _parse_date_param,
    apply_rebase,
    build_snapshot_rows,
    compute_rebase_factors,
    get_security_master,
    latest_snapshot_date,
    read_universe,
    set_meta_many,
    update_security_master_industry,
    upsert_delisted_masters,
    upsert_security_master,
    write_snapshot_rows,
)

logger = logging.getLogger(__name__)

_BEIJING_TZ = ZoneInfo("Asia/Shanghai")

# 成功路径一次删清的失败标记键（D5 靠 last_error_date 判定当日告警）
_ERROR_META_KEYS: tuple[str, ...] = ("last_error", "last_error_date")

# ops 注册表 / scheduler 共用的 cron 规格：工作日 15:31（A 股收盘后），逐字钉死。
# 错峰裁定（issue #602）：15:30:00 整点为全市场拉取峰值（东财封禁后恒走新浪，
# 新浪限频致首跑五连败），catchup 五例「15:31+ 必成」= 实证成功时槽。选 15:31
# 而非 issue 候选的 15:33/抖动，因级联约束：首轮失败 + 同 run 65s 重试最坏完成
# ~15:34，MUST 早于 regime_daily（15:35 读快照库）；15:33 起跑最坏 ~15:35:40
# 会撞上。抖动会破坏确定性，不取。
MARKET_SNAPSHOT_SCHEDULE: dict[str, Any] = {
    "day_of_week": "mon-fri",
    "hour": 15,
    "minute": 31,
    "timezone": "Asia/Shanghai",
}

# spot 双源皆败后的同 run 重试冷却秒数（issue #602 候选②：复用 catchup 已证
# 有效的 60s 冷却节奏 + 余量，把自愈从「下一跳 catchup」提前到「同 run 内」；
# 每 run 有界一轮）。env 可覆盖（测试置 0；生产调参不必重启式改码）。
_SPOT_RETRY_DELAY_S = float(os.getenv("MARKET_SNAPSHOT_SPOT_RETRY_DELAY_S", "65"))


def _spot_failure_detail(client: Any) -> str:
    """源级失败明细 → 错误消息片段（issue #602 候选③）。

    读 ``client.last_spot_failure``（fetch_market_spot 双源皆败时留痕），拼成
    「东财: <形态>×<次数>；新浪: <形态>×<次数>」；客户端无留痕（旧 stub 等）
    降级为「明细不可得」。该消息经 run_job 落 ``job_runs.error``、经批失败
    路径落 ``meta.last_error``——两者均为 D5 告警读取面。
    """
    trace = getattr(client, "last_spot_failure", None) or {}
    parts = []
    for source, label in (("eastmoney", "东财"), ("sina", "新浪")):
        entry = trace.get(source)
        if entry:
            parts.append(f"{label}: {entry.get('error', '未知')}×{entry.get('attempts', '?')}")
    return "；".join(parts) if parts else "明细不可得"


# 行业增量补抓上限（只/次；主表刷新时对 industry_l1 为空的代码补抓，
# 避免一次性打满东财/cninfo。extend-factor-library-coverage §8）
_INDUSTRY_REFRESH_LIMIT = 50


def _refresh_missing_industry(client: Any, db_path: str | Path | None) -> str:
    """主表刷新分支：对缺行业（``industry_l1`` 空）的在册代码增量补抓。

    优先申万一级批量映射（add-sw-industry-source）：映射可用时只补映射内的代码，
    映射未覆盖的代码保持空值（MUST NOT 回落到另一套分类体系）；仅当批量映射整体
    取数失败（异常或空图）时，才回落既有 cninfo 逐票路径。任一步失败只 WARN，
    MUST NOT 因行业缺失让日批失败。返回状态供摘要 ``industry``：``refreshed``
    （有写回）/``skipped``（无可补或无行业产出）/``failed``（取数全败或写回失败）。
    """
    try:
        master = get_security_master(db_path=db_path)
    except Exception as e:  # noqa: BLE001 - 旁路数据不可读不拖垮日批
        logger.warning("行业补抓：主表不可读，本次跳过: %s", e)
        return "failed"
    missing_all = [
        code
        for code, row in master.items()
        if not str(row.get("industry_l1") or "").strip()
        and not str(row.get("delist_date") or "").strip()
        and not code.startswith(("900", "200"))
    ]
    if not missing_all:
        return "skipped"
    missing = missing_all[:_INDUSTRY_REFRESH_LIMIT]

    sw_mapping: dict[str, str] = {}
    fetch_sw = getattr(client, "fetch_industry_map_sw", None)
    if fetch_sw is not None:
        try:
            sw_mapping = fetch_sw() or {}
        except Exception as e:  # noqa: BLE001 - 批量源失败回落逐票
            logger.warning("申万行业映射取数失败，回落逐票: %s", e)
    if sw_mapping:
        mapping = {
            code: value.strip()
            for code in missing
            if isinstance(value := sw_mapping.get(code), str) and value.strip()
        }
        if not mapping:
            # 映射可用但缺这些代码：保持空值，不混入另一套分类
            return "skipped"
        try:
            update_security_master_industry(mapping, db_path=db_path)
        except Exception as e:  # noqa: BLE001 - 写回失败不拖垮日批
            logger.warning("行业补抓写回失败：本次跳过: %s", e)
            return "failed"
        return "refreshed"

    # 批量源整体不可用：回落既有 cninfo 逐票路径
    mapping = {}
    failures = 0
    for code in missing:
        try:
            info = client.fetch_industry(code) or {}
        except Exception as e:  # noqa: BLE001 - 单只失败不中断批量
            failures += 1
            logger.warning("行业补抓失败(code=%s)：本次跳过: %s", code, e)
            continue
        industry = info.get("industry") if isinstance(info, dict) else None
        if isinstance(industry, str) and industry.strip():
            mapping[code] = industry.strip()
    if not mapping:
        return "failed" if failures else "skipped"
    try:
        update_security_master_industry(mapping, db_path=db_path)
    except Exception as e:  # noqa: BLE001 - 写回失败不拖垮日批
        logger.warning("行业补抓写回失败：本次跳过: %s", e)
        return "failed"
    return "refreshed"


def run_market_snapshot_batch(
    trade_date: str | None = None,
    *,
    client: AKShareClient | None = None,
    db_path: str | Path | None = None,
) -> dict[str, Any]:
    """跑一轮全市场日批，返回摘要 dict（编排顺序见模块 docstring）。

    摘要键：``trade_date`` / ``written`` / ``rebased``（发生复权的票数）/
    ``suspended``（合成停牌行数）/ ``master``（``refreshed``|``skipped``）/
    ``delist_master``（``refreshed``|``skipped``）/ ``industry``（行业补抓
    ``refreshed``|``skipped``|``failed``）/
    ``calendar``（``ok``|``unavailable``）/ ``spot_source``（实际生效 spot 源
    ``eastmoney``|``sina``；客户端未上报 → None）/ ``spot_retry``（spot 双源
    失败后同 run 重试命中 → true；首轮成功 → false）/ ``rebase_skipped_gap``
    （#624：历史行非上一交易日 → 整体跳过复权重算，宁漏不腐）；非交易日返回
    ``{"trade_date", "skipped": "non_trading_day", "written": 0, "rebased": 0,
    "suspended": 0}``。
    """
    explicit_date = trade_date is not None
    if trade_date is None:
        trade_date = datetime.now(_BEIJING_TZ).date().isoformat()
    else:
        # 与读取路径同一严格解析器：非规范日期会让日历比对/落库静默错位
        trade_date = _parse_date_param(trade_date, param="trade_date").isoformat()
    client = client or AKShareClient()
    try:
        calendar = client.fetch_trade_calendar()
        if calendar is None:
            if not explicit_date:
                raise SnapshotError("交易日历不可得")
            calendar_state = "unavailable"
        else:
            calendar_state = "ok"
            if trade_date not in calendar:
                # D4：非交易日不写行、不碰 meta（status 仍 ok）
                return {
                    "trade_date": trade_date,
                    "skipped": "non_trading_day",
                    "written": 0,
                    "rebased": 0,
                    "suspended": 0,
                }

        spot = client.fetch_market_spot()
        spot_retry = False
        if spot is None:
            # issue #602 候选②：双源皆败不立即 fail——65s 冷却（catchup 已证节奏
            # + 余量）后同 run 重试一轮，把自愈从「下一跳 catchup」提前进来
            logger.warning(
                "全市场 spot 首轮失败，%.0fs 冷却后同 run 内重试一轮",
                _SPOT_RETRY_DELAY_S,
            )
            time.sleep(_SPOT_RETRY_DELAY_S)
            spot_retry = True
            spot = client.fetch_market_spot()
        if spot is None:
            raise SnapshotError(
                "全市场行情拉取失败（同 run 重试 1 轮后仍双源皆败；"
                f"{_spot_failure_detail(client)}）"
            )
        # add-market-data-fallback：实际生效源如实入摘要（eastmoney|sina；客户端未上报 → None）
        spot_source = getattr(client, "last_spot_source", None)

        last_date = latest_snapshot_date(db_path, before=trade_date)
        prev_rows = (
            {row["code"]: row for row in read_universe(last_date, db_path=db_path)}
            if last_date
            else {}
        )
        master = get_security_master(db_path)

        # issue #624：跨交易日缺口补跑守卫——上一交易日的行不在库时，昨收与
        # 「最近一条历史行」的价格差是**跨日涨跌**而非除权信号。2026-11-16 漏跑、
        # 11-17 补跑曾把 k=昨收/11-13 行误判为除权，≤11-13 全部历史被乘当日涨跌
        # （全市场 5522 只零反例）。契约：日历可得且 last_date ≠ 上一交易日 →
        # 整体跳过 rebase（宁漏不腐，真实除权漏计只影响单票且可由后续源修复）；
        # 日历不可得（显式日期路径）时无法判定，保持现行为并在摘要留痕
        # calendar=unavailable。
        rebase_gap_skipped = False
        if calendar and last_date:
            prior_days = [day for day in calendar if day < trade_date]
            expected_prev = prior_days[-1] if prior_days else None
            if expected_prev is not None and last_date != expected_prev:
                rebase_gap_skipped = True
                logger.warning(
                    "快照历史存在缺口（last_snapshot=%s ≠ 上一交易日 %s）："
                    "跳过本轮 rebase（跨缺口价格差不是除权信号，#624）",
                    last_date,
                    expected_prev,
                )
        factors = {} if rebase_gap_skipped else compute_rebase_factors(spot, prev_rows)
        for code, factor in factors.items():
            apply_rebase(code, factor, trade_date, db_path=db_path)
            prev = prev_rows[code]
            # 同步内存基准：本轮合成停牌行承载复权后的 close_qfq
            prev["close_qfq"] = round(float(prev["close_qfq"]) * factor, 4)

        rows = build_snapshot_rows(
            trade_date=trade_date, spot=spot, prev_rows=prev_rows, master=master
        )
        written = write_snapshot_rows(trade_date, rows, db_path=db_path)

        master_state = "skipped"
        delist_state = "skipped"
        industry_state = "skipped"
        if not master or date.fromisoformat(trade_date).weekday() == 0:
            listing = client.fetch_listing_info()
            if listing:
                upsert_security_master(listing, db_path=db_path)
                master_state = "refreshed"
            else:
                logger.warning("主表刷新失败(trade_date=%s)：沿用既有名单", trade_date)
            # add-microcap-lane-guardrails：退市清单与上市清单**同频**刷新（同一分支）。
            # 失败只 WARN 不失败整批——缺退市数据时小票通道门禁保持 observation_only，
            # 快照/主档日批照常可用（口径见 metrics.md §1.16）。
            try:
                delisted = client.fetch_delist_lists()
            except Exception as e:  # noqa: BLE001 - 明细类数据缺失不拖垮日批
                logger.warning("退市清单拉取异常(trade_date=%s)：本次跳过: %s", trade_date, e)
                delisted = []
            if delisted:
                upsert_delisted_masters(delisted, db_path=db_path)
                delist_state = "refreshed"
            else:
                logger.warning("退市清单拉取失败/空(trade_date=%s)：沿用既有退市数据", trade_date)
            # extend-factor-library-coverage §8：行业列增量补抓（best-effort）
            industry_state = _refresh_missing_industry(client, db_path)

        meta = {
            "last_success_date": trade_date,
            "last_attempt_at": datetime.now(_BEIJING_TZ).isoformat(),
        }
        if calendar is not None:
            meta["trade_calendar"] = json.dumps(calendar)
        # 单次调用内「先删失败标记、后写成功键」（同一事务）：不得分两步提交，
        # 否则中间态会让 D5 在成功已写入后继续按 last_error_date 告警
        set_meta_many(meta, db_path=db_path, delete_keys=_ERROR_META_KEYS)

        return {
            "trade_date": trade_date,
            "written": written,
            "rebased": len(factors),
            "suspended": sum(1 for row in rows if row.get("is_suspended") == 1),
            "master": master_state,
            "delist_master": delist_state,
            "industry": industry_state,
            "calendar": calendar_state,
            "spot_source": spot_source,
            "spot_retry": spot_retry,
            "rebase_skipped_gap": rebase_gap_skipped,
        }
    except Exception as exc:  # noqa: BLE001 - 失败标记后重抛，交 ops/scheduler 处置
        try:
            set_meta_many(
                {
                    "last_error": f"{type(exc).__name__}: {exc}",
                    "last_error_date": datetime.now(_BEIJING_TZ).date().isoformat(),
                    "last_attempt_at": datetime.now(_BEIJING_TZ).isoformat(),
                },
                db_path=db_path,
            )
        except Exception:  # noqa: BLE001 - 告警落库失败只记日志，不得盖住真错误
            logger.exception("快照失败标记落库失败")
        raise
