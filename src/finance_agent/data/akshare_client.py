"""AKShare API 封装 — 数据拉取 + 年报过滤 + 缺失值处理。

接口：
- fetch_balance_sheet(stock_code, years=5) → DataFrame
- fetch_income_statement(stock_code, years=5) → DataFrame
- fetch_cash_flow(stock_code, years=5) → DataFrame
- fetch_indicators(stock_code, start_year) → DataFrame
- fetch_industry(stock_code) → dict
- fetch_stock_quote(stock_code) → dict
- fetch_peer_data(stock_codes) → DataFrame

数据降级：三大报表缺失 → 抛异常；其他缺失 → 标记 N/A。
"""

from __future__ import annotations

import json
import logging
import re
import time
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FuturesTimeoutError
from datetime import date, datetime, timedelta
from typing import Any, TypeGuard, cast

import akshare as ak
import pandas as pd
import requests

from finance_agent.data.cache import get_shared_cache


def _safe_float(val, default=None):
    """宽容数值解析（charts._safe_float 同语义）：None/非法/NaN → default。"""
    try:
        v = float(val)
    except (TypeError, ValueError):
        return default
    if v != v:  # NaN
        return default
    return v


logger = logging.getLogger(__name__)

_SINA_MAX_RETRIES = 2
_SINA_RETRY_DELAY = 2
_AK_TIMEOUT = 15  # 单次 AKShare 调用超时秒数
_AK_MAX_RETRIES = 3  # 通用 AKShare 调用重试次数（应对 RemoteDisconnected 限频）
_AK_RETRY_DELAY = 1.5  # 重试退避秒数

# 结算/回测取数的复权口径（delta add-backtest-leakage-controls）。
# 前复权（qfq，fetch_kline 默认）随最新除权事件整体重算历史价，回填历史时点会引入
# 未来信息（as-of 不保真）；后复权（hfq）历史价 = 当时真实成交价，故结算与回测
# 统一显式传 hfq。管线分析输入（nodes/fetch.py）保持默认 qfq 不动。
# 结算口径消费 seam：outcome 域一律经 data/market_caliber.settlement_series 取数
# （C3：口径决策从调用方收回），本常量保留为 hfq 值的单一字面源
SETTLEMENT_ADJUST = "hfq"


def _tag_last_bar(df: pd.DataFrame) -> pd.DataFrame:
    """把末根 bar 日期写入 ``df.attrs["last_bar_date"]``（issue #623）。

    K 线回退链（东财→新浪→腾讯）任一源成功即返回，逐股出 bar 有先后，回退
    帧可能止于昨收（2026-11-24 688297 实证）。消费方（``nodes/fetch`` 的新鲜度
    守卫）需要可判定的末根日期标记。在列名归一化**之后**调用，rename/排序不
    影响结果；缺日期列/空帧/任何异常静默跳过——标注失败不得影响取数主链。
    """
    try:
        series = df.get("日期")
        if series is not None and len(series):
            df.attrs["last_bar_date"] = str(series.iloc[-1])[:10]
    except Exception:  # noqa: BLE001 - 标注是旁路信息，不干扰取数
        logger.debug("末根 bar 日期标注失败（忽略）", exc_info=True)
    return df


def _call_ak(func, *args, failure_sink: dict[str, Any] | None = None, **kwargs):
    """带超时 + 重试的 AKShare 调用包装。

    超时或连接异常（含 RemoteDisconnected 限频）时重试，全部失败返回 None。
    连接级不可达（Network is unreachable / Connection refused）不重试——
    该类错误在单次调用的秒级窗口内不会自愈，重试只产生纯等待与日志噪声
    （CI 断网窗口曾 60 次 Errno 101 × 线性退避把 stub 套件拖过 25m 墙钟，
    issue #246）；跨调用的恢复由调用方冷却（60s）承担。

    ``failure_sink``（可选）：失败时上报末次失败明细 ``{func, error, attempts}``
    （每轮 attempt 覆盖，最终态=末次尝试）；成功不写——调用方据此拼装可判读
    的错误消息（issue #602：快照双源皆败时 D5 告警须能读到源级明细）。
    不传 sink 时行为与旧版完全一致（现有调用点零改动）。

    注意：不能用 `with ThreadPoolExecutor(...) as pool`（退出时 shutdown(wait=True)
    会无限等待卡死的 AKShare 线程，超时形同虚设，泄漏线程打满 executor 池）。
    超时后 shutdown(wait=False, cancel_futures=True) 立即释放，卡死线程自然消亡。
    """
    for attempt in range(1, _AK_MAX_RETRIES + 1):
        pool = ThreadPoolExecutor(max_workers=1)
        future = pool.submit(func, *args, **kwargs)
        try:
            result = future.result(timeout=_AK_TIMEOUT)
            pool.shutdown(wait=False)
            return result
        except FuturesTimeoutError:
            # 超时：不等待卡死线程（wait=False），取消其未来任务，释放 executor
            pool.shutdown(wait=False, cancel_futures=True)
            logger.warning(
                "AKShare 调用超时 (%ds): %s (attempt %d/%d)",
                _AK_TIMEOUT,
                getattr(func, "__name__", str(func)),
                attempt,
                _AK_MAX_RETRIES,
            )
            if failure_sink is not None:
                failure_sink.update(
                    {
                        "func": getattr(func, "__name__", str(func)),
                        "error": "TimeoutError",
                        "attempts": attempt,
                    }
                )
        except Exception as e:
            pool.shutdown(wait=False, cancel_futures=True)
            if failure_sink is not None:
                failure_sink.update(
                    {
                        "func": getattr(func, "__name__", str(func)),
                        "error": type(e).__name__,
                        "attempts": attempt,
                    }
                )
            if _is_connection_unreachable(e):
                logger.error(
                    "AKShare 连接不可达（不重试）: %s: %s",
                    getattr(func, "__name__", str(func)),
                    type(e).__name__,
                )
                return None
            # 捕获 RemoteDisconnected / ConnectionError 等网络异常，重试而非直接抛出
            logger.warning(
                "AKShare 调用异常: %s: %s (attempt %d/%d)",
                getattr(func, "__name__", str(func)),
                type(e).__name__,
                attempt,
                _AK_MAX_RETRIES,
            )
        if attempt < _AK_MAX_RETRIES:
            time.sleep(_AK_RETRY_DELAY * attempt)  # 线性退避
    logger.error(
        "AKShare 调用全部失败 (%d 次): %s",
        _AK_MAX_RETRIES,
        getattr(func, "__name__", str(func)),
    )
    return None


def _is_connection_unreachable(exc: BaseException) -> bool:
    """连接级不可达判别：网络不可达 / 拒绝连接（含 cause 链上的底层 OSError）。"""
    for e in [exc, *(_walk_causes(exc))]:
        if isinstance(e, (ConnectionRefusedError, OSError)) and getattr(e, "errno", None) in (
            101,
            111,
            113,
        ):
            return True
        msg = str(e)
        if "Network is unreachable" in msg or "Connection refused" in msg:
            return True
    return False


def _walk_causes(exc: BaseException):
    seen = set()
    cur = exc.__cause__ or exc.__context__
    while cur is not None and id(cur) not in seen:
        seen.add(id(cur))
        yield cur
        cur = cur.__cause__ or cur.__context__


def _sina_report(stock: str, symbol: str) -> pd.DataFrame:
    """Call stock_financial_report_sina with retry - the Sina API is flaky."""
    for attempt in range(1, _SINA_MAX_RETRIES + 1):
        df = _call_ak(ak.stock_financial_report_sina, stock=stock, symbol=symbol)
        if df is not None and not df.empty:
            return cast(pd.DataFrame, df)
        logger.warning("Sina API returned empty for %s/%s (attempt %d)", stock, symbol, attempt)
        if attempt < _SINA_MAX_RETRIES:
            time.sleep(_SINA_RETRY_DELAY)
    raise RuntimeError(f"新浪财经接口连续 {_SINA_MAX_RETRIES} 次无响应，请稍后再试")


# AKShare 返回中文列名，下游使用英文 key，在此做映射。
_QUOTE_KEY_MAP = {
    "名称": "name",
    "代码": "code",
    "最新价": "price",
    "涨跌幅": "pct_change",
    "总市值": "market_cap",
    "市盈率-动态": "PE",
    "市盈率-静态": "PE_static",
    "市盈率-TTM": "PE_ttm",
    "市净率": "PB",
}

# 行业 PE 接口列名映射
_INDUSTRY_PE_KEY_MAP = {
    "行业名称": "industry_name",
    "静态市盈率-算术平均": "avg_pe",
    "静态市盈率-中位数": "median_pe",
    "静态市盈率-加权平均": "weighted_pe",
    "公司家数": "company_count",
}

_INDUSTRY_KEY_MAP = {
    "公司名称": "name",
    "股票简称": "name",
    "股票名称": "name",
    "公司简称": "name",
    "行业": "industry",
}

# 指数成分接口列名（2026-09-23 实测，akshare 1.18.94）：
#   中证官网 ak.index_stock_cons_csindex → '成分券代码' / '成分券名称'
#   东财回退 ak.index_stock_cons        → '品种代码' / '品种名称'
_CONSTITUENT_CODE_COLS = ("成分券代码", "品种代码", "代码")
_CONSTITUENT_NAME_COLS = ("成分券名称", "品种名称", "名称", "股票名称", "股票简称")

# 腾讯 qt.gtimg.cn 单标的行情串字段位序（2026-10-01 金样本 sh688072 实抓钉死，
# update-quote-primary-source）。field 39 市盈率为 TTM 口径——腾讯无静态 PE，
# 按 delta spec MUST NOT 进入 quote 输出（PE 推导留给 compute derived_ttm）。
_TENCENT_FIELD_IDX: dict[str, int] = {
    "name": 1,
    "code": 2,
    "price": 3,
    "change": 31,
    "pct_change": 32,
    "high": 33,
    "low": 34,
    "turnover_rate": 38,
    "float_market_cap": 44,  # 亿
    "market_cap": 45,  # 亿
    "PB": 46,
}
# 亿 → 元归一字段（quote 层统一元契约，前端 Charts /1e8 显示「亿」）
_TENCENT_YI_FIELDS = frozenset({"float_market_cap", "market_cap"})
# 关键字段缺失即视为主源失败（触发回退）
_TENCENT_REQUIRED = ("price", "market_cap")
# 腾讯批量行情（市值兜底链）：≤100 码/批（URL 长度与限流折中）
_TENCENT_BATCH_CHUNK = 100
# 批间小睡（防限流；测试 monkeypatch 置 0）
_TENCENT_BATCH_SLEEP_S = 0.2
# 批量请求超时（码多、串长于单标的，放宽于单标的 10s）
_TENCENT_BATCH_TIMEOUT_S = 20
# 单批尝试次数：56 批连发时实测偶发 SSL EOF / RemoteDisconnected；
# 首批失败即整批放弃会让 regime 日批假性 cap_data_missing
_TENCENT_BATCH_ATTEMPTS = 3
# 单批重试间隔（测试 monkeypatch 置 0）
_TENCENT_BATCH_RETRY_SLEEP_S = 0.5


def _add_prefix(code: str) -> str:
    """给股票代码加 sh/sz/bj 前缀（报表链消费方共享；issue #397）。"""
    if code.startswith(("sh", "sz", "bj")):
        return code
    if code.startswith("92"):  # 北交所 92 新号段（须先于 9 分支，900xxx 沪 B 仍走 sh）
        return f"bj{code}"
    if code.startswith(("6", "9")):
        return f"sh{code}"
    return f"sz{code}"


def _normalize_col_name(name: object) -> str:
    """列名归一化：去除全部空白变体（半角/全角空格、不可见空白）。"""
    return re.sub(r"\s+", "", str(name))


# 归母口径列的列名候选（归一化后精确匹配）。覆盖新浪新旧模板与
# 银行/制造业措辞差异；列位映射见 _LEGACY_POSITION_MAP（仅作回退）。
_PARENT_COL_CANDIDATES: dict[str, tuple[str, ...]] = {
    "归母净利润": (
        "归属于母公司所有者的净利润",
        "归属于母公司的净利润",
        "归属于母公司股东的净利润",
        "归属于母公司股东的利润",
    ),
    "归母所有者权益": (
        "归属于母公司股东权益合计",
        "归属于母公司的股东权益合计",
        "归属于母公司股东的权益合计",
        "归属于母公司股东的权益",
        "归属于母公司股东权益",
        "归属于母公司所有者权益合计",
        "归属于母公司所有者的权益",
        "归属于母公司股东的所有者权益",
        "归属于母公司所有者权益",
    ),
}
# 遗留列位回退：基于新浪接口旧版稳定列序（制造业模板），
# 仅当列名归一化无法命中时使用（编码损坏场景）。
# 按报表类型标定（issue #238 上游归因）：50 是制造业「利润表」的归母净利润
# 列位、137 是制造业「资产负债表」的归母权益列位——两表列位互不可用，
# 跨表套用会把券商资产负债表第 50 列「资产总计」吞成「归母净利润」
# （601066 六跑资产序列全 None 事故根因）。statement 未声明时不回退。
_LEGACY_POSITION_MAP: dict[str, dict[int, str]] = {
    "利润表": {50: "归母净利润"},
    "资产负债表": {137: "归母所有者权益"},
}

# ── add-market-snapshot T5：快照取数包装的列名候选与归一工具 ─────────────────
# 上市清单接口列名候选（沪/深/北接口列名不同，归一化后精确匹配，容忍空白变体）
_LISTING_CODE_COLS = ("A股代码", "证券代码", "股票代码", "代码")
_LISTING_NAME_COLS = ("A股简称", "证券简称", "股票简称", "简称", "名称")
_LISTING_DATE_COLS = ("A股上市日期", "上市日期", "上市时间")
# 沪市三块板分别拉取（stock_info_sh_name_code 的 symbol 变体）
_SH_LISTING_BOARDS = ("主板A股", "主板B股", "科创板")


def _pick_col(df: pd.DataFrame, candidates: tuple[str, ...]) -> str | None:
    """按候选列名（归一化后精确匹配）取实际列名；无命中 → None。"""
    norm_to_actual = {_normalize_col_name(c): str(c) for c in df.columns}
    for cand in candidates:
        actual = norm_to_actual.get(_normalize_col_name(cand))
        if actual is not None:
            return actual
    return None


def _norm_six_digit_code(value) -> str | None:
    """代码归一为 6 位字符串（float 整数值去 ".0"）；缺失/非数字 → None。"""
    if value is None:
        return None
    if isinstance(value, float):
        if value != value:  # NaN
            return None
        if value.is_integer():
            value = int(value)
    text = str(value).strip()
    if not text or not text.isdigit():
        return None
    return text.zfill(6)


def _norm_date_iso(value) -> str | None:
    """上市日期归一 ``YYYY-MM-DD``：date/datetime/str（含 8 位与斜杠串）；缺失 → None。"""
    if value is None:
        return None
    try:
        if pd.isna(value):  # NaN / NaT / pd.NA 标量
            return None
    except (TypeError, ValueError):
        pass
    if isinstance(value, datetime):  # datetime 是 date 子类，先判
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    text = str(value).strip()
    if not text:
        return None
    digits = text.replace("-", "").replace("/", "")
    if len(digits) == 8 and digits.isdigit():
        return f"{digits[:4]}-{digits[4:6]}-{digits[6:]}"
    try:
        return date.fromisoformat(text).isoformat()
    except ValueError:
        return None


# ── add-event-driven-lane：业绩预告（东财 stock_yjyg_em，按报告期）─────────────
# 列名映射（本机 akshare 1.18.94 实测）：股票代码→code / 股票简称→name /
# 预测指标→口径过滤（只取归母净利润行）/ 业绩变动→幅度区间文本 /
# 业绩变动幅度→单值兜底 / 预告类型→forecast_type（源取值原样）/ 公告日期→announce_date。
_FORECAST_CODE_COL = "股票代码"
_FORECAST_NAME_COL = "股票简称"
_FORECAST_INDICATOR_COL = "预测指标"
_FORECAST_TYPE_COL = "预告类型"
_FORECAST_TEXT_COL = "业绩变动"
_FORECAST_MAGNITUDE_COL = "业绩变动幅度"
_FORECAST_ANNOUNCE_COL = "公告日期"
# 取数口径：归母净利润行（源含营业收入/每股收益/扣非等多指标行；与全库报表归母口径一致）
_FORECAST_INDICATOR = "归属于上市公司股东的净利润"
_FORECAST_SOURCE = "eastmoney"
# 幅度区间解析：「同比上年 增长|变动|下降|减少 A[%] 至|到|- B[%]」；方向词定符号
_FORECAST_RANGE_RE = re.compile(
    r"同比上年(增长|变动|下降|减少)[:：]?\s*([-+]?\d+(?:\.\d+)?)\s*%"
    r"\s*(?:至|到|~|-)\s*([-+]?\d+(?:\.\d+)?)\s*%"
)
_FORECAST_SINGLE_RE = re.compile(r"同比上年(增长|变动|下降|减少)[:：]?\s*([-+]?\d+(?:\.\d+)?)\s*%")
# 方向词 → 符号：下降/减少 取负（源文本的百分数为正数，符号由方向词承载）
_FORECAST_NEGATIVE_DIRECTIONS = ("下降", "减少")
# 季度报告期（月, 日）
_QUARTER_ENDS: tuple[tuple[int, int], ...] = ((3, 31), (6, 30), (9, 30), (12, 31))

# ── add-convertible-bond-coverage：可转债标的/行情/条款事件 ──────────────────────
# 列名映射（本机 akshare 1.18.94 实测，2026-10-18；口径见 docs/evals/metrics.md §1.17）：
# bond_zh_cov：债券代码→code / 债券简称→name / 正股代码→stock_code / 转股价→convert_price
#   （元）/ 转股溢价率→premium_rate（**%**，原样不除 100）；**该源无剩余规模列** →
#   master 的 remain_scale 恒 None（MUST NOT 以发行规模冒充剩余规模）；
# bond_cb_redeem_jsl：强赎触发价→trigger_price / 强赎触发比→trigger_ratio（%原样）/
#   强赎天计数→count_text（原样文本，解析归状态推导层）/ 最后交易日→last_trade_date /
#   剩余规模→remain_scale（**亿元**，与设计冻结的 remaining_size 同口径直落）/ 强赎状态→
#   redeem_status（供状态推导；源行逐字入 raw_json 审计）；
# bond_zh_hs_cov_spot（新浪）：trade→close（元）/ amount→amount（元，源单位原样）；trade
#   缺失或 ≤0（停牌/零成交）→ 跳过该行（MUST NOT 折算 0）；
# bond_cb_adj_logs_jsl（逐代码，下修历史）：股东大会日→meeting_date / 下修前转股价→
#   convert_price_before / 下修后转股价→convert_price_after / 新转股价生效日期→effective_date。
_CB_MASTER_SOURCE = "eastmoney"
_CB_QUOTES_SOURCE = "sina"
_CB_REDEEM_SOURCE = "jisilu"
_CB_ADJ_SOURCE = "jisilu"
_CB_MASTER_CODE_COL = "债券代码"
_CB_MASTER_NAME_COL = "债券简称"
_CB_MASTER_STOCK_COL = "正股代码"
_CB_MASTER_CONVERT_COL = "转股价"
_CB_MASTER_PREMIUM_COL = "转股溢价率"
_CB_MASTER_RATING_COL = "信用评级"
_CB_REDEEM_CODE_COL = "代码"
_CB_REDEEM_NAME_COL = "名称"
_CB_REDEEM_TRIGGER_PRICE_COL = "强赎触发价"
_CB_REDEEM_TRIGGER_RATIO_COL = "强赎触发比"
_CB_REDEEM_COUNT_COL = "强赎天计数"
_CB_REDEEM_LAST_TRADE_COL = "最后交易日"
_CB_REDEEM_REMAIN_COL = "剩余规模"
_CB_REDEEM_STATUS_COL = "强赎状态"
_CB_ADJ_NAME_COL = "转债名称"
_CB_ADJ_MEETING_COL = "股东大会日"
_CB_ADJ_BEFORE_COL = "下修前转股价"
_CB_ADJ_AFTER_COL = "下修后转股价"
_CB_ADJ_EFFECTIVE_COL = "新转股价生效日期"


def _raw_json(payload: dict) -> str:
    """源行 → JSON 文本留痕（NaN/日期等不可序列化值统一转字符串）。"""
    return json.dumps(payload, ensure_ascii=False, default=str)


def _jsonable(value):
    """源单元格 → 可 JSON 序列化值（NaN/NaT → None，其余原样）。"""
    try:
        if value is None or pd.isna(value):
            return None
    except (TypeError, ValueError):
        pass
    return value


def _text_or_none(value) -> str | None:
    """文本单元格 → 去空白字符串；缺失/空串 → None（如实缺值，不折算空串）。"""
    if value is None:
        return None
    try:
        if pd.isna(value):
            return None
    except (TypeError, ValueError):
        pass
    text = str(value).strip()
    return text or None


def _norm_report_period(value) -> str | None:
    """报告期归一 ``YYYY-MM-DD``（接受 8 位串/ISO 串/date）；不可解析 → None。"""
    return _norm_date_iso(value)


def _default_report_period(today: date | None = None) -> str:
    """缺省报告期 = **今日之前最近的季度末**（日批按报告期拉取的默认口径）。"""
    current = today or date.today()
    candidates = [
        date(year, month, day)
        for year in (current.year - 1, current.year)
        for month, day in _QUARTER_ENDS
    ]
    return max(period for period in candidates if period <= current).isoformat()


def _parse_change_range(text: str, fallback: float | None) -> tuple[float | None, float | None]:
    """幅度上下限：优先文本区间（方向词定符号，输出恒 low ≤ high）→ 单值 → 源单值兜底。

    源 ``业绩变动幅度`` 为区间中点单值（实测）；两处均缺 → ``(None, None)``（不折算 0）。
    """
    match = _FORECAST_RANGE_RE.search(text)
    if match:
        direction, low, high = match.group(1), float(match.group(2)), float(match.group(3))
        if direction in _FORECAST_NEGATIVE_DIRECTIONS:
            low, high = -low, -high
        return (min(low, high), max(low, high))
    match = _FORECAST_SINGLE_RE.search(text)
    if match:
        direction, value = match.group(1), float(match.group(2))
        if direction in _FORECAST_NEGATIVE_DIRECTIONS:
            value = -value
        return (value, value)
    if fallback is None:
        return (None, None)
    return (fallback, fallback)


def _listing_rows(df: pd.DataFrame) -> list[dict]:
    """上市清单 DataFrame → ``[{"code","name","list_date"}]``；缺代码列 → []（不可用）。"""
    code_col = _pick_col(df, _LISTING_CODE_COLS)
    if code_col is None:
        return []
    name_col = _pick_col(df, _LISTING_NAME_COLS)
    date_col = _pick_col(df, _LISTING_DATE_COLS)
    rows: list[dict] = []
    for _, raw in df.iterrows():
        code = _norm_six_digit_code(raw.get(code_col))
        if not code:
            continue
        name = None
        if name_col is not None:
            raw_name = raw.get(name_col)
            if raw_name is not None and not pd.isna(raw_name):
                name = str(raw_name).strip() or None
        rows.append(
            {
                "code": code,
                "name": name,
                "list_date": _norm_date_iso(raw.get(date_col)) if date_col else None,
            }
        )
    return rows


# ── add-microcap-lane-guardrails：退市清单（两所，口径见 metrics.md §1.16） ──────
# 沪清单日期列实测名为「暂停上市日期」（非交易所正式退市日）→ 映射 delist_date 并保留
# source="sh_suspend" 供审计；深清单为「终止上市日期」→ source="sz_delist"。
_DELIST_SOURCE_SPECS: tuple[dict[str, object], ...] = (
    {
        "label": "沪",
        "func_name": "stock_info_sh_delist",
        "source": "sh_suspend",
        "code_cols": ("公司代码", "证券代码", "A股代码", "代码"),
        "name_cols": ("公司简称", "证券简称", "A股简称", "简称", "名称"),
        "list_cols": ("上市日期", "上市时间"),
        # 沪清单日期列 = 暂停上市日期（口径注明：不得读作交易所退市日）
        "delist_cols": ("暂停上市日期", "终止上市日期", "退市日期"),
    },
    {
        "label": "深",
        "func_name": "stock_info_sz_delist",
        "source": "sz_delist",
        "code_cols": ("证券代码", "公司代码", "A股代码", "代码"),
        "name_cols": ("证券简称", "公司简称", "A股简称", "简称", "名称"),
        "list_cols": ("上市日期", "上市时间"),
        "delist_cols": ("终止上市日期", "暂停上市日期", "退市日期"),
    },
)


def _delist_rows(df: pd.DataFrame, *, source: str, spec: dict[str, object]) -> list[dict]:
    """单所退市清单 DataFrame → ``[{"code","name","list_date","delist_date","source"}]``。

    - 缺**代码列**或**退市日列**（列名漂移）→ ``[]``：该源不可用（明细类约定：
      不产「一批全 None 日期」的半口径行冒充成功；调用方按失败记 ERROR）；
    - 缺**上市日期列** → 降级：保留行、``list_date=None`` + WARNING（退市日才是本
      清单的核心字段；缺上市日由调用方如实标注，不丢整源）；
    - 行级日期值缺失/不可解析 → 对应字段 None（不编造）；
    - ``source`` 标明日期语义来源（审计用：``sh_suspend`` = 沪「暂停上市日期」）。
    """
    if not isinstance(df, pd.DataFrame) or df.empty:
        return []
    code_col = _pick_col(df, spec["code_cols"])  # type: ignore[arg-type]
    if code_col is None:
        return []
    delist_col = _pick_col(df, spec["delist_cols"])  # type: ignore[arg-type]
    if delist_col is None:
        return []
    name_col = _pick_col(df, spec["name_cols"])  # type: ignore[arg-type]
    list_col = _pick_col(df, spec["list_cols"])  # type: ignore[arg-type]
    if list_col is None:
        logger.warning("退市清单 %s 缺上市日期列：list_date 置空降级（如实标注）", source)

    def _text(value) -> str | None:
        if value is None:
            return None
        try:
            if pd.isna(value):
                return None
        except (TypeError, ValueError):
            pass
        text = str(value).strip()
        return text or None

    rows: list[dict] = []
    for _, raw in df.iterrows():
        code = _norm_six_digit_code(raw.get(code_col))
        if not code:
            continue
        rows.append(
            {
                "code": code,
                "name": _text(raw.get(name_col)) if name_col is not None else None,
                "list_date": _norm_date_iso(raw.get(list_col)) if list_col is not None else None,
                "delist_date": _norm_date_iso(raw.get(delist_col)),
                "source": source,
            }
        )
    return rows


# ── add-market-data-fallback：新浪全市场 spot → 东财列形映射（纯函数） ─────────
# 日批（snapshot.build_snapshot_rows / _spot_row / compute_rebase_factors）实际消费
# 的 spot 列清单——逐列核对 src/finance_agent/data/snapshot.py 行构造得出，
# 映射输出恰为此 10 列（列形保真；消费端只见统一列形）。
_EM_SPOT_COLUMNS: tuple[str, ...] = (
    "代码",
    "名称",
    "最新价",
    "涨跌幅",
    "今开",
    "最高",
    "最低",
    "昨收",
    "成交量",
    "成交额",
)
# 日批「代码」为 6 位数字（证券主表/复权基准同）；新浪为交易所前缀 + 6 位
_SINA_CODE_PREFIX_RE = re.compile(r"^(?:sh|sz|bj)", re.IGNORECASE)
# 成交量单位口径：新浪为股、东财（spot 与历史日线同）为手 → 归一需 ÷100
_SINA_SHARES_PER_LOT = 100


def _strip_exchange_prefix(value: object) -> str | None:
    """新浪代码去交易所前缀（sh/sz/bj）→ 6 位数字；空/缺失/NaN → None。"""
    if value is None:
        return None
    if isinstance(value, float):
        if value != value:  # NaN
            return None
        if value.is_integer():
            value = int(value)
    text = _SINA_CODE_PREFIX_RE.sub("", str(value).strip())
    return text or None


def _parse_tencent_batch_ref(text: str) -> dict[str, dict[str, float]]:
    """腾讯批量报价串 → ``{6 位裸码: {float_cap, total_cap, turnover}}``。

    字段口径（``_TENCENT_FIELD_IDX``）：流通市值 44 / 总市值 45（亿 → ×1e8，元）；
    换手率 38 上游为**百分数** → 归一为小数（÷100，与侧表 ``turnover`` 口径一致）。
    逐字段解析：缺失/空/非数值/非有限值的字段不写入该码的子 dict；市值非正跳过
    （停牌占位），换手率为负跳过（0 合法）。整串无任何可用值 → 空 dict，由调用方
    按批失败处置（None 而非空 dict，MUST NOT 以空表冒充成功）。
    """
    code_idx = _TENCENT_FIELD_IDX["code"]
    specs: tuple[tuple[str, int, float], ...] = (
        ("turnover", _TENCENT_FIELD_IDX["turnover_rate"], 1e-2),
        ("float_cap", _TENCENT_FIELD_IDX["float_market_cap"], 1e8),
        ("total_cap", _TENCENT_FIELD_IDX["market_cap"], 1e8),
    )
    max_idx = max(idx for _, idx, _ in specs)
    ref: dict[str, dict[str, float]] = {}
    for line in text.split(";"):
        line = line.strip()
        if not line or "=" not in line:
            continue
        _, _, payload = line.partition("=")
        fields = payload.strip().strip('"').split("~")
        if len(fields) <= max_idx:
            continue
        code = _strip_exchange_prefix(fields[code_idx])
        if not code:
            continue
        values: dict[str, float] = {}
        for name, idx, scale in specs:
            raw = fields[idx].strip()
            if not raw:
                continue
            try:
                value = float(raw)
            except ValueError:
                continue
            if value != value or value in (float("inf"), float("-inf")):
                continue
            if name == "turnover":
                if value < 0:
                    continue
            elif value <= 0:  # 市值：非正视为占位缺失
                continue
            values[name] = value * scale
        if values:
            ref[code] = values
    return ref


def _parse_tencent_batch_caps(text: str) -> dict[str, float]:
    """腾讯批量报价串 → ``{6 位裸码: 流通市值(元)}``（复用参考数据解析后投影 field 44）。"""
    caps: dict[str, float] = {}
    for code, values in _parse_tencent_batch_ref(text).items():
        cap = values.get("float_cap")
        if cap is not None:
            caps[code] = cap
    return caps


def _has_usable_codes(df: object) -> TypeGuard[pd.DataFrame]:
    """spot 表可用性：非空 + 含「代码」列 + 至少一个非空代码。

    空壳表（代码列全空）按源失败处理——宁可告警，不静默写空快照。
    TypeGuard 供 mypy 收窄（`_call_ak` 返回 Any）。
    """
    return (
        isinstance(df, pd.DataFrame)
        and not df.empty
        and "代码" in df.columns
        and bool(df["代码"].notna().any())
    )


def _map_sina_spot_to_em(df: pd.DataFrame) -> pd.DataFrame:
    """新浪全市场 spot → 东财 ``stock_zh_a_spot_em`` 列形（纯函数，不改写入参）。

    输出列恒为 ``_EM_SPOT_COLUMNS``（日批实际消费的 10 列）；新浪缺失的列补
    NaN 保持列存在（列形保真），多出的列（涨跌额/买入/卖出/时间戳）丢弃。

    源差异归一（缺口清单，2026-10-15 真实响应实测钉死）：

    - 代码：新浪带交易所前缀（``sh600519``/``sz000001``/``bj920000``）→ 去前缀
      回 6 位数字（日批、证券主表、复权基准全按 6 位匹配，带前缀会静默丢行）。
    - 成交量：新浪单位为**股**、东财为**手** → ÷100（快照 volume 与东财日线/日批
      同口径，回填区与日批区混表可比；`div(volume, ts_mean(volume,20))` 类因子
      在跨源面板上不被 100× 跳变污染）。
    - 最新价：新浪停牌行为 ``0.0``（东财为 NaN）→ 归一为 NaN，交日批 D2 停牌
      合成路径（0 值直通会把 ``close_raw=0`` 写进快照并污染 qfq 序列）。
    - 数值列统一 ``to_numeric(errors="coerce")``：上游 "-"/空串等占位归一为 NaN。
    - 新浪 spot 无 振幅/量比/换手率/市盈率*/市净率/总市值/流通市值（日批不消费）
      → 不产出、不编造；单标的行情/估值路径（``_quote_via_chain``）以腾讯为主源，
      不经本函数。
    """
    out = pd.DataFrame(
        {
            col: (df[col] if col in df.columns else pd.Series(float("nan"), index=df.index))
            for col in _EM_SPOT_COLUMNS
        }
    )
    for col in ("最新价", "涨跌幅", "今开", "最高", "最低", "昨收", "成交量", "成交额"):
        out[col] = pd.to_numeric(out[col], errors="coerce")
    out["代码"] = out["代码"].map(_strip_exchange_prefix)
    price = out["最新价"]
    out["最新价"] = price.where(price != 0)  # 停牌 0.0 → NaN（触发 D2 合成）
    out["成交量"] = out["成交量"] / _SINA_SHARES_PER_LOT
    return out


class AKShareClient:
    def __init__(self) -> None:
        # 实际生效的数据源留痕（供 cohort universe 登记文件落 `sources` 审计）：
        # 每维度只记标签集合（values 为常量集合，无增长风险）。
        self.sources_seen: dict[str, set[str]] = {
            "constituents": set(),
            "industry": set(),
            "market_cap": set(),
            # extend-factor-library-coverage §8：参考数据（市值/换手率）实际生效源
            "market_ref": set(),
            # add-market-data-fallback：全市场 spot 实际生效源（eastmoney|sina|none）
            "market_spot": set(),
            # add-event-driven-lane：业绩预告实际生效源（eastmoney|none）
            "earnings_forecast": set(),
            # add-microcap-lane-guardrails：退市清单实际生效源（sh_suspend|sz_delist|none）
            "delist": set(),
            # add-convertible-bond-coverage：转债标的/行情/强赎/下修实际生效源
            # （eastmoney|sina|jisilu|none；none = 请求失败，日批据此上抛留痕）
            "cb_master": set(),
            "cb_quotes": set(),
            "cb_redeem": set(),
            "cb_adj": set(),
        }
        # 全市场 spot 最近一次实际生效源（日批成功摘要 spot_source 消费；未尝试/双源失败 → None）
        self.last_spot_source: str | None = None
        # 全市场 spot 最近一次调用的双源失败明细（issue #602：{源: {func, error, attempts}}；
        # 每次调用重置——成功即清空，双源皆败填充，日批据此拼装可判读的 SnapshotError）
        self.last_spot_failure: dict[str, dict[str, Any]] = {}
        # 逐代码下修抓取最近一次调用成败（逐代码循环的失败判据；未调用 → None）
        self.last_cb_adj_failed: bool | None = None

    def _filter_annual(self, df: pd.DataFrame) -> pd.DataFrame:
        """只保留年报（报告日以 1231 结尾），并按报告日降序（最新在前）对齐契约。"""
        if df.empty:
            return df
        mask = df["报告日"].astype(str).str.endswith("1231")
        return df[mask].sort_values("报告日", ascending=False).reset_index(drop=True)

    def _normalize_nan(self, df: pd.DataFrame) -> pd.DataFrame:
        # D3：float64 列上 where(other=None) 会把 None 重新强转回 NaN（归一不生效），
        # 先 astype(object) 再归一，保证出口全列 NaN → None、消费端 `is None` 判空可靠
        # （「不产出伪值」契约）
        return df.astype(object).where(df.notna(), None)  # pyrefly: ignore[no-matching-overload]

    def _check_min_years(self, df: pd.DataFrame, stock_code: str) -> None:
        if len(df) < 2:
            raise ValueError(
                f"股票 {stock_code} 年报数据不足 2 年（当前 {len(df)} 年），至少需要 2 年"
            )

    def _trim_years(self, df: pd.DataFrame, years: int = 5) -> pd.DataFrame:
        return df.head(years)

    def _rename_parent_cols(self, df: pd.DataFrame, statement: str | None = None) -> pd.DataFrame:
        """重命名归母口径列，解决终端编码不一致问题。

        解析策略（add-chart-data-integrity R1）：列名候选归一化匹配优先，
        列位映射降级为列名损坏时的回退。新浪报表模板随行业不同列序不同——
        银行利润表「归属于母公司的净利润」在列 44、资产负债表
        「归属于母公司股东的权益」在列 141；制造业模板列位 50/137 恰为
        真实列。按列位硬编码会把银行模板的「盈余公积转入」「未分配利润」
        错当归母口径（601818 ROE 27.98% 事故根因），故列位仅作最后回退。

        列位回退按 statement 标定范围生效（利润表 50 / 资产负债表 137），
        statement 未声明时不回退——跨表套用曾把券商资产负债表第 50 列
        「资产总计」吞成「归母净利润」（issue #238 上游归因，601066 六跑
        资产序列全 None）。券商权益列名变体已入候选清单，正常走列名命中。

        列名归一化：去除全部空白变体（半角/全角空格、不可见空白）后
        与候选列名精确匹配，兼容线上出现过的空白/编码差异形态。
        """
        if df.empty:
            return df
        cols = list(df.columns)
        # 归一化名 → 实际列名（重复时取首个）
        norm_to_actual: dict[str, str] = {}
        for c in cols:
            norm_to_actual.setdefault(_normalize_col_name(c), str(c))

        rename_dict: dict[str, str] = {}
        resolved: dict[str, bool] = dict.fromkeys(_PARENT_COL_CANDIDATES, False)
        for target, candidates in _PARENT_COL_CANDIDATES.items():
            actual = norm_to_actual.get(_normalize_col_name(target))
            if actual is not None:
                if actual != target:
                    # 标准列名自身的空白/编码变体 → 归一化为规范名
                    rename_dict[actual] = target
                resolved[target] = True
                continue
            for cand in candidates:
                matched = norm_to_actual.get(_normalize_col_name(cand))
                if matched is not None:
                    rename_dict[matched] = target
                    resolved[target] = True
                    break

        statement_map = _LEGACY_POSITION_MAP.get(statement) if statement else None
        if statement_map and not all(resolved.values()):
            # 列名归一化未全部命中（编码损坏等）→ 遗留列位回退，
            # 仅套用本表标定的列位（基于新浪接口旧版稳定列序，制造业模板验证可用）
            for idx, new_name in statement_map.items():
                if resolved.get(new_name):
                    continue
                if idx < len(cols):
                    old_name = cols[idx]
                    if (
                        old_name != new_name
                        and old_name not in rename_dict
                        and new_name not in cols
                        and _normalize_col_name(new_name) not in norm_to_actual
                    ):
                        rename_dict[old_name] = new_name

        if rename_dict:
            df = df.rename(columns=rename_dict)
        return df

    def fetch_balance_sheet(self, stock_code: str, years: int = 5) -> pd.DataFrame:
        stock = _add_prefix(stock_code)
        df = _sina_report(stock, "资产负债表")
        df = self._filter_annual(df)
        df = self._rename_parent_cols(df, statement="资产负债表")
        self._check_min_years(df, stock_code)
        return self._trim_years(df, years)

    def fetch_income_statement(self, stock_code: str, years: int = 5) -> pd.DataFrame:
        stock = _add_prefix(stock_code)
        df = _sina_report(stock, "利润表")
        df = self._filter_annual(df)
        df = self._rename_parent_cols(df, statement="利润表")
        self._check_min_years(df, stock_code)
        return self._trim_years(df, years)

    def fetch_cash_flow(self, stock_code: str, years: int = 5) -> pd.DataFrame:
        stock = _add_prefix(stock_code)
        df = _sina_report(stock, "现金流量表")
        df = self._filter_annual(df)
        self._check_min_years(df, stock_code)
        return self._trim_years(df, years)

    def fetch_indicators(self, stock_code: str, start_year: str = "2020") -> pd.DataFrame:
        df = _call_ak(
            ak.stock_financial_analysis_indicator, symbol=stock_code, start_year=start_year
        )
        if df is None or df.empty:
            return pd.DataFrame()
        # 只保留年报（日期以 12-31 结尾）
        if "日期" in df.columns:
            mask = df["日期"].astype(str).str.endswith("12-31")
            df = df[mask].reset_index(drop=True)
            # 该接口内部按日期升序排序（sort_values 默认 ascending=True），
            # 显式降序对齐「index 0 = 最新」契约，head(N) = 最新 N 年。
            df = df.sort_values("日期", ascending=False).reset_index(drop=True)
        return cast(pd.DataFrame, df)

    def _fetch_name_fallback(self, stock_code: str) -> dict:
        """当东方财富接口不可用时，用 stock_info_a_code_name 获取名称。"""
        try:
            df = ak.stock_info_a_code_name()
            row = df[df["code"] == stock_code]
            if not row.empty:
                return {"name": row.iloc[0]["name"]}
        except Exception:
            logger.warning("stock_info_a_code_name fallback failed for %s", stock_code)
        return {}

    # 同日多分类标准 tie-break：申万（券商研报事实标准）> 中证 > 巨潮 > 证监会
    _INDUSTRY_STANDARD_PRIORITY = (
        ("申银万国", 0),
        ("中证", 1),
        ("巨潮", 2),
        ("证监会", 3),
    )

    def _fetch_industry_cninfo(self, stock_code: str) -> str | None:
        """当东方财富接口不可用时，用 cninfo 获取行业名称（行业中类）。

        变更史含多套分类标准：按变更日期降序 + 标准优先级 tie-break（稳定排序）
        取最新非空条目。此前 iloc[0] 拿最旧分类（688072 →「其它专用机械」）；
        仅按日期排序则同日随机（688072 2022-04-20 巨潮「集成电路」vs 中证
        「半导体设备」并存）——两种形态都会让行业阈值覆盖永不命中。
        """
        try:
            df = ak.stock_industry_change_cninfo(symbol=stock_code)
            if not df.empty and "行业中类" in df.columns:
                df = df.copy()
                if "分类标准" in df.columns:
                    df["_std_pri"] = df["分类标准"].apply(
                        lambda s: next(
                            (pri for key, pri in self._INDUSTRY_STANDARD_PRIORITY if key in str(s)),
                            4,
                        )
                    )
                else:
                    df["_std_pri"] = 4
                if "变更日期" in df.columns:
                    df = df.sort_values(
                        ["变更日期", "_std_pri"], ascending=[False, True], kind="mergesort"
                    )
                else:
                    df = df.sort_values("_std_pri", kind="mergesort")
                series = df["行业中类"].dropna()
                if not series.empty:
                    return str(series.iloc[0])
        except Exception:
            logger.warning("stock_industry_change_cninfo failed for %s", stock_code)
        return None

    def fetch_industry(self, stock_code: str) -> dict:
        # 主源：东方财富（含行业+名称）
        df = _call_ak(ak.stock_individual_info_em, symbol=stock_code)
        if df is not None and not df.empty:
            result = {}
            for _, row in df.iterrows():
                key = _INDUSTRY_KEY_MAP.get(row["item"], row["item"])
                result[key] = row["value"]
            if result.get("name") or result.get("industry"):
                self.sources_seen["industry"].add("eastmoney")
                return result
        # 降级：cninfo 行业 + 名称 fallback
        logger.warning("东财个股信息不可用，降级 cninfo 行业+名称: %s", stock_code)
        result = self._fetch_name_fallback(stock_code)
        industry = self._fetch_industry_cninfo(stock_code)
        if industry:
            result["industry"] = industry
            self.sources_seen["industry"].add("cninfo")
        else:
            logger.error("行业数据降级后仍缺失（名称/cninfo 均无返回）: %s", stock_code)
            self.sources_seen["industry"].update({"cninfo", "missing"})
        return result

    def fetch_industry_map_sw(self) -> dict[str, str]:
        """申万一级行业成分批量映射（add-sw-industry-source）。

        一次拉取申万一级 31 个行业的成分股，返回 ``{6 位代码: 行业名称}``。
        单行业取数失败只告警并继续其余行业；空代码/空行业名跳过。用于行业门类
        回填与周一增量补抓，避免逐票 cninfo 的低命中率与长耗时。
        """

        def _clean(value: object) -> str:
            if not isinstance(value, (str, int, float)) or pd.isna(value):
                return ""
            return str(value).strip()

        industries = _call_ak(ak.sw_index_first_info)
        if industries is None or industries.empty:
            logger.warning("申万一级行业清单不可用，行业批量映射返回空")
            return {}
        mapping: dict[str, str] = {}
        failed = 0
        for _, row in industries.iterrows():
            raw_code = _clean(row.get("行业代码"))
            name = _clean(row.get("行业名称"))
            symbol = raw_code.split(".")[0]
            if not symbol or not name:
                continue
            components = _call_ak(ak.index_component_sw, symbol=symbol)
            if components is None or components.empty:
                failed += 1
                logger.warning("申万行业成分取数失败/空: %s %s", symbol, name)
                continue
            code_col = next(
                (col for col in ("证券代码", "code") if col in components.columns), None
            )
            if code_col is None:
                failed += 1
                logger.warning("申万行业成分缺证券代码列: %s %s", symbol, name)
                continue
            for raw in components[code_col].tolist():
                code = _clean(raw).split(".")[0]
                if len(code) == 6 and code.isdigit():
                    mapping.setdefault(code, name)
        if mapping:
            self.sources_seen["industry"].add("sw")
        if failed:
            logger.warning("申万行业批量映射完成：%d 个行业失败，映射 %d 只", failed, len(mapping))
        return mapping

    def fetch_industry_constituents(self, industry_name: str) -> list[dict] | None:
        """行业板块成分股（complete-peer-pipeline：无显式对标股时的自动选取输入）。

        主源东方财富行业板块成分接口；走 _call_ak 既有超时/重试/不可达
        fail-fast 包装。结果按总市值降序（code/name/total_mv），经共享缓存
        （行业维度键，TTL 24h）避免同行业重复抓取；失败/空返回 None 且
        MUST NOT 写缓存（optional 降级语义）。
        """
        if not industry_name:
            return None
        cache = get_shared_cache()
        cache_key = f"industry_constituents:{industry_name}"
        cached: list[dict] | None = cache.get(cache_key)
        if cached:
            return cached
        df = _call_ak(ak.stock_board_industry_cons_em, symbol=industry_name)
        if df is None or df.empty:
            return None
        code_col = next((c for c in ("代码", "code") if c in df.columns), None)
        name_col = next((c for c in ("名称", "name") if c in df.columns), None)
        mv_col = next((c for c in ("总市值", "total_mv") if c in df.columns), None)
        if code_col is None or mv_col is None:
            logger.warning("行业成分表缺代码/总市值列，按接口失败降级: %s", industry_name)
            return None
        rows: list[dict] = []
        for _, r in df.iterrows():
            code = str(r[code_col]).strip()
            mv = _safe_float(r[mv_col])
            if not code or mv is None or mv <= 0:
                continue
            rows.append(
                {
                    "code": code,
                    "name": str(r[name_col]).strip() if name_col else "",
                    "total_mv": mv,
                }
            )
        if not rows:
            return None
        rows.sort(key=lambda x: -x["total_mv"])
        cache.set(cache_key, rows, ttl_seconds=86400)
        return rows

    @staticmethod
    def _quote_from_spot_df(df, stock_code: str) -> dict | None:
        """东财全市场 spot 表 → 单标的 quote 映射。

        fetch_stock_quote 与 fetch_peer_data 共享的主源映射逻辑（同业批抓取
        共享单次 spot 表，N 标的从 N× 全市场拉取降到 1×）。
        """
        if df is None or df.empty:
            return None
        # 尝试多种格式匹配（纯数字 / 带前缀）
        row = pd.DataFrame()
        for code_key in (stock_code, stock_code.lstrip("sh").lstrip("sz")):
            row = df[df["代码"] == code_key]
            if not row.empty:
                break
        if row.empty:
            return None
        raw = row.iloc[0].to_dict()
        return {
            _QUOTE_KEY_MAP.get(str(k), k): v  # spot 表列名 Any → str 后再查映射
            for k, v in raw.items()
        }

    def _fetch_tencent_quote(self, stock_code: str) -> dict | None:
        """腾讯 qt.gtimg.cn 单标的行情直查（update-quote-primary-source 新主源）。

        1 请求/标的，替代东财全市场 spot 翻页主源（~50 请求/次拿单只股票——
        本机 IP 被东财行情域封禁的直接成因，实测为 IP 级封禁、浏览器指纹伪装
        无效）。GBK 解码 + `~` 分割，字段位序见 _TENCENT_FIELD_IDX（金样本单测
        钉死）。总市值/流通市值单位为亿，×1e8 归一到元。解析失败/关键字段缺失
        返回 None 触发既有回退链，MUST NOT 抛异常。
        """
        symbol = self._to_sina_symbol(stock_code)
        try:
            resp = requests.get(f"https://qt.gtimg.cn/q={symbol}", timeout=10)
            text = resp.content.decode("gbk")
        except Exception as e:
            logger.warning("腾讯行情直查失败: %s %s", stock_code, e)
            return None
        fields = text.split("~")
        if len(fields) <= max(_TENCENT_FIELD_IDX.values()):
            logger.warning("腾讯行情串字段不足（%d 段）: %s", len(fields), stock_code)
            return None
        result: dict = {"name": fields[_TENCENT_FIELD_IDX["name"]], "code": stock_code}
        for key, idx in _TENCENT_FIELD_IDX.items():
            if key in ("name", "code"):  # code 保持入参字符串，不走 float 转换
                continue
            raw = fields[idx].strip()
            if not raw:
                continue
            try:
                value = float(raw)
            except ValueError:
                continue
            result[key] = value * 1e8 if key in _TENCENT_YI_FIELDS else value
        missing = [k for k in _TENCENT_REQUIRED if result.get(k) is None]
        if missing:
            logger.warning("腾讯行情关键字段缺失 %s: %s", missing, stock_code)
            return None
        return result

    def _quote_fallback_baidu_tx(self, stock_code: str) -> dict:
        """第二回退：百度估值补 market_cap/PB + 腾讯日线补 price（原二级回退语义）。

        各源独立 try/except：任一失败不影响其余；全部失败仅名称时留 ERROR
        （维度缺失可观测）。百度总市值单位亿元 ×1e8 归一到元（终审 C1）。
        """
        result = self._fetch_name_fallback(stock_code)
        if result:
            result["code"] = stock_code
        for indicator, key, scale in (("总市值", "market_cap", 1e8), ("市净率", "PB", 1.0)):
            try:
                df_val = _call_ak(
                    ak.stock_zh_valuation_baidu, symbol=stock_code, indicator=indicator
                )
                if df_val is not None and not df_val.empty and "value" in df_val.columns:
                    result[key] = float(df_val.iloc[-1]["value"]) * scale
            except Exception:
                logger.warning("百度估值 %s 拉取失败: %s", indicator, stock_code)
        try:
            df_tx = _call_ak(
                ak.stock_zh_a_hist_tx, symbol=self._to_sina_symbol(stock_code), adjust="qfq"
            )
            if df_tx is not None and not df_tx.empty and "close" in df_tx.columns:
                result["price"] = float(df_tx.iloc[-1]["close"])
        except Exception:
            logger.warning("腾讯日线价格拉取失败: %s", stock_code)
        has_valuation = any(result.get(k) is not None for k in ("market_cap", "PB", "price"))
        self.sources_seen["market_cap"].add(
            "baidu" if result.get("market_cap") is not None else "missing"
        )
        if not has_valuation:
            logger.error("行情回退后仍缺估值/价格（PE/PB/市值/价格缺失）: %s", stock_code)
        return result

    def _quote_via_chain(
        self, stock_code: str, spot_df: pd.DataFrame | None = None
    ) -> tuple[dict, pd.DataFrame | None]:
        """单标的完整行情链：腾讯主源 → 东财 spot（惰性共享）→ 百度+腾讯日线。

        spot_df 语义：None=未尝试（首次需要时拉取一次并传出供批调用复用）；
        空 DataFrame=已尝试且失败（哨兵，批调用不重复拉）。
        """
        q = self._fetch_tencent_quote(stock_code)
        if q is not None:
            self.sources_seen["market_cap"].add("tencent")
            return q, spot_df
        if spot_df is None:
            try:
                pulled = _call_ak(ak.stock_zh_a_spot_em)
                spot_df = pulled if pulled is not None else pd.DataFrame()
            except Exception as e:
                logger.warning("东财行情表拉取失败: %s", e)
                spot_df = pd.DataFrame()
        if not spot_df.empty:
            mapped = self._quote_from_spot_df(spot_df, stock_code)
            if mapped is not None:
                self.sources_seen["market_cap"].add(
                    "eastmoney" if mapped.get("market_cap") is not None else "missing"
                )
                return mapped, spot_df
        logger.warning("腾讯/东财行情均不可用，尝试百度估值+腾讯日线回退: %s", stock_code)
        return self._quote_fallback_baidu_tx(stock_code), spot_df

    def fetch_stock_quote(self, stock_code: str) -> dict:
        """个股行情（update-quote-primary-source 三级链）。

        主源：腾讯 qt.gtimg.cn 单标的直查（1 请求/标的）。东财全市场 spot
        翻页降为第一回退（仅主源失败时触发；该抓取模式是本机 IP 被东财
        行情域封禁的直接成因——实测 IP 级封禁，非代码注释早先猜测的 TLS
        指纹风控，浏览器指纹伪装无效）。第二回退：百度估值+腾讯日线。
        """
        q, _ = self._quote_via_chain(stock_code)
        return q

    def fetch_quarterly_income(self, stock_code: str, quarters: int = 4) -> pd.DataFrame:
        """拉取单季度利润表，计算同比/环比变化率。

        使用 stock_profit_sheet_by_quarterly_em（东方财富），返回数据中的
        PARENT_NETPROFIT 为单季度归母净利润。

        返回列：报告日, 季度, 归母净利润(单季), 营业收入(单季), 营业成本(单季), 环比, 同比, 营收同比
        营收同比在宽窗口（截断前）计算后随行携带——compute 层只见最近 quarters
        季，结构性找不到去年同期，必须在此处（head(quarters) 之前）算好。
        """
        # symbol 需要大写 SH/SZ 前缀
        prefix = "SH" if stock_code.startswith(("6", "9")) else "SZ"
        symbol = f"{prefix}{stock_code.lstrip('sh').lstrip('sz')}"

        df = _call_ak(ak.stock_profit_sheet_by_quarterly_em, symbol=symbol)
        if df is None or df.empty or "PARENT_NETPROFIT" not in df.columns:
            raise ValueError(f"股票 {stock_code} 季度利润表数据不可用")

        # 按报告日排序（最新的在前），copy 避免 fragmentation warning
        df = df.sort_values("REPORT_DATE", ascending=False).reset_index(drop=True).copy()

        # 过滤掉未来季度（报告日晚于当前日期）
        from datetime import datetime

        today = datetime.now()
        df["_dt"] = pd.to_datetime(df["REPORT_DATE"])
        df = df[df["_dt"] <= today].reset_index(drop=True)

        # 提取季度标签 (YYYY-Qx)
        def _quarter_label(dt) -> str:
            month = dt.month
            year = dt.year
            q = {3: "Q1", 6: "Q2", 9: "Q3", 12: "Q4"}.get(month, "")
            return f"{year}{q}"

        df["季度"] = df["_dt"].apply(_quarter_label)
        df = df[df["季度"] != ""]  # 过滤非季度报告

        # 取最近 N 个季度
        df = df.head(quarters * 2 + 2)  # 多取一些用于计算同比

        # 构建结果
        records = []
        for _i, row in df.iterrows():
            curr_np = row["PARENT_NETPROFIT"]
            if pd.isna(curr_np):
                continue
            qoq = row.get("PARENT_NETPROFIT_QOQ")

            # 计算同比：找去年同期（同季度标签，上一年）
            curr_q = row["季度"]
            curr_year = int(curr_q[:4])
            prev_year_q = f"{curr_year - 1}{curr_q[4:]}"
            prev_rows = df[df["季度"] == prev_year_q]
            yoy = None
            rev_yoy = None
            if not prev_rows.empty:
                prev_np = prev_rows.iloc[0]["PARENT_NETPROFIT"]
                if not pd.isna(prev_np) and prev_np != 0:
                    yoy = (float(curr_np) - float(prev_np)) / abs(float(prev_np)) * 100
                # 营收同比：复用同一去年同期行（列可能缺失或值为 NaN/None，均需防）
                prev_rev = prev_rows.iloc[0].get("OPERATE_INCOME")
                curr_rev = row.get("OPERATE_INCOME")
                if (
                    prev_rev is not None
                    and curr_rev is not None
                    and not pd.isna(prev_rev)
                    and not pd.isna(curr_rev)
                    and prev_rev != 0
                ):
                    rev_yoy = (float(curr_rev) - float(prev_rev)) / abs(float(prev_rev)) * 100

            rev = row.get("OPERATE_INCOME")
            cost = row.get("OPERATE_COST")
            records.append(
                {
                    "报告日": str(row["REPORT_DATE"])[:10],
                    "季度": curr_q,
                    "归母净利润(单季)": float(curr_np),
                    "营业收入(单季)": float(rev) if not pd.isna(rev) else None,
                    "营业成本(单季)": float(cost) if not pd.isna(cost) else None,
                    "环比": float(qoq) if not pd.isna(qoq) else None,
                    "同比": yoy,
                    "营收同比": round(rev_yoy, 2) if rev_yoy is not None else None,
                }
            )

        result = pd.DataFrame(records)
        # 只保留最近 N 个季度
        result = result.head(quarters)
        return self._normalize_nan(result)

    # ── 最新报告期快照（update-financial-freshness-and-valuation Task 3）──

    # 报告日尾码 → 期类型
    _PERIOD_TYPE = {"1231": "年报", "0630": "中报", "0331": "一季报", "0930": "三季报"}

    @staticmethod
    def _compact_date(v) -> str:
        """报告日归一化为紧凑 YYYYMMDD 字符串。

        新浪接口返回 "20260630"，部分源/夹具用 "2026-06-30" 或 date 对象——
        统一归一后再做排序与同期匹配，避免两种格式混用时匹配失效。
        """
        digits = re.sub(r"\D", "", str(v))
        return digits[:8]

    @staticmethod
    def _yi(v) -> float | None:
        """元 → 亿元，round 2；缺失返回 None。"""
        if v is None or (isinstance(v, float) and pd.isna(v)):
            return None
        return round(float(v) / 1e8, 2)

    def fetch_latest_period_snapshot(self, stock_code: str) -> dict:
        """最新报告期快照（不限年报）：中报/季报关键科目 + 同比，供基本面分析消费。

        金额单位亿元、比率%；同期数据缺失时同比为 None 并在 missing 标注。
        利润表整体不可用时 raise（由 fetch 层降级）；资产负债表缺失降级为部分快照。
        """
        stock = _add_prefix(stock_code)
        inc = _sina_report(stock, "利润表")
        if inc.empty:
            raise ValueError(f"股票 {stock_code} 利润表数据不可用")
        inc = self._rename_parent_cols(inc, statement="利润表").copy()
        inc["_ymd"] = inc["报告日"].map(self._compact_date)
        inc = inc.sort_values("_ymd", ascending=False).reset_index(drop=True)
        latest = inc.iloc[0]
        ymd = str(latest["_ymd"])
        report_date = f"{ymd[:4]}-{ymd[4:6]}-{ymd[6:8]}"
        period_type = self._PERIOD_TYPE.get(ymd[4:], "定期报告")

        missing: list[str] = []

        raw_rev = latest.get("营业总收入")
        raw_cost = latest.get("营业成本")
        raw_np = latest.get("归母净利润") or latest.get("归属于母公司股东的净利润")
        revenue = self._yi(raw_rev)
        cost = self._yi(raw_cost)
        np_attr = self._yi(raw_np)

        # 展示精度 4 位（update-sell-action-typing 同期 #190 修正）：同比与下游 LLM
        # 复算须可对账——2 位舍入基期 0.94 会把 688072 归母同比算成 1328.72%
        # （精确 1324.10%），精度链断裂即多口径并存
        def _yi4(v: Any) -> float | None:
            # round 6 = 元级精度：下游 LLM 用展示值复算同比须能与 raw 同比值对上
            # （round 4 的 0.9429 会再引入 2e-5 舍入，复算得 1324.07 ≠ 1324.1）
            if v is None or (isinstance(v, float) and pd.isna(v)):
                return None
            return round(float(v) / 1e8, 6)

        # 毛利率按原始值计算（先 round 成亿元再算比值会引入截断误差）；
        # revenue/cost 守卫排除缺失与零营收，raw 守卫收窄 pandas-stubs 的 Any|None
        gross_margin: float | None = None
        if (
            revenue not in (None, 0)
            and cost is not None
            and raw_rev is not None
            and raw_cost is not None
        ):
            gross_margin = round((1 - raw_cost / raw_rev) * 100, 2)
        if gross_margin is None:
            missing.append("毛利率")

        # 同期数据（上一年同月日，如 20260630 → 20250630）
        prior_mask = (inc["_ymd"].str.slice(4) == ymd[4:]) & (
            inc["_ymd"].str.slice(0, 4) == str(int(ymd[:4]) - 1)
        )
        prior_rows = inc[prior_mask]
        prior_rev: float | None = None
        prior_np: float | None = None
        if not prior_rows.empty:
            prior = prior_rows.iloc[0]
            prior_rev = _yi4(prior.get("营业总收入"))
            prior_np = _yi4(prior.get("归母净利润") or prior.get("归属于母公司股东的净利润"))
        if prior_rev is None and prior_np is None:
            # 无同期行，或同期行存在但值全缺（审查 M2）——同比无从计算，均须标注
            missing.append("上年同期数据缺失")
        # 同比按原始元值计算（与毛利率 raw 同款，update-sell-action-typing 期 #190
        # 修正）：舍入亿元值相除引入基期截断误差（688072 实证 1328.72% vs 精确
        # 1324.10%），先 round 再算比值是错误顺序
        rev_yoy: float | None = None
        if raw_rev is not None and prior_rev is not None and prior_rev != 0:
            rev_yoy = round((float(raw_rev) / 1e8 - prior_rev) / abs(prior_rev) * 100, 2)
        np_yoy: float | None = None
        if raw_np is not None and prior_np is not None and prior_np != 0:
            np_yoy = round((float(raw_np) / 1e8 - prior_np) / abs(prior_np) * 100, 2)

        # 信用减值损失及同比（add-banking-industry-calibration，issue #241 一期）：
        # 列存在即纳入（银行主诉求——净利波动的真实驱动「主动提储 vs 资产质量
        # 恶化」可溯源；制造业同列亦受益），列/同期缺失缺席不占位。
        # 同比沿用 #190 纪律：按原始元值对 _yi4 同比值计算，先 round 再算是错误顺序
        prior_imp: float | None = None
        if not prior_rows.empty:
            prior_imp = _yi4(prior_rows.iloc[0].get("信用减值损失"))
        raw_imp = latest.get("信用减值损失")
        imp = self._yi(raw_imp)
        if imp is not None and raw_imp is not None and prior_imp is not None and prior_imp != 0:
            imp_yoy = round((float(raw_imp) / 1e8 - prior_imp) / abs(prior_imp) * 100, 2)
            imp_extra: dict = {"信用减值损失": imp, "信用减值损失同比(%)": imp_yoy}
        else:
            imp_extra = {}

        # 资产负债表（取同一报告日；该期缺失取最新一期并标注）
        snap: dict = {
            "报告日": report_date,
            "期类型": period_type,
            "营业总收入(累计)": revenue,
            "归母净利润(累计)": np_attr,
            "营业成本(累计)": cost,
            "毛利率(%)": gross_margin,
            "资产负债率(%)": None,
            "存货": None,
            "合同负债": None,
            "上年同期营业总收入": prior_rev,
            "上年同期归母净利润": prior_np,
            "营收同比(%)": rev_yoy,
            "归母净利同比(%)": np_yoy,
            "missing": missing,
        }
        snap.update(imp_extra)

        bs = _sina_report(stock, "资产负债表")
        if not bs.empty:
            bs = bs.copy()
            bs["_ymd"] = bs["报告日"].map(self._compact_date)
            bs = bs.sort_values("_ymd", ascending=False).reset_index(drop=True)
            bs_rows = bs[bs["_ymd"] == ymd]
            if bs_rows.empty:
                # 无同报告日行：回退取最新一期，但必须标注（审查 M1）——邻期值不得伪装同期值
                row_bs = bs.iloc[0]
                missing.append("资产负债表非同期（取最新一期）")
            else:
                row_bs = bs_rows.iloc[0]
            assets = self._yi(row_bs.get("资产总计"))
            liab = self._yi(row_bs.get("负债合计"))
            snap["存货"] = self._yi(row_bs.get("存货"))
            snap["合同负债"] = self._yi(row_bs.get("合同负债"))
            if assets is not None and assets != 0 and liab is not None:
                snap["资产负债率(%)"] = round(liab / assets * 100, 2)
            else:
                missing.append("资产负债率")
            if snap["存货"] is None:
                missing.append("存货")
            if snap["合同负债"] is None:
                missing.append("合同负债")
        else:
            missing.extend(["资产负债率", "存货", "合同负债"])
        return snap

    def fetch_industry_pe(self, stock_code: str) -> dict | None:
        """获取个股所属行业的平均静态PE。
        通过 stock_individual_info_em 获取行业名称，再匹配
        stock_industry_pe_ratio_cninfo 的行业PE数据。
        如果任一环节失败返回 None，避免阻塞主流程。
        """
        try:
            # 1. 获取行业名称
            info_df = _call_ak(ak.stock_individual_info_em, symbol=stock_code)
            if info_df is None or info_df.empty:
                return None
            industry_name = None
            for _, row in info_df.iterrows():
                if row["item"] == "行业":
                    industry_name = row["value"]
                    break
            if not industry_name:
                return None

            # 2. 获取全部行业PE（证监会行业分类）
            from datetime import datetime

            date_str = datetime.now().strftime("%Y%m%d")
            pe_df = _call_ak(
                ak.stock_industry_pe_ratio_cninfo, symbol="证监会行业分类", date=date_str
            )
            if pe_df is None or pe_df.empty:
                return None
            # 列名映射
            pe_df = pe_df.rename(columns=_INDUSTRY_PE_KEY_MAP)

            # 3. 模糊匹配行业名称
            matched = pe_df[pe_df["industry_name"].str.contains(industry_name, na=False)]
            if matched.empty:
                return None

            row = matched.iloc[0]
            return {
                "industry_name": row.get("industry_name"),
                "avg_pe": row.get("avg_pe"),
                "median_pe": row.get("median_pe"),
                "weighted_pe": row.get("weighted_pe"),
                "company_count": row.get("company_count"),
            }
        except Exception:
            # 网络异常或 AKShare 接口变更时不阻塞主流程
            return None

    def fetch_kline(self, stock_code: str, days: int = 250, *, adjust: str = "qfq") -> pd.DataFrame:
        """拉取个股日 K 线，返回最近 N 个交易日。

        `adjust`：复权口径。
        - 默认 ``"qfq"``（前复权）= 管线分析输入口径，向后兼容不变。
        - 结算/回测路径显式传 ``SETTLEMENT_ADJUST``（后复权 hfq）——as-of 保真：
          后复权历史价 = 当时真实成交价，前复权会随最新除权事件重算历史价而引入未来信息。
          **hfq 只走新浪**（见 ``_fetch_kline_hfq``）：东财/腾讯的 hfq 复权因子
          逐日漂移、收益率与 qfq 不一致，会把 ±2% 判定带压向 0。

        非 hfq 口径优先使用 stock_zh_a_hist（东方财富），失败时回退
        stock_zh_a_daily（新浪），再回退 stock_zh_a_hist_tx（腾讯）。
        返回统一中文列名：日期, 开盘, 收盘, 最高, 最低, 成交量, 成交额, 换手率
        """
        if adjust == "hfq":
            return self._fetch_kline_hfq(stock_code, days)

        from datetime import datetime, timedelta

        end_date = datetime.now().strftime("%Y%m%d")
        start_date = (datetime.now() - timedelta(days=days * 2)).strftime("%Y%m%d")

        # ── 方案1: 东方财富 stock_zh_a_hist（仅 1 次重试） ──
        df = _call_ak(
            ak.stock_zh_a_hist,
            symbol=stock_code,
            period="daily",
            start_date=start_date,
            end_date=end_date,
            adjust=adjust,
        )
        if df is not None and not df.empty:
            df = df.sort_values("日期").reset_index(drop=True)
            return _tag_last_bar(df.tail(days).reset_index(drop=True))

        # ── 方案2: 新浪 stock_zh_a_daily（回退，仅 1 次重试） ──
        logger.info("东财K线拉取失败，尝试新浪源: %s", stock_code)
        sina_symbol = self._to_sina_symbol(stock_code)
        df = _call_ak(ak.stock_zh_a_daily, symbol=sina_symbol, adjust=adjust)
        if df is not None and not df.empty:
            rename_map = {
                "date": "日期",
                "open": "开盘",
                "close": "收盘",
                "high": "最高",
                "low": "最低",
                "volume": "成交量",
                "amount": "成交额",
                "turnover": "换手率",
            }
            df = df.rename(columns=rename_map)
            df = df.sort_values("日期").reset_index(drop=True)
            return _tag_last_bar(df.tail(days).reset_index(drop=True))

        # ── 方案3: 腾讯 stock_zh_a_hist_tx（二级回退，独立链路） ──
        logger.info("新浪K线拉取失败，尝试腾讯源: %s", stock_code)
        df = _call_ak(ak.stock_zh_a_hist_tx, symbol=sina_symbol, adjust=adjust)
        if df is not None and not df.empty:
            rename_map = {
                "date": "日期",
                "open": "开盘",
                "close": "收盘",
                "high": "最高",
                "low": "最低",
                "volume": "成交量",
                "amount": "成交额",
                "turnover": "换手率",
            }
            df = df.rename(columns=rename_map)
            df = df.sort_values("日期").reset_index(drop=True)
            return _tag_last_bar(df.tail(days).reset_index(drop=True))

        logger.error("K线拉取均失败: %s", stock_code)
        return pd.DataFrame()

    def _fetch_kline_hfq(self, stock_code: str, days: int) -> pd.DataFrame:
        """结算/回测 hfq：只采信新浪源，失败返回空（fail-closed，不降级）。

        实测（2026-11-20，同一窗口同一标的）：

        - 600015：真实/qfq +10.03%，新浪 hfq +10.03% ✅，腾讯 hfq +5.63% ❌
        - 600519：真实/qfq +18.31%，新浪 hfq +18.31% ✅，腾讯 hfq +14.59% ❌

        东财/腾讯的 hfq 复权因子逐日漂移（hfq/raw 比值持续下滑），收益率被
        系统性压向 0——直接污染结算的 ±2% 中性带、超额收益与回避判定。
        新浪 hfq = raw × 常数因子（除权日为台阶），收益率与 qfq 逐位一致，
        北交所 92 号段亦覆盖（bj920xxx）。
        故 hfq 路径不再回退东财/腾讯：宁可本次跳过结算（下批重试），不写错读数。
        """
        sina_symbol = self._to_sina_symbol(stock_code)
        df = _call_ak(ak.stock_zh_a_daily, symbol=sina_symbol, adjust="hfq")
        if df is None or df.empty:
            logger.warning(
                "hfq 取数失败（仅新浪源，不降级东财/腾讯——其 hfq 收益率失真）: %s",
                stock_code,
            )
            return pd.DataFrame()
        rename_map = {
            "date": "日期",
            "open": "开盘",
            "close": "收盘",
            "high": "最高",
            "low": "最低",
            "volume": "成交量",
            "amount": "成交额",
            "turnover": "换手率",
        }
        df = df.rename(columns=rename_map)
        df = df.sort_values("日期").reset_index(drop=True)
        out: pd.DataFrame = df.tail(days).reset_index(drop=True)
        return out

    @staticmethod
    def _to_sina_symbol(stock_code: str) -> str:
        """A 股代码转新浪/腾讯格式：600519 → sh600519, 000001 → sz000001。

        北交所 92 新号段（920xxx）与 4/8 号段同走 ``bj``——腾讯行情域对
        ``sh920002`` / ``sz920002`` 返回 ``v_pv_none_match``（实测），只有
        ``bj920002`` 可用；错判会让兜底批量对 92 码全缺（→ 参与集覆盖不全）。
        **沪 B（900xxx）必须保持 sh**，故 92 判定先于 9 号段。
        """
        if stock_code.startswith("92"):
            return f"bj{stock_code}"
        if stock_code.startswith(("6", "9")):
            return f"sh{stock_code}"
        elif stock_code.startswith(("0", "2", "3")):
            return f"sz{stock_code}"
        elif stock_code.startswith(("4", "8")):
            return f"bj{stock_code}"
        return f"sh{stock_code}"

    @staticmethod
    def _to_sina_index_symbol(index_code: str) -> str:
        """指数代码转新浪格式：000300 → sh000300, 399001 → sz399001。"""
        if index_code.startswith("399"):
            return f"sz{index_code}"
        return f"sh{index_code}"

    def fetch_index_kline(self, index_code: str, days: int = 250) -> pd.DataFrame:
        """拉取指数日 K 线，返回最近 N 个交易日。

        优先使用 index_zh_a_hist（东方财富），失败时回退 stock_zh_index_daily（新浪）。
        返回统一中文列名：日期, 开盘, 收盘, 最高, 最低, 成交量。
        """
        from datetime import datetime, timedelta

        end_date = datetime.now().strftime("%Y%m%d")
        start_date = (datetime.now() - timedelta(days=days * 2)).strftime("%Y%m%d")

        # ── 方案1: 东方财富 index_zh_a_hist ──
        df = _call_ak(
            ak.index_zh_a_hist,
            symbol=index_code,
            period="daily",
            start_date=start_date,
            end_date=end_date,
        )
        if df is not None and not df.empty:
            df = df.sort_values("日期").reset_index(drop=True)
            return _tag_last_bar(df.tail(days).reset_index(drop=True))

        # ── 方案2: 新浪 stock_zh_index_daily（回退） ──
        logger.info("东财指数K线拉取失败，尝试新浪源: %s", index_code)
        sina_symbol = self._to_sina_index_symbol(index_code)
        df = _call_ak(ak.stock_zh_index_daily, symbol=sina_symbol)
        if df is not None and not df.empty:
            rename_map = {
                "date": "日期",
                "open": "开盘",
                "close": "收盘",
                "high": "最高",
                "low": "最低",
                "volume": "成交量",
            }
            df = df.rename(columns=rename_map)
            df = df.sort_values("日期").reset_index(drop=True)
            return _tag_last_bar(df.tail(days).reset_index(drop=True))

        logger.error("指数 K线拉取均失败: %s", index_code)
        return pd.DataFrame()

    def fetch_benchmark_kline(self, days: int = 250) -> pd.DataFrame:
        """沪深 300 日 K(fetch_index_kline 的 000300 特化,行为与原来一致)。"""
        return self.fetch_index_kline("000300", days=days)

    def fetch_bond_yield_curve(self, start_date: str, end_date: str) -> pd.DataFrame | None:
        """中债国债收益率曲线日频读数（update-risk-free-rate-source）。

        源：中债估值中心（yield.chinabond.com.cn，经 ak.bond_china_yield），
        非东财域。返回列 日期(str[:10])/1年(float, 百分数——年化小数转换由
        track_record.risk_free 层负责，与本文件其余 fetch_* 返回原单位的约定一致）。
        仅取「中债国债收益率曲线」；空结果/调用失败返回 None。
        """
        # chinabond 端点要求紧凑日期（无连字符）；本方法对外接受 ISO 格式
        df = _call_ak(
            ak.bond_china_yield,
            start_date=start_date.replace("-", ""),
            end_date=end_date.replace("-", ""),
        )
        if df is None or df.empty:
            return None
        df = df[df["曲线名称"] == "中债国债收益率曲线"]
        if df.empty:
            return None
        out = pd.DataFrame(
            {
                "日期": df["日期"].astype(str).str[:10],
                "1年": df["1年"].astype(float),
            }
        )
        return out.dropna(subset=["1年"]).sort_values("日期").reset_index(drop=True)

    @staticmethod
    def _parse_constituents(df: pd.DataFrame | None) -> list[dict[str, str]]:
        """从指数成分 DataFrame 提取 [{"ticker","name"}]。

        ticker 统一为 6 位数字（去交易所后缀 / sh|sz 前缀）。列名不可识别时返回 []。
        """
        if df is None or getattr(df, "empty", True):
            return []
        cols = list(df.columns)
        code_col = next((c for c in _CONSTITUENT_CODE_COLS if c in cols), None)
        name_col = next((c for c in _CONSTITUENT_NAME_COLS if c in cols), None)
        if code_col is None or name_col is None:
            return []
        rows: list[dict[str, str]] = []
        for _, row in df.iterrows():
            match = re.search(r"\d{6}", str(row[code_col]))
            if not match:
                continue
            rows.append({"ticker": match.group(0), "name": str(row[name_col]).strip()})
        return rows

    def fetch_index_constituents(self, index_code: str = "000300") -> list[dict[str, str]]:
        """指数成分券清单（中证官网优先，东财回退）。返回 [{"ticker","name"}]。

        ticker 为 6 位数字（去交易所后缀）。两源均失败/列名漂移时返回 [] 并留 ERROR。

        实测列名（2026-09-23，akshare 1.18.94，symbol="000300"，各 300 行）：
        - ak.index_stock_cons_csindex(symbol=...)：'成分券代码' / '成分券名称'
          （另有 日期/指数代码/指数名称/成分券英文名称/交易所 等）
        - ak.index_stock_cons(symbol=...)：'品种代码' / '品种名称'（另有 '纳入日期'）
        """
        for label, func in (
            ("index_stock_cons_csindex", ak.index_stock_cons_csindex),
            ("index_stock_cons", ak.index_stock_cons),
        ):
            df = _call_ak(func, symbol=index_code)
            rows = self._parse_constituents(df)
            if rows:
                source = "csindex" if label == "index_stock_cons_csindex" else "eastmoney"
                self.sources_seen["constituents"].add(source)
                return rows
            logger.warning("指数成分接口 %s 无可用数据（空返回/列名漂移）: %s", label, index_code)
        logger.error("指数成分双源均失败（成分信源缺失）: %s", index_code)
        self.sources_seen["constituents"].add("none")
        return []

    # ── 宏观指标 ──

    @staticmethod
    def _with_freshness(key: str, records: list[dict]) -> dict:
        """为指标 records 附加 as_of_date + freshness。

        最新日期取自 records[0] 首列（已降序）；解析失败按 stale 处理（fail-safe）。
        """
        raw = records[0].get(next(iter(records[0])))  # 首列的键值
        as_of = None
        if isinstance(raw, str):
            import re

            m = re.search(r"(\d{4})[-年/.]?(\d{1,2})", raw)
            if m:
                try:
                    as_of = date(int(m.group(1)), int(m.group(2)), 1)
                except ValueError:
                    as_of = None
            else:
                as_of = None
        elif isinstance(raw, (date, datetime)):
            as_of = raw.date() if isinstance(raw, datetime) else raw
        if as_of is None:
            logger.warning("macro %s as_of_date 解析失败，按 stale 处理", key)
        days = (datetime.now().date() - as_of).days if as_of else 10**9
        return {
            "as_of_date": as_of.isoformat() if as_of else None,
            "freshness": "fresh" if days <= 90 else "stale",
            "records": records,
        }

    def fetch_macro_indicators(self) -> dict[str, list[dict] | dict]:
        """拉取宏观经济指标：CPI、PMI、M2、LPR。

        返回 dict，每个指标取最近 6 个月数据，并附加 as_of_date + freshness
        时效守卫（90 天界，各指标独立计算）。
        失败的指标返回空列表，不阻塞流程。
        """
        result: dict[str, list[dict] | dict] = {}

        def _safe_macro(key: str, func) -> None:
            df = _call_ak(func)
            if df is not None and not df.empty:
                # akshare 宏观接口为降序（最新在前）；显式按首列（月份/日期）降序排序，
                # 保证 index 0 = 最新，对齐财务数据「降序、head=最新」约定
                # （不依赖 akshare 隐藏顺序）。
                df = df.sort_values(df.columns[0], ascending=False).reset_index(drop=True)
                records = df.head(6).to_dict(orient="records")
                # 序列化 date/datetime 对象，避免 JSON 编码失败
                for r in records:
                    for k, v in r.items():
                        if isinstance(v, (date, datetime)):
                            r[k] = v.isoformat()
                # ── 时效守卫：as_of_date + freshness（90 天界，各指标独立）──
                result[key] = self._with_freshness(key, records)
            else:
                # 可观测性（2026-09-08 审计）：宏观指标失败/空返回时此前静默置 []
                # ——宏观分析师看不到该维度却无日志可查。空返回 MUST 留 ERROR。
                logger.error("宏观指标 %s 拉取失败/返回空", key)
                result[key] = []

        _safe_macro("cpi", ak.macro_china_cpi)
        _safe_macro("pmi", ak.macro_china_pmi)
        _safe_macro("m2", ak.macro_china_money_supply)
        _safe_macro("lpr", ak.macro_china_lpr)

        return result

    # ── 新闻资讯 ──

    def fetch_news(self, stock_code: str, limit: int = 20) -> list[dict]:
        """拉取个股新闻资讯（东方财富）。

        返回 list[dict]，每条含 title、content、datetime、source。
        失败返回空列表。
        """
        df = _call_ak(ak.stock_news_em, symbol=stock_code)
        if df is None or df.empty:
            # 可观测性（2026-09-08 审计）：新闻是舆情分析师唯一数据源，失败静默
            # 返回 [] 会让舆情维度无数据却无日志可查。空返回 MUST 留 ERROR。
            logger.error("个股新闻拉取失败/返回空（舆情数据缺失）: %s", stock_code)
            return []
        df = df.head(limit)
        # 标准化列名
        col_map = {
            "新闻标题": "title",
            "新闻内容": "content",
            "发布时间": "datetime",
            "文章来源": "source",
            "新闻链接": "url",
        }
        df = df.rename(columns={k: v for k, v in col_map.items() if k in df.columns})
        records: list[dict] = df.to_dict(orient="records")
        # 序列化 date/datetime 对象
        for r in records:
            for k, v in r.items():
                if isinstance(v, (date, datetime)):
                    r[k] = v.isoformat()
            r.setdefault("title", "")
            r.setdefault("content", "")
            r.setdefault("datetime", "")
            r.setdefault("source", "")
        return records

    def fetch_announcements(self, stock_code: str, days: int = 180) -> list[dict]:
        """拉取个股公告列表（巨潮 cninfo，近 days 天）。

        返回 list[dict]：title/date/category/url。失败或空返回 []（降级语义同 fetch_news）。
        """
        end = date.today()
        start = end - timedelta(days=days)
        df = _call_ak(
            ak.stock_zh_a_disclosure_report_cninfo,
            symbol=stock_code,
            start_date=start.strftime("%Y%m%d"),
            end_date=end.strftime("%Y%m%d"),
        )
        if df is None or df.empty:
            logger.error("公告列表拉取失败/返回空（公告信源缺失）: %s", stock_code)
            return []
        rows: list[dict] = []
        for _, row in df.head(10).iterrows():
            rows.append(
                {
                    "title": str(row.get("公告标题") or ""),
                    "date": str(row.get("公告日期") or ""),
                    "category": str(row.get("公告类型") or ""),
                    "url": str(row.get("网址") or ""),
                }
            )
        return rows

    def fetch_earnings_forecasts(self, report_period: str | None = None) -> list[dict]:
        """拉取业绩预告（东财 ``stock_yjyg_em``，按报告期）。

        ``report_period`` 接受 8 位串（``20250331``）/ ISO 串 / date；缺省 = 今日之前
        最近的季度末（``_default_report_period``）。返回 list[dict]（字段口径见
        docs/evals/metrics.md §1.15）：``code``（6 位归一）/ ``name`` /
        ``report_period``（ISO）/ ``forecast_type``（源取值原样）/ ``change_low`` /
        ``change_high``（文本区间解析，缺则源单值兜底，再缺 None 不折算 0）/
        ``announce_date`` / ``available_at``（= 公告日，时点截断依据）/
        ``source``（``eastmoney``）/ ``source_record_id``（``预测指标|公告日期`` 稳定键）。

        取数口径 = 归母净利润行（源多指标行只取该口径）；代码/公告日缺失行跳过
        （无稳定键或无可得时点，不落库）并记 WARNING。

        失败/空 → ``[]`` + ``logger.error``（逐股明细类既有约定），失败时
        ``sources_seen["earnings_forecast"]`` 记 ``none``、源可达但空记 ``eastmoney``
        ——日批据此区分「请求失败」与「该报告期无记录」，MUST NOT 以零条新增冒充成功。
        """
        period = _norm_report_period(report_period) or _default_report_period()
        df = _call_ak(ak.stock_yjyg_em, date=period.replace("-", ""))
        if df is None:
            logger.error("业绩预告拉取失败（信源缺失）: report_period=%s", period)
            self.sources_seen["earnings_forecast"].add("none")
            return []
        if df.empty:
            logger.error("业绩预告返回空（该报告期无记录）: report_period=%s", period)
            self.sources_seen["earnings_forecast"].add(_FORECAST_SOURCE)
            return []
        rows: list[dict] = []
        skipped = 0
        for _, raw in df.iterrows():
            indicator = raw.get(_FORECAST_INDICATOR_COL)
            if indicator is None or pd.isna(indicator) or str(indicator) != _FORECAST_INDICATOR:
                continue  # 非归母净利润口径行：不取
            code = _norm_six_digit_code(raw.get(_FORECAST_CODE_COL))
            announce = _norm_date_iso(raw.get(_FORECAST_ANNOUNCE_COL))
            if not code or not announce:
                skipped += 1
                continue
            text = str(raw.get(_FORECAST_TEXT_COL) or "")
            low, high = _parse_change_range(text, _safe_float(raw.get(_FORECAST_MAGNITUDE_COL)))
            name = raw.get(_FORECAST_NAME_COL)
            name_text = None if name is None or pd.isna(name) else str(name).strip() or None
            forecast_type = raw.get(_FORECAST_TYPE_COL)
            rows.append(
                {
                    "code": code,
                    "name": name_text,
                    "report_period": period,
                    "forecast_type": (
                        None
                        if forecast_type is None or pd.isna(forecast_type)
                        else str(forecast_type).strip() or None
                    ),
                    "change_low": low,
                    "change_high": high,
                    "announce_date": announce,
                    "available_at": announce,
                    "source": _FORECAST_SOURCE,
                    "source_record_id": f"{_FORECAST_INDICATOR}|{announce}",
                }
            )
        if skipped:
            logger.warning(
                "业绩预告跳过代码/公告日缺失行 %d 条（不可落库）: report_period=%s",
                skipped,
                period,
            )
        self.sources_seen["earnings_forecast"].add(_FORECAST_SOURCE)
        return rows

    # ── add-convertible-bond-coverage：转债标的 / 行情 / 条款事件（详见模块常量注释）──

    def fetch_cb_master(self) -> list[dict]:
        """拉取可转债标的主表（东财 ``bond_zh_cov``，全市场）。

        返回 list[dict]：``code``（6 位归一）/ ``name`` / ``stock_code``（正股代码）/
        ``convert_price``（转股价，元）/ ``premium_rate``（转股溢价率，**%** 原样）/
        ``remain_scale``（**恒 None**：该源无剩余规模列，MUST NOT 以发行规模冒充）/
        ``rating``（信用评级；空串 → None）。

        代码缺失行跳过（无主键不可落库）并记 WARNING；未上市/缺要素行照落、字段如实
        None（不估算不剔除）。失败/空 → ``[]`` + ERROR（明细类约定），失败时
        ``sources_seen["cb_master"]`` 记 ``none``、可达记 ``eastmoney``。
        """
        df = _call_ak(ak.bond_zh_cov)
        if df is None or df.empty:
            logger.error("可转债标的拉取失败/返回空（信源缺失）: bond_zh_cov")
            self.sources_seen["cb_master"].add("none")
            return []
        rows: list[dict] = []
        skipped = 0
        for _, raw in df.iterrows():
            code = _norm_six_digit_code(raw.get(_CB_MASTER_CODE_COL))
            if not code:
                skipped += 1
                continue
            rows.append(
                {
                    "code": code,
                    "name": _text_or_none(raw.get(_CB_MASTER_NAME_COL)),
                    "stock_code": _norm_six_digit_code(raw.get(_CB_MASTER_STOCK_COL)),
                    "convert_price": _safe_float(raw.get(_CB_MASTER_CONVERT_COL)),
                    "premium_rate": _safe_float(raw.get(_CB_MASTER_PREMIUM_COL)),
                    "remain_scale": None,  # 源无剩余规模列（不拿发行规模冒充）
                    "rating": _text_or_none(raw.get(_CB_MASTER_RATING_COL)),
                }
            )
        rows.sort(key=lambda row: str(row["code"]))
        if skipped:
            logger.warning("可转债标的跳过代码缺失行 %d 条（无主键不可落库）", skipped)
        self.sources_seen["cb_master"].add(_CB_MASTER_SOURCE)
        return rows

    def fetch_cb_quotes(self) -> list[dict]:
        """拉取沪深可转债实时行情快照（新浪 ``bond_zh_hs_cov_spot``）。

        返回 list[dict]：``code``（6 位归一）/ ``close``（``trade``，元）/
        ``amount``（``amount``，元，源单位原样不换算）。``trade`` 缺失或 ≤ 0
        （停牌/零成交）→ 跳过该行并计数（WARNING），MUST NOT 折算 0 冒充价格。

        失败/空 → ``[]`` + ERROR；``sources_seen["cb_quotes"]`` 记 ``sina`` / ``none``。
        """
        df = _call_ak(ak.bond_zh_hs_cov_spot)
        if df is None or df.empty:
            logger.error("可转债行情拉取失败/返回空（信源缺失）: bond_zh_hs_cov_spot")
            self.sources_seen["cb_quotes"].add("none")
            return []
        rows: list[dict] = []
        skipped = 0
        for _, raw in df.iterrows():
            code = _norm_six_digit_code(raw.get("code"))
            close = _safe_float(raw.get("trade"))
            if not code or close is None or close <= 0:
                skipped += 1
                continue
            rows.append({"code": code, "close": close, "amount": _safe_float(raw.get("amount"))})
        rows.sort(key=lambda row: str(row["code"]))
        if skipped:
            logger.warning("可转债行情跳过无有效价行 %d 条（停牌/零成交，不折算 0）", skipped)
        self.sources_seen["cb_quotes"].add(_CB_QUOTES_SOURCE)
        return rows

    def fetch_cb_redeem_events(self) -> list[dict]:
        """拉取强赎条款事件（集思录 ``bond_cb_redeem_jsl``，全市场）。

        返回 list[dict]：``code`` / ``name`` / ``trigger_price``（强赎触发价）/
        ``trigger_ratio``（强赎触发比，% 原样）/ ``count_text``（强赎天计数**原样文本**，
        形如 ``"12/15 | 30"``；解析归状态推导层）/ ``last_trade_date``（归一 ISO）/
        ``remain_scale``（剩余规模，**亿元**，源单位原样）/ ``redeem_status``（强赎状态，
        供状态推导）/ ``raw_json``（源行逐字留痕，审计可辨）。

        代码缺失行跳过并记 WARNING；失败/空 → ``[]`` + ERROR（明细类约定），失败时
        ``sources_seen["cb_redeem"]`` 记 ``none``、可达记 ``jisilu``。
        """
        df = _call_ak(ak.bond_cb_redeem_jsl)
        if df is None or df.empty:
            logger.error("强赎事件拉取失败/返回空（信源缺失）: bond_cb_redeem_jsl")
            self.sources_seen["cb_redeem"].add("none")
            return []
        rows: list[dict] = []
        skipped = 0
        for _, raw in df.iterrows():
            code = _norm_six_digit_code(raw.get(_CB_REDEEM_CODE_COL))
            if not code:
                skipped += 1
                continue
            rows.append(
                {
                    "code": code,
                    "name": _text_or_none(raw.get(_CB_REDEEM_NAME_COL)),
                    "trigger_price": _safe_float(raw.get(_CB_REDEEM_TRIGGER_PRICE_COL)),
                    "trigger_ratio": _safe_float(raw.get(_CB_REDEEM_TRIGGER_RATIO_COL)),
                    "count_text": _text_or_none(raw.get(_CB_REDEEM_COUNT_COL)),
                    "last_trade_date": _norm_date_iso(raw.get(_CB_REDEEM_LAST_TRADE_COL)),
                    "remain_scale": _safe_float(raw.get(_CB_REDEEM_REMAIN_COL)),
                    "redeem_status": _text_or_none(raw.get(_CB_REDEEM_STATUS_COL)),
                    "raw_json": _raw_json(
                        {str(key): _jsonable(value) for key, value in raw.items()}
                    ),
                }
            )
        rows.sort(key=lambda row: str(row["code"]))
        if skipped:
            logger.warning("强赎事件跳过代码缺失行 %d 条（无主键不可落库）", skipped)
        self.sources_seen["cb_redeem"].add(_CB_REDEEM_SOURCE)
        return rows

    def fetch_cb_adj_logs(self, code: str) -> list[dict]:
        """拉取单只转债的转股价调整（下修）历史（集思录 ``bond_cb_adj_logs_jsl``）。

        **逐代码接口**（无全市场批量模式）——调用方按「转股价变化触发」的有界集合取数
        （见 ``outcome/events/cb_sync.py``）。返回 list[dict]：``code`` / ``name`` /
        ``meeting_date``（股东大会日，归一 ISO）/ ``convert_price_before`` /
        ``convert_price_after`` / ``effective_date``（新转股价生效日期）/ ``raw_json``。

        无下修记录 → ``[]``（源可达、空表，**非失败**：``sources_seen["cb_adj"]`` 记
        ``jisilu``）；请求失败 → ``[]`` + ERROR + 记 ``none``。单次调用成败另经
        ``last_cb_adj_failed`` 留痕（逐代码循环里 ``sources_seen`` 差集无法区分
        「重复失败」与「本次无记录」，先例 ``last_spot_source``）。
        """
        df = _call_ak(ak.bond_cb_adj_logs_jsl, symbol=code)
        if df is None:
            logger.error("下修历史拉取失败（信源缺失）: code=%s", code)
            self.sources_seen["cb_adj"].add("none")
            self.last_cb_adj_failed = True
            return []
        self.last_cb_adj_failed = False
        rows: list[dict] = []
        for _, raw in df.iterrows():
            rows.append(
                {
                    "code": code,
                    "name": _text_or_none(raw.get(_CB_ADJ_NAME_COL)),
                    "meeting_date": _norm_date_iso(raw.get(_CB_ADJ_MEETING_COL)),
                    "convert_price_before": _safe_float(raw.get(_CB_ADJ_BEFORE_COL)),
                    "convert_price_after": _safe_float(raw.get(_CB_ADJ_AFTER_COL)),
                    "effective_date": _norm_date_iso(raw.get(_CB_ADJ_EFFECTIVE_COL)),
                    "raw_json": _raw_json(
                        {str(key): _jsonable(value) for key, value in raw.items()}
                    ),
                }
            )
        self.sources_seen["cb_adj"].add(_CB_ADJ_SOURCE)
        return rows

    def fetch_research_reports(self, stock_code: str) -> list[dict]:
        """拉取个股券商研报列表（东财）。

        返回 list[dict]：title/org/rating/publish_date/recent_report_count/
        eps_forecasts/pe_forecasts/pdf_url。

        字段与东财真实列名对齐（机构/日期）；该接口不提供目标价，不再保留恒空占位
        （add-research-report-dataplane：此前读 research机构/报告日期/目标价 三个不存在
        的列名，机构/日期自上线起恒空）。失败或空返回 []。
        """
        df = _call_ak(ak.stock_research_report_em, symbol=stock_code)
        if df is None or df.empty:
            logger.error("券商研报拉取失败/返回空（研报信源缺失）: %s", stock_code)
            return []
        eps_cols: list[tuple[int, str]] = []
        pe_cols: list[tuple[int, str]] = []
        for column in df.columns:
            text = str(column)
            eps_match = re.match(r"^(\d{4})-盈利预测-收益$", text)
            if eps_match:
                eps_cols.append((int(eps_match.group(1)), text))
                continue
            pe_match = re.match(r"^(\d{4})-盈利预测-市盈率$", text)
            if pe_match:
                pe_cols.append((int(pe_match.group(1)), text))
        rows: list[dict] = []
        for _, row in df.head(8).iterrows():
            eps: dict[str, float] = {}
            for year, column in eps_cols:
                value = row.get(column)
                if pd.notna(value):
                    eps[str(year)] = float(value)
            pe: dict[str, float] = {}
            for year, column in pe_cols:
                value = row.get(column)
                if pd.notna(value):
                    pe[str(year)] = float(value)
            recent = row.get("近一月个股研报数")
            rows.append(
                {
                    "title": str(row.get("报告名称") or ""),
                    "org": str(row.get("机构") or ""),
                    "rating": str(row.get("东财评级") or ""),
                    "publish_date": str(row.get("日期") or ""),
                    "recent_report_count": int(recent) if pd.notna(recent) else None,
                    "eps_forecasts": eps,
                    "pe_forecasts": pe,
                    "pdf_url": str(row.get("报告PDF链接") or "") or None,
                }
            )
        return rows

    def fetch_share_unlock(self, stock_code: str) -> list[dict]:
        """拉取个股限售解禁排队（东财）。

        返回 list[dict]：date/shares/market_value/pct_float。失败或空返回 []。
        """
        df = _call_ak(ak.stock_restricted_release_queue_em, symbol=stock_code)
        if df is None or df.empty:
            logger.error("限售解禁拉取失败/返回空（解禁信源缺失）: %s", stock_code)
            return []
        rows: list[dict] = []
        for _, row in df.head(8).iterrows():
            rows.append(
                {
                    "date": str(row.get("解禁时间") or ""),
                    "shares": row.get("解禁数量"),
                    "market_value": row.get("实际解禁市值"),
                    "pct_float": row.get("占解禁前流通市值比例"),
                }
            )
        return rows

    def fetch_block_trades(self, stock_code: str, days: int = 30) -> list[dict]:
        """拉取个股大宗交易明细（东财按日期区间拉全市场后过滤，近 days 天）。

        返回 list[dict]：date/price/volume/amount/premium/buyer/seller。失败或空返回 []。
        """
        end = date.today()
        start = end - timedelta(days=days)
        df = _call_ak(
            ak.stock_dzjy_mrmx,
            symbol="A股",
            start_date=start.strftime("%Y%m%d"),
            end_date=end.strftime("%Y%m%d"),
        )
        if df is None or df.empty:
            logger.error("大宗交易拉取失败/返回空（大宗信源缺失）: %s", stock_code)
            return []
        if "股票代码" not in df.columns:
            # 空数据日/维护窗口信源会返回非空但缺列的变体——按契约降级 []，与真空结果区分记录
            logger.warning("大宗交易信源返回缺「股票代码」列（空数据日变体）: %s", stock_code)
            return []
        df = df[df["股票代码"].astype(str) == stock_code]
        rows: list[dict] = []
        for _, row in df.head(10).iterrows():
            rows.append(
                {
                    "date": str(row.get("交易日期") or ""),
                    "price": row.get("成交价格"),
                    "volume": row.get("成交量"),
                    "amount": row.get("成交金额"),
                    "premium": row.get("溢价率"),
                    "buyer": str(row.get("买方营业部") or ""),
                    "seller": str(row.get("卖方营业部") or ""),
                }
            )
        return rows

    def fetch_peer_data(self, stock_codes: list[str]) -> pd.DataFrame | None:
        """逐标的抓取同业估值组（name/PE/PB/total_mv）+ 财务组（revenue_yoy/netprofit_yoy/gross_margin/report_period）。

        估值组复用 _quote_via_chain 三级链；total_mv 由 quote.market_cap（元）÷1e8 归一亿元。
        财务组复用 fetch_latest_period_snapshot（与主标的快照同源同口径），独立 try 边界：
        失败仅财务列置 None，不丢行不拖垮估值组（字段组级降级，spec analyst-data-sources）。
        单标的行情失败或无 PE/PB 跳过不拖垮整批；全部失败或输入空返回 None。
        spot 表惰性共享：腾讯主源健康时逐标的 1 请求、零 spot 调用；腾讯
        失败后首个标的触发一次全市场 spot 拉取，批内复用（N 标的 1×）。
        """
        codes = [str(c).strip() for c in (stock_codes or []) if str(c).strip()]
        if not codes:
            return None
        spot_df: pd.DataFrame | None = None
        rows: list[dict] = []
        for code in codes:
            try:
                q, spot_df = self._quote_via_chain(code, spot_df)
            except Exception as e:
                logger.warning("同业 %s 行情抓取失败，跳过: %s", code, e)
                continue
            pe = q.get("PE") or q.get("pe")
            pb = q.get("PB") or q.get("pb")
            # 停牌 peer 的 NaN PE/PB（东财 spot 实测行为）按缺数归一——NaN 真值
            # 直通会毒化同业均值（终审 C1 同源问题）
            if pe is not None and pd.isna(pe):
                pe = None
            if pb is not None and pd.isna(pb):
                pb = None
            if pe is None and pb is None:
                logger.warning("同业 %s 无 PE/PB（全回退失败），跳过", code)
                continue
            mc = q.get("market_cap")
            if mc is not None and pd.isna(mc):
                mc = None
            row = {
                "name": q.get("name") or code,
                "code": code,
                "PE": pe,
                "PB": pb,
                "total_mv": round(float(mc) / 1e8, 2) if mc is not None else None,
                "revenue_yoy": None,
                "netprofit_yoy": None,
                "gross_margin": None,
                "report_period": None,
            }
            # 财务组：独立 try 边界，失败不丢行（字段组级降级）
            try:
                snap = self.fetch_latest_period_snapshot(code)
                row["revenue_yoy"] = snap.get("营收同比(%)")
                row["netprofit_yoy"] = snap.get("归母净利同比(%)")
                row["gross_margin"] = snap.get("毛利率(%)")
                row["report_period"] = snap.get("报告日")
            except Exception as e:
                logger.warning("同业 %s 财务组抓取失败，字段置缺失: %s", code, e)
            rows.append(row)
        if not rows:
            return None
        # 出口根因归一（终审 C1）：混合行 DataFrame 构造把 None 强转回 float64
        # NaN 毒化同业均值——出口必须 _normalize_nan
        return self._normalize_nan(
            pd.DataFrame(
                rows,
                columns=[
                    "name",
                    "code",
                    "PE",
                    "PB",
                    "total_mv",
                    "revenue_yoy",
                    "netprofit_yoy",
                    "gross_margin",
                    "report_period",
                ],
            )
        )

    # ── add-market-snapshot T5：全市场快照取数包装（日批/回填共用） ──────────
    # ── add-market-data-fallback：全市场 spot 双源回退（东财 → 新浪） ─────────

    def fetch_market_spot(self) -> pd.DataFrame | None:
        """全市场 spot 表：东财主源 → 新浪回退 → None（列映射由日批负责）。

        add-market-data-fallback：东财行情域 IP 封禁（#325）下主源恒空，备用源
        新浪 ``stock_zh_a_spot`` 经 ``_map_sina_spot_to_em`` 归一为东财列形
        （缺口清单见该函数 docstring）。主源失败/空表/缺「代码」列/空壳表
        （代码列全空）均按源失败处理，继续下一源；两源皆失败 → None 并留 ERROR
        （调用方按既有失败语义告警/重试，MUST NOT 静默写空快照）。实际生效源
        记入 ``sources_seen["market_spot"]`` 与 ``last_spot_source``（日批摘要）。

        issue #602：两源皆失败时按源留痕末次失败明细（``last_spot_failure``，
        形态 ``{源: {func, error, attempts}}``，空表/缺代码列以
        ``空表/缺「代码」列`` 记形态、attempt=1）；任一源成功即清空——日批
        据此拼装带源级明细的 ``SnapshotError``（流入 job_runs.error 与
        meta.last_error，D5 告警可判读）。
        """
        self.last_spot_failure = {}
        em_fail: dict[str, Any] = {}
        df = _call_ak(ak.stock_zh_a_spot_em, failure_sink=em_fail)
        if _has_usable_codes(df):
            self.sources_seen["market_spot"].add("eastmoney")
            self.last_spot_source = "eastmoney"
            return df
        if df is not None:
            # 拉到了表但不可用（空表/缺「代码」列/空壳表）：sink 无异常记录，补形态
            em_fail.setdefault("func", "stock_zh_a_spot_em")
            em_fail.setdefault("error", "空表/缺「代码」列")
            em_fail.setdefault("attempts", 1)
        elif not em_fail:
            em_fail = {
                "func": "stock_zh_a_spot_em",
                "error": "返回 None",
                "attempts": _AK_MAX_RETRIES,
            }
        logger.warning("东财全市场 spot 不可用（失败/空表/缺「代码」列），回退新浪源")
        sina_fail: dict[str, Any] = {}
        sina = _call_ak(ak.stock_zh_a_spot, failure_sink=sina_fail)
        if isinstance(sina, pd.DataFrame) and not sina.empty:
            mapped = _map_sina_spot_to_em(sina)
            if _has_usable_codes(mapped):
                self.sources_seen["market_spot"].add("sina")
                self.last_spot_source = "sina"
                return mapped
        if not sina_fail:
            # 无异常留痕 = 拉到了表但不可用（None / 空表 / 映射后仍缺「代码」列）
            sina_fail = {
                "func": "stock_zh_a_spot",
                "error": "返回 None" if sina is None else "空表/缺「代码」列",
                "attempts": _AK_MAX_RETRIES if sina is None else 1,
            }
        logger.error("全市场 spot 双源均失败（东财 + 新浪），返回 None")
        self.sources_seen["market_spot"].add("none")
        self.last_spot_source = None
        self.last_spot_failure = {"eastmoney": em_fail, "sina": sina_fail}
        return None

    def _fetch_tencent_ref_chunks(
        self, bare_codes: list[str], *, require: str | None, label: str
    ) -> dict[str, dict[str, float]] | None:
        """腾讯批量报价分片取数（``fetch_market_caps_bulk``/``fetch_market_ref_bulk`` 共用）。

        ≤100 码/批、批间小睡、每批最多 ``_TENCENT_BATCH_ATTEMPTS`` 次；``require``
        为批内可用性判据（该键存在才计入，缺键码在批过滤后为空视同整批不可解析
        触发重试）；``label`` 只用于日志。任一批重试耗尽 → ERROR + None
        （MUST NOT 以部分批次冒充成功）。
        """
        ref: dict[str, dict[str, float]] = {}
        chunks = [
            bare_codes[position : position + _TENCENT_BATCH_CHUNK]
            for position in range(0, len(bare_codes), _TENCENT_BATCH_CHUNK)
        ]
        for batch_no, chunk in enumerate(chunks, start=1):
            if batch_no > 1:
                time.sleep(_TENCENT_BATCH_SLEEP_S)
            symbols = ",".join(self._to_sina_symbol(code) for code in chunk)
            parsed: dict[str, dict[str, float]] | None = None
            for attempt in range(1, _TENCENT_BATCH_ATTEMPTS + 1):
                try:
                    resp = requests.get(
                        f"https://qt.gtimg.cn/q={symbols}",
                        timeout=_TENCENT_BATCH_TIMEOUT_S,
                    )
                    raw = _parse_tencent_batch_ref(resp.content.decode("gbk"))
                    parsed = {
                        code: values
                        for code, values in raw.items()
                        if require is None or require in values
                    }
                except Exception as e:
                    parsed = None
                    logger.warning(
                        "腾讯批量%s取数失败（第 %d/%d 批，第 %d/%d 次）: %s",
                        label,
                        batch_no,
                        len(chunks),
                        attempt,
                        _TENCENT_BATCH_ATTEMPTS,
                        e,
                    )
                else:
                    if parsed:
                        break
                    logger.warning(
                        "腾讯批量%s整批不可解析（第 %d/%d 批，第 %d/%d 次）",
                        label,
                        batch_no,
                        len(chunks),
                        attempt,
                        _TENCENT_BATCH_ATTEMPTS,
                    )
                if attempt < _TENCENT_BATCH_ATTEMPTS:
                    time.sleep(_TENCENT_BATCH_RETRY_SLEEP_S)
            if not parsed:
                logger.error(
                    "腾讯批量%s取数重试耗尽（第 %d/%d 批，%d 码，%d 次）",
                    label,
                    batch_no,
                    len(chunks),
                    len(chunk),
                    _TENCENT_BATCH_ATTEMPTS,
                )
                return None
            ref.update(parsed)

        missing = [code for code in bare_codes if code not in ref]
        if missing:
            logger.warning(
                "腾讯批量%s覆盖不齐：缺失 %d/%d 码（例：%s）",
                label,
                len(missing),
                len(bare_codes),
                missing[:5],
            )
        return ref

    @staticmethod
    def _unique_bare_codes(codes: Sequence[str]) -> list[str]:
        bare_codes: list[str] = []
        for raw in codes:
            normalized = _strip_exchange_prefix(raw)
            if normalized and normalized not in bare_codes:
                bare_codes.append(normalized)
        return bare_codes

    def fetch_market_caps_bulk(self, codes: Sequence[str]) -> dict[str, float] | None:
        """腾讯批量报价取流通市值（design「市值兜底源（腾讯批量）」）：``{裸码: 元}``。

        spot 无 ``流通市值`` 列（新浪回退列形）时的真实市值兜底源——按
        「快照同源 spot 优先 → 腾讯批量兜底」链式尝试的第二源，采用时调用方
        在指标行留痕 ``cap_source=tencent``。分片/重试口径见
        ``_fetch_tencent_ref_chunks``；重试耗尽 → ERROR + None（调用方
        ``cap_data_missing``，MUST NOT 以成交额等替代口径冒充）；个别码缺失
        （停牌/退市/市值字段空）→ WARNING 并返回已解析子集（覆盖是否够用交调用方
        判定）。成功记入 ``sources_seen["market_cap"]``。
        """
        bare_codes = self._unique_bare_codes(codes)
        if not bare_codes:
            logger.warning("腾讯批量市值取数：无有效代码（入参 %d 个）", len(codes))
            return None

        ref = self._fetch_tencent_ref_chunks(bare_codes, require="float_cap", label="市值")
        if ref is None:
            return None
        self.sources_seen["market_cap"].add("tencent")
        return {code: values["float_cap"] for code, values in ref.items()}

    def fetch_market_ref_bulk(self, codes: Sequence[str]) -> dict[str, dict[str, float]] | None:
        """腾讯批量报价取参考数据（extend-factor-library-coverage §8）：
        ``{裸码: {float_cap, total_cap, turnover}}``。

        口径：市值元（亿 ×1e8），换手率**小数**（上游百分数 ÷100，与
        ``market_ref_daily.turnover`` 同口径）。分片/重试/覆盖不齐口径同
        ``fetch_market_caps_bulk``；整批重试耗尽 → None（未披露字段不出现在
        子 dict 里，不以 0 冒充）。成功记入 ``sources_seen["market_ref"]``。
        """
        bare_codes = self._unique_bare_codes(codes)
        if not bare_codes:
            logger.warning("腾讯批量参考数据取数：无有效代码（入参 %d 个）", len(codes))
            return None

        ref = self._fetch_tencent_ref_chunks(bare_codes, require=None, label="参考数据")
        if ref is None:
            return None
        self.sources_seen["market_ref"].add("tencent")
        return ref

    def fetch_trade_calendar(self) -> list[str] | None:
        """全历史交易日历（``tool_trade_date_hist_sina``）→ 升序去重的 ``YYYY-MM-DD``。

        ``trade_date`` 列值可能是 date/datetime/str 混合，统一归一；缺列/空表/
        全不可解析 → None（D4：宁可日批抛错，不写空日历当权威）。
        """
        df = _call_ak(ak.tool_trade_date_hist_sina)
        if not isinstance(df, pd.DataFrame) or df.empty:
            logger.warning("交易日历拉取失败/空（返回 None）")
            return None
        col = _pick_col(df, ("trade_date",))
        if col is None:
            logger.warning("交易日历缺 trade_date 列（返回 None）")
            return None
        dates = {iso for iso in (_norm_date_iso(v) for v in df[col]) if iso}
        if not dates:
            logger.warning("交易日历全部不可解析（返回 None）")
            return None
        return sorted(dates)

    def fetch_listing_info(self) -> list[dict] | None:
        """沪（三块板变体）+ 深 + 北上市清单 → ``[{"code","name","list_date"}]``。

        每源独立 try：单交易所失败不拖垮其余（代码归一 6 位字符串；``list_date``
        归一 ``YYYY-MM-DD`` 或 None，不编造）。全源失败 → None。
        """
        frames: list[pd.DataFrame] = []
        for board in _SH_LISTING_BOARDS:
            try:
                df = _call_ak(ak.stock_info_sh_name_code, symbol=board)
            except Exception as e:
                logger.warning("上市清单 沪%s 拉取失败，跳过: %s", board, e)
                continue
            if isinstance(df, pd.DataFrame) and not df.empty:
                frames.append(df)
        try:
            df = _call_ak(ak.stock_info_sz_name_code)
        except Exception as e:
            logger.warning("上市清单 深市拉取失败，跳过: %s", e)
        else:
            if isinstance(df, pd.DataFrame) and not df.empty:
                frames.append(df)
        try:
            df = _call_ak(ak.stock_info_bj_name_code)
        except Exception as e:
            logger.warning("上市清单 北交所拉取失败，跳过: %s", e)
        else:
            if isinstance(df, pd.DataFrame) and not df.empty:
                frames.append(df)

        rows: list[dict] = []
        for df in frames:
            rows.extend(_listing_rows(df))
        if not rows:
            logger.warning("上市清单全源失败/不可用（返回 None）")
            return None
        return rows

    def fetch_delist_lists(self) -> list[dict]:
        """沪 + 深退市清单合并 → ``[{"code","name","list_date","delist_date","source"}]``。

        口径（docs/evals/metrics.md §1.16，实施者不得自行改）：

        - 沪 ``stock_info_sh_delist`` 实测列 ``公司代码/公司简称/上市日期/暂停上市日期``：
          日期列是「**暂停上市日期**」而非交易所正式退市日 → 映射 ``delist_date`` 并保留
          ``source="sh_suspend"`` 供审计（消费方不得读作交易所退市日）；
        - 深 ``stock_info_sz_delist`` 实测列 ``证券代码/证券简称/上市日期/终止上市日期``
          → ``source="sz_delist"``；
        - 每源独立取数：单源失败/空（含列名漂移）只记 ERROR 并继续另一源——明细类
          约定；两源皆失败/空 → ``[]`` + ``logger.error``（不以空表冒充成功）；
        - ``list_date``/``delist_date`` 不可解析或缺失 → ``None``（不编造）。

        实际生效源记入 ``sources_seen["delist"]``（``sh_suspend`` / ``sz_delist`` /
        全失败记 ``none``）。抓取端点无参数（两接口均为全量清单）。
        """
        rows: list[dict] = []
        for spec in _DELIST_SOURCE_SPECS:
            label = str(spec["label"])
            source = str(spec["source"])
            func = getattr(ak, str(spec["func_name"]), None)
            if func is None:
                logger.error("退市清单 %s所接口不可用（akshare 缺 %s）", label, spec["func_name"])
                continue
            try:
                df = _call_ak(func)
            except Exception as e:  # noqa: BLE001 - 单源失败不拖垮另一源（明细类约定）
                logger.error("退市清单 %s所拉取异常，跳过: %s", label, e)
                continue
            parsed = _delist_rows(df, source=source, spec=spec)
            if parsed:
                rows.extend(parsed)
                self.sources_seen["delist"].add(source)
            else:
                logger.error("退市清单 %s所失败/空（返回/列名漂移）", label)
        if not rows:
            logger.error("退市清单全源失败/空（返回空列表）")
            self.sources_seen["delist"].add("none")
        return rows

    def fetch_symbol_history_raw_qfq(self, code: str, start: str, end: str) -> pd.DataFrame | None:
        """逐票历史日线双口径（回填用）：raw（``adjust=""``）+ qfq 两次调用按「日期」内连接。

        输出列 ``[日期, 开盘, 最高, 最低, 收盘_raw, 收盘_qfq, 成交量, 成交额]``（成交量取
        raw 口径、单位为手；成交额取 raw 口径、单位为元；最高/最低取 raw 口径、未复权原值
        ——面板按复权因子派生 qfq 口径，与日批快照语义一致；extend-backfill-high-low），
        按日期升序。主源东财 ``stock_zh_a_hist``；任一腿失败/空/缺列或按日期无交集 →
        回退新浪 ``stock_zh_a_daily`` 双口径（add-market-data-fallback：东财行情域 IP
        封禁 #325 后回填同为东财单源，与日批 spot 同款回退）。两源皆失败 → None
        （不产出半口径数据）。
        """
        merged = self._fetch_symbol_history_em(code, start, end)
        if merged is not None:
            return merged
        logger.info("东财历史日线双口径不可用，回退新浪源: %s", code)
        merged = self._fetch_symbol_history_sina(code, start, end)
        if merged is None:
            logger.error("历史日线双口径两源均失败: %s", code)
        return merged

    def _fetch_symbol_history_em(self, code: str, start: str, end: str) -> pd.DataFrame | None:
        """东财双口径腿（raw + qfq）；任一腿失败/空/缺列或按日期无交集 → None。"""
        raw = _call_ak(
            ak.stock_zh_a_hist,
            symbol=code,
            period="daily",
            start_date=start,
            end_date=end,
            adjust="",
        )
        if not isinstance(raw, pd.DataFrame) or raw.empty:
            logger.warning("历史日线 raw 腿失败/空: %s", code)
            return None
        if not {"日期", "开盘", "最高", "最低", "收盘", "成交量", "成交额"} <= set(raw.columns):
            logger.warning("历史日线 raw 腿缺列: %s", code)
            return None
        qfq = _call_ak(
            ak.stock_zh_a_hist,
            symbol=code,
            period="daily",
            start_date=start,
            end_date=end,
            adjust="qfq",
        )
        if not isinstance(qfq, pd.DataFrame) or qfq.empty:
            logger.warning("历史日线 qfq 腿失败/空: %s", code)
            return None
        if not {"日期", "收盘"} <= set(qfq.columns):
            logger.warning("历史日线 qfq 腿缺列: %s", code)
            return None
        merged = pd.merge(
            raw[["日期", "开盘", "最高", "最低", "收盘", "成交量", "成交额"]].rename(
                columns={"收盘": "收盘_raw"}
            ),
            qfq[["日期", "收盘"]].rename(columns={"收盘": "收盘_qfq"}),
            on="日期",
            how="inner",
        )
        if merged.empty:
            logger.warning("历史日线 raw/qfq 按日期无交集: %s", code)
            return None
        return (
            merged[["日期", "开盘", "最高", "最低", "收盘_raw", "收盘_qfq", "成交量", "成交额"]]
            .sort_values("日期")
            .reset_index(drop=True)
        )

    def _fetch_symbol_history_sina(self, code: str, start: str, end: str) -> pd.DataFrame | None:
        """新浪双口径腿（回退）：``stock_zh_a_daily`` raw/qfq + 列名/单位归一。

        新浪返回英文小写列（``date``/``open``/``close``/``volume``）→ 归一为
        东财中文列后走同款「日期」内连接；成交量单位为股、东财为手 → ÷100
        保持 ``volume`` 口径一致（回填区与日批区混表可比）。
        任一腿失败/空/缺列 → None（不产出半口径数据）。
        """
        symbol = self._to_sina_symbol(code)
        required = {
            "": ("date", "open", "high", "low", "close", "volume", "amount"),
            "qfq": ("date", "close"),
        }
        frames: dict[str, pd.DataFrame] = {}
        for adjust, cols in required.items():
            df = _call_ak(
                ak.stock_zh_a_daily,
                symbol=symbol,
                start_date=start,
                end_date=end,
                adjust=adjust,
            )
            if not isinstance(df, pd.DataFrame) or df.empty:
                logger.warning("新浪历史日线腿失败/空 (adjust=%r): %s", adjust, code)
                return None
            if not set(cols) <= set(df.columns):
                logger.warning("新浪历史日线腿缺列 (adjust=%r): %s", adjust, code)
                return None
            frames[adjust] = df
        raw = frames[""].rename(
            columns={"date": "日期", "open": "开盘", "high": "最高", "low": "最低", "close": "收盘"}
        )
        qfq = frames["qfq"].rename(columns={"date": "日期", "close": "收盘"})
        merged = pd.merge(
            raw[["日期", "开盘", "最高", "最低", "收盘", "volume", "amount"]].rename(
                columns={"收盘": "收盘_raw", "volume": "成交量", "amount": "成交额"}
            ),
            qfq[["日期", "收盘"]].rename(columns={"收盘": "收盘_qfq"}),
            on="日期",
            how="inner",
        )
        if merged.empty:
            logger.warning("新浪历史日线 raw/qfq 按日期无交集: %s", code)
            return None
        merged["成交量"] = pd.to_numeric(merged["成交量"], errors="coerce") / _SINA_SHARES_PER_LOT
        merged["成交额"] = pd.to_numeric(merged["成交额"], errors="coerce")
        return (
            merged[["日期", "开盘", "最高", "最低", "收盘_raw", "收盘_qfq", "成交量", "成交额"]]
            .sort_values("日期")
            .reset_index(drop=True)
        )

    def fetch_symbol_share_history(self, code: str, start: str, end: str) -> pd.DataFrame | None:
        """参考数据回填源（extend-factor-library-coverage §9）：新浪不复权日线的
        流通股本与换手率。

        输出列 ``[date, close, outstanding_share, turnover]``（数值化、按日期升序）；
        ``turnover`` 为源值小数口径（不做二次换算）。源失败/空/缺任一必需列 →
        None（不产出半口径数据；调用方按 ``symbols_failed`` 计数）。
        """
        symbol = self._to_sina_symbol(code)
        df = _call_ak(
            ak.stock_zh_a_daily,
            symbol=symbol,
            start_date=start,
            end_date=end,
            adjust="",
        )
        required = {"date", "close", "outstanding_share", "turnover"}
        if not isinstance(df, pd.DataFrame) or df.empty:
            logger.warning("新浪流通股本历史失败/空: %s", code)
            return None
        if not required <= set(df.columns):
            logger.warning(
                "新浪流通股本历史缺列（需 %s）: %s",
                ",".join(sorted(required)),
                code,
            )
            return None
        out = df[["date", "close", "outstanding_share", "turnover"]].copy()
        for column in ("close", "outstanding_share", "turnover"):
            out[column] = pd.to_numeric(out[column], errors="coerce")
        return out.sort_values("date").reset_index(drop=True)
