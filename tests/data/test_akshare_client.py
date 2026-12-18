"""TDD tests for data/akshare_client.py — AKShare 数据清洗逻辑。

测试重点：
- 年报过滤（只保留报告日以 1231 结尾的行）
- 列名提取和重映射
- 缺失值处理（NaN → None）
- 数据降级策略（必需数据缺失报错，非必需标记 N/A）
API 调用用 mock，不测外部网络。
"""

from datetime import date
from pathlib import Path
from unittest.mock import patch

import pandas as pd
import pytest
import requests

from finance_agent.data.akshare_client import AKShareClient


@pytest.fixture
def client():
    return AKShareClient()


class TestFilterAnnualReports:
    """年报过滤：只保留 1231 结尾的报告日。"""

    def test_keeps_annual_only(self, client):
        df = pd.DataFrame(
            {
                "报告日": ["20241231", "20240930", "20240630", "20240331", "20231231"],
                "value": [1, 2, 3, 4, 5],
            }
        )
        result = client._filter_annual(df)
        assert len(result) == 2
        assert list(result["报告日"]) == ["20241231", "20231231"]

    def test_empty_dataframe(self, client):
        df = pd.DataFrame({"报告日": [], "value": []})
        result = client._filter_annual(df)
        assert len(result) == 0

    def test_no_annual_reports(self, client):
        df = pd.DataFrame({"报告日": ["20240930", "20240630"], "value": [1, 2]})
        result = client._filter_annual(df)
        assert len(result) == 0


class TestNormalizeNaN:
    """NaN → None 转换。"""

    def test_nan_becomes_none(self, client):
        df = pd.DataFrame({"a": [1.0, float("nan"), 3.0], "b": ["x", None, "z"]})
        result = client._normalize_nan(df)
        assert pd.isna(result.iloc[1]["a"])
        assert result.iloc[0]["a"] == 1.0


class TestFetchBalanceSheet:
    @patch("finance_agent.data.akshare_client.ak")
    def test_returns_annual_only(self, mock_ak, client):
        mock_ak.stock_financial_report_sina.return_value = pd.DataFrame(
            {
                "报告日": ["20241231", "20240930", "20231231"],
                "资产总计": [1000.0, 950.0, 900.0],
                "负债合计": [400.0, 380.0, 350.0],
            }
        )
        result = client.fetch_balance_sheet("600519")
        assert len(result) == 2
        assert "资产总计" in result.columns

    @patch("finance_agent.data.akshare_client.ak")
    def test_stocks_prefix_handling(self, mock_ak, client):
        """股票代码自动加 sh/sz 前缀。"""
        mock_ak.stock_financial_report_sina.return_value = pd.DataFrame(
            {"报告日": ["20241231", "20231231"], "资产总计": [100.0, 90.0]}
        )
        client.fetch_balance_sheet("600519")
        args = mock_ak.stock_financial_report_sina.call_args
        assert args[1]["stock"] == "sh600519" or args[0][0] == "sh600519"

    @patch("finance_agent.data.akshare_client.ak")
    def test_sz_prefix(self, mock_ak, client):
        mock_ak.stock_financial_report_sina.return_value = pd.DataFrame(
            {"报告日": ["20241231", "20231231"], "资产总计": [100.0, 90.0]}
        )
        client.fetch_balance_sheet("000858")
        args = mock_ak.stock_financial_report_sina.call_args
        stock_arg = args[1].get("stock", args[0][0] if args[0] else "")
        assert "sz000858" in stock_arg

    @patch("finance_agent.data.akshare_client.ak")
    def test_bj_920_segment_uses_bj_prefix(self, mock_ak, client):
        """北交所 92 新号段报表链 → bj（issue #397）；sh/sz 会拿到空响应。"""
        mock_ak.stock_financial_report_sina.return_value = pd.DataFrame(
            {"报告日": ["20241231", "20231231"], "资产总计": [100.0, 90.0]}
        )
        client.fetch_balance_sheet("920002")
        args = mock_ak.stock_financial_report_sina.call_args
        stock_arg = args[1].get("stock", args[0][0] if args[0] else "")
        assert stock_arg == "bj920002"

    @patch("finance_agent.data.akshare_client.ak")
    def test_900_segment_remains_sh(self, mock_ak, client):
        """沪 B 900xxx 不得被 92 分支一刀切带走（仍为 sh）。"""
        mock_ak.stock_financial_report_sina.return_value = pd.DataFrame(
            {"报告日": ["20241231", "20231231"], "资产总计": [100.0, 90.0]}
        )
        client.fetch_balance_sheet("900901")
        args = mock_ak.stock_financial_report_sina.call_args
        stock_arg = args[1].get("stock", args[0][0] if args[0] else "")
        assert stock_arg == "sh900901"


class TestAddPrefix:
    """`_add_prefix` 前缀矩阵（报表链四消费方共享，issue #397）。"""

    def test_prefix_matrix(self):
        from finance_agent.data.akshare_client import _add_prefix

        assert _add_prefix("920002") == "bj920002"
        assert _add_prefix("920008") == "bj920008"
        assert _add_prefix("900901") == "sh900901"
        assert _add_prefix("600519") == "sh600519"
        assert _add_prefix("000858") == "sz000858"
        assert _add_prefix("bj920002") == "bj920002"  # 已带前缀幂等，不重复拼接


class TestFetchIncomeStatement:
    @patch("finance_agent.data.akshare_client.ak")
    def test_returns_annual_only(self, mock_ak, client):
        mock_ak.stock_financial_report_sina.return_value = pd.DataFrame(
            {
                "报告日": ["20241231", "20240930", "20231231"],
                "营业收入": [1000.0, 750.0, 900.0],
                "净利润": [170.0, 130.0, 153.0],
            }
        )
        result = client.fetch_income_statement("600519")
        assert len(result) == 2
        assert result.iloc[0]["营业收入"] == 1000.0


class TestFetchCashFlow:
    @patch("finance_agent.data.akshare_client.ak")
    def test_returns_annual_only(self, mock_ak, client):
        mock_ak.stock_financial_report_sina.return_value = pd.DataFrame(
            {
                "报告日": ["20241231", "20240630", "20231231"],
                "经营活动产生的现金流量净额": [250.0, 120.0, 220.0],
            }
        )
        result = client.fetch_cash_flow("600519")
        assert len(result) == 2


class TestFetchIndicators:
    @patch("finance_agent.data.akshare_client.ak")
    def test_returns_dataframe(self, mock_ak, client):
        mock_ak.stock_financial_analysis_indicator.return_value = pd.DataFrame(
            {
                "日期": ["2024-12-31", "2023-12-31"],
                "销售毛利率(%)": [40.0, 38.0],
                "净资产收益率(%)": [28.0, 27.0],
            }
        )
        result = client.fetch_indicators("600519")
        assert len(result) == 2
        assert "销售毛利率(%)" in result.columns


class TestFetchIndustry:
    @patch("finance_agent.data.akshare_client.ak")
    def test_returns_industry_info(self, mock_ak, client):
        mock_ak.stock_individual_info_em.return_value = pd.DataFrame(
            {
                "item": ["行业", "公司名称", "总市值"],
                "value": ["白酒", "贵州茅台", "2000000000000"],
            }
        )
        result = client.fetch_industry("600519")
        assert result["industry"] == "白酒"
        assert result["name"] == "贵州茅台"
        assert "行业" not in result


class TestFetchIndustryMapSw:
    """申万一级行业成分批量映射（add-sw-industry-source）。"""

    @patch("finance_agent.data.akshare_client.ak")
    def test_merges_industries_and_normalizes_codes(self, mock_ak, client):
        mock_ak.sw_index_first_info.return_value = pd.DataFrame(
            {
                "行业代码": ["801010.SI", "801030.SI"],
                "行业名称": ["农林牧渔", "基础化工"],
            }
        )
        mock_ak.index_component_sw.side_effect = lambda symbol: pd.DataFrame(
            {
                "证券代码": ["000505", "600001"] if symbol == "801010" else ["000505", "300001"],
                "证券名称": ["a", "b"],
            }
        )

        result = client.fetch_industry_map_sw()

        assert result == {
            "000505": "农林牧渔",
            "600001": "农林牧渔",
            "300001": "基础化工",
        }

    @patch("finance_agent.data.akshare_client.ak")
    def test_single_industry_failure_does_not_abort(self, mock_ak, client):
        mock_ak.sw_index_first_info.return_value = pd.DataFrame(
            {
                "行业代码": ["801010.SI", "801030.SI"],
                "行业名称": ["农林牧渔", "基础化工"],
            }
        )

        def component(symbol):
            if symbol == "801010":
                raise RuntimeError("sw down")
            return pd.DataFrame({"证券代码": ["300001"], "证券名称": ["c"]})

        mock_ak.index_component_sw.side_effect = component

        result = client.fetch_industry_map_sw()

        assert result == {"300001": "基础化工"}

    @patch("finance_agent.data.akshare_client.ak")
    def test_empty_industry_list_returns_empty(self, mock_ak, client):
        mock_ak.sw_index_first_info.return_value = pd.DataFrame({"行业代码": [], "行业名称": []})

        assert client.fetch_industry_map_sw() == {}

    @patch("finance_agent.data.akshare_client.ak")
    def test_invalid_codes_are_skipped(self, mock_ak, client):
        mock_ak.sw_index_first_info.return_value = pd.DataFrame(
            {"行业代码": ["801010.SI"], "行业名称": ["农林牧渔"]}
        )
        mock_ak.index_component_sw.return_value = pd.DataFrame(
            {
                "证券代码": ["abc", "", None, "600001"],
                "证券名称": ["x", "y", "z", "w"],
            }
        )

        result = client.fetch_industry_map_sw()

        assert result == {"600001": "农林牧渔"}


class TestFetchStockQuote:
    """update-quote-primary-source：东财 spot 降为回退1（腾讯主源 down 前提钉死）。"""

    @patch("finance_agent.data.akshare_client.ak")
    def test_eastmoney_fallback_after_tencent_fail(self, mock_ak, client, monkeypatch):
        monkeypatch.setattr(client, "_fetch_tencent_quote", lambda code: None)
        mock_ak.stock_zh_a_spot_em.return_value = pd.DataFrame(
            {
                "代码": ["600519", "000858"],
                "名称": ["贵州茅台", "五粮液"],
                "最新价": [1800.0, 150.0],
                "市盈率-动态": [25.0, 20.0],
                "市净率": [10.0, 5.0],
            }
        )
        result = client.fetch_stock_quote("600519")
        assert result["name"] == "贵州茅台"
        assert result["code"] == "600519"
        assert result["price"] == 1800.0
        assert result["PE"] == 25.0
        assert "名称" not in result


class TestMinYearCheck:
    def test_less_than_2_years_raises(self, client):
        """不足 2 年报错。"""
        df = pd.DataFrame({"报告日": ["20241231"], "value": [1]})
        with pytest.raises(ValueError):  # "不足 2 年"
            client._check_min_years(df, "600519")

    def test_exactly_2_years_ok(self, client):
        df = pd.DataFrame({"报告日": ["20241231", "20231231"], "value": [1, 2]})
        assert client._check_min_years(df, "600519") is None  # 边界值：恰好 2 年放行


class TestFetchIndexKlineFallback:
    """fetch_index_kline 主源失败时回退新浪（TDD: data-source-benchmark-fallback）。"""

    @staticmethod
    def _em_hist_df() -> pd.DataFrame:
        return pd.DataFrame(
            {
                "日期": pd.to_datetime(["2026-08-01", "2026-08-02", "2026-08-03"]),
                "开盘": [4500.0, 4520.0, 4530.0],
                "收盘": [4510.0, 4530.0, 4540.0],
                "最高": [4520.0, 4540.0, 4550.0],
                "最低": [4490.0, 4510.0, 4520.0],
                "成交量": [100.0, 110.0, 120.0],
            }
        )

    @staticmethod
    def _sina_daily_df() -> pd.DataFrame:
        return pd.DataFrame(
            {
                "date": ["2026-08-01", "2026-08-02", "2026-08-03"],
                "open": [4500.0, 4520.0, 4530.0],
                "high": [4520.0, 4540.0, 4550.0],
                "low": [4490.0, 4510.0, 4520.0],
                "close": [4510.0, 4530.0, 4540.0],
                "volume": [100.0, 110.0, 120.0],
            }
        )

    @patch("finance_agent.data.akshare_client.ak")
    def test_em_success_no_sina_call(self, mock_ak, client, monkeypatch):
        """东财正常时直接返回，不触发新浪回退。"""
        monkeypatch.setattr("finance_agent.data.akshare_client._AK_MAX_RETRIES", 1)
        monkeypatch.setattr("finance_agent.data.akshare_client._AK_RETRY_DELAY", 0)
        mock_ak.index_zh_a_hist.return_value = self._em_hist_df()
        result = client.fetch_index_kline("000300", days=2)
        assert len(result) == 2
        assert list(result.columns) == list(self._em_hist_df().columns)
        mock_ak.stock_zh_index_daily.assert_not_called()

    @patch("finance_agent.data.akshare_client.ak")
    def test_em_exception_falls_back_to_sina(self, mock_ak, client, monkeypatch):
        """东财抛连接异常时回退新浪，列名归一化为中文。"""
        monkeypatch.setattr("finance_agent.data.akshare_client._AK_MAX_RETRIES", 1)
        monkeypatch.setattr("finance_agent.data.akshare_client._AK_RETRY_DELAY", 0)
        mock_ak.index_zh_a_hist.side_effect = ConnectionError("RST")
        mock_ak.stock_zh_index_daily.return_value = self._sina_daily_df()
        result = client.fetch_index_kline("000300", days=3)
        assert len(result) == 3
        assert "日期" in result.columns and "收盘" in result.columns
        assert result.iloc[-1]["收盘"] == 4540.0
        mock_ak.stock_zh_index_daily.assert_called_once_with(symbol="sh000300")

    @patch("finance_agent.data.akshare_client.ak")
    def test_em_empty_falls_back_to_sina(self, mock_ak, client, monkeypatch):
        """东财返回空 DataFrame 时回退新浪。"""
        monkeypatch.setattr("finance_agent.data.akshare_client._AK_MAX_RETRIES", 1)
        monkeypatch.setattr("finance_agent.data.akshare_client._AK_RETRY_DELAY", 0)
        mock_ak.index_zh_a_hist.return_value = pd.DataFrame()
        mock_ak.stock_zh_index_daily.return_value = self._sina_daily_df()
        result = client.fetch_index_kline("000300", days=3)
        assert len(result) == 3
        assert "收盘" in result.columns

    @patch("finance_agent.data.akshare_client.ak")
    def test_both_fail_returns_empty(self, mock_ak, client, monkeypatch):
        """双源均失败返回空 DataFrame 且不抛异常。"""
        monkeypatch.setattr("finance_agent.data.akshare_client._AK_MAX_RETRIES", 1)
        monkeypatch.setattr("finance_agent.data.akshare_client._AK_RETRY_DELAY", 0)
        mock_ak.index_zh_a_hist.side_effect = ConnectionError("RST")
        mock_ak.stock_zh_index_daily.return_value = pd.DataFrame()
        result = client.fetch_index_kline("000300", days=3)
        assert result.empty

    @patch("finance_agent.data.akshare_client.ak")
    def test_sina_missing_optional_cols_ok(self, mock_ak, client, monkeypatch):
        """新浪缺 amount/turnover 列时不报错、只含现有列的重命名。"""
        monkeypatch.setattr("finance_agent.data.akshare_client._AK_MAX_RETRIES", 1)
        monkeypatch.setattr("finance_agent.data.akshare_client._AK_RETRY_DELAY", 0)
        mock_ak.index_zh_a_hist.side_effect = ConnectionError("RST")
        sina = self._sina_daily_df().drop(columns=["volume"])
        mock_ak.stock_zh_index_daily.return_value = sina
        result = client.fetch_index_kline("000300", days=3)
        assert "日期" in result.columns and "收盘" in result.columns
        assert "成交量" not in result.columns


class TestSinaIndexSymbolMapping:
    """指数代码 → 新浪符号映射。"""

    def test_csi300_is_sh(self):
        assert AKShareClient._to_sina_index_symbol("000300") == "sh000300"

    def test_shanghai_index_is_sh(self):
        assert AKShareClient._to_sina_index_symbol("000001") == "sh000001"

    def test_shenzhen_index_is_sz(self):
        assert AKShareClient._to_sina_index_symbol("399001") == "sz399001"

    def test_chinext_is_sz(self):
        assert AKShareClient._to_sina_index_symbol("399006") == "sz399006"


class TestFetchKlineTencentFallback:
    """kline-tencent-fallback：东财+新浪均失败→腾讯三级回退。"""

    @staticmethod
    def _tx_daily_df():
        return pd.DataFrame(
            {
                "date": ["2026-08-01", "2026-08-02", "2026-08-03"],
                "open": [4500.0, 4520.0, 4530.0],
                "high": [4520.0, 4540.0, 4550.0],
                "low": [4490.0, 4510.0, 4520.0],
                "close": [4510.0, 4530.0, 4540.0],
                "volume": [100.0, 110.0, 120.0],
                "amount": [1e8, 1.1e8, 1.2e8],
                "turnover": [0.01, 0.011, 0.012],
            }
        )

    @patch("finance_agent.data.akshare_client.ak")
    def test_em_sina_fail_falls_back_to_tx(self, mock_ak, client, monkeypatch):
        """东财+新浪均失败 → 回退腾讯，列归一化为中文。"""
        monkeypatch.setattr("finance_agent.data.akshare_client._AK_MAX_RETRIES", 1)
        monkeypatch.setattr("finance_agent.data.akshare_client._AK_RETRY_DELAY", 0)
        mock_ak.stock_zh_a_hist.side_effect = ConnectionError("RST")
        mock_ak.stock_zh_a_daily.return_value = pd.DataFrame()
        mock_ak.stock_zh_a_hist_tx.return_value = self._tx_daily_df()
        result = client.fetch_kline("600519", days=3)
        assert len(result) == 3
        assert "日期" in result.columns and "收盘" in result.columns
        assert result.iloc[-1]["收盘"] == 4540.0
        mock_ak.stock_zh_a_hist_tx.assert_called_once()
        _, kwargs = mock_ak.stock_zh_a_hist_tx.call_args
        assert kwargs.get("symbol") == "sh600519"
        assert kwargs.get("adjust") == "qfq"

    @patch("finance_agent.data.akshare_client.ak")
    def test_em_success_no_fallback(self, mock_ak, client, monkeypatch):
        """东财正常时不触发新浪/腾讯。"""
        monkeypatch.setattr("finance_agent.data.akshare_client._AK_MAX_RETRIES", 1)
        monkeypatch.setattr("finance_agent.data.akshare_client._AK_RETRY_DELAY", 0)
        em_df = pd.DataFrame(
            {"日期": ["2026-08-03", "2026-08-02", "2026-08-01"], "收盘": [4540.0, 4530.0, 4510.0]}
        )
        mock_ak.stock_zh_a_hist.return_value = em_df
        client.fetch_kline("600519", days=2)
        mock_ak.stock_zh_a_daily.assert_not_called()
        mock_ak.stock_zh_a_hist_tx.assert_not_called()

    @patch("finance_agent.data.akshare_client.ak")
    def test_all_fail_returns_empty(self, mock_ak, client, monkeypatch):
        """三级全失败返回空且不抛异常。"""
        monkeypatch.setattr("finance_agent.data.akshare_client._AK_MAX_RETRIES", 1)
        monkeypatch.setattr("finance_agent.data.akshare_client._AK_RETRY_DELAY", 0)
        mock_ak.stock_zh_a_hist.side_effect = ConnectionError("RST")
        mock_ak.stock_zh_a_daily.return_value = pd.DataFrame()
        mock_ak.stock_zh_a_hist_tx.return_value = pd.DataFrame()
        result = client.fetch_kline("600519", days=3)
        assert result.empty


class TestFetchKlineAdjustCaliber:
    """复权口径（delta add-backtest-leakage-controls）：

    默认仍前复权（管线输入口径，向后兼容硬约束）；结算/回测路径显式传后复权（hfq，
    as-of 保真：后复权历史价 = 当时真实成交价）。本类钉死三源透传契约。
    """

    @staticmethod
    def _em_df():
        return pd.DataFrame(
            {"日期": ["2026-08-03", "2026-08-02", "2026-08-01"], "收盘": [4540.0, 4530.0, 4510.0]}
        )

    @staticmethod
    def _sina_df():
        return pd.DataFrame(
            {
                "date": ["2026-08-01", "2026-08-02", "2026-08-03"],
                "open": [4500.0, 4520.0, 4530.0],
                "high": [4520.0, 4540.0, 4550.0],
                "low": [4490.0, 4510.0, 4520.0],
                "close": [4510.0, 4530.0, 4540.0],
                "volume": [100.0, 110.0, 120.0],
                "amount": [1e8, 1.1e8, 1.2e8],
                "turnover": [0.01, 0.011, 0.012],
            }
        )

    @staticmethod
    def _tx_df():
        return pd.DataFrame(
            {
                "date": ["2026-08-01", "2026-08-02", "2026-08-03"],
                "open": [4500.0, 4520.0, 4530.0],
                "high": [4520.0, 4540.0, 4550.0],
                "low": [4490.0, 4510.0, 4520.0],
                "close": [4510.0, 4530.0, 4540.0],
                "volume": [100.0, 110.0, 120.0],
                "amount": [1e8, 1.1e8, 1.2e8],
                "turnover": [0.01, 0.011, 0.012],
            }
        )

    @patch("finance_agent.data.akshare_client.ak")
    def test_fetch_kline_default_adjust_is_qfq(self, mock_ak, client, monkeypatch):
        """不传 adjust → 东财 kwargs 收到 qfq（默认参数 = 管线输入口径）。"""
        monkeypatch.setattr("finance_agent.data.akshare_client._AK_MAX_RETRIES", 1)
        monkeypatch.setattr("finance_agent.data.akshare_client._AK_RETRY_DELAY", 0)
        mock_ak.stock_zh_a_hist.return_value = self._em_df()
        client.fetch_kline("600519", days=2)
        _, kwargs = mock_ak.stock_zh_a_hist.call_args
        assert kwargs.get("adjust") == "qfq"

    @patch("finance_agent.data.akshare_client.ak")
    def test_fetch_kline_hfq_uses_sina_only(self, mock_ak, client, monkeypatch):
        """结算/回测 hfq 只采信新浪源。

        实测（2026-11-20）：东财/腾讯 hfq 的复权因子逐日漂移——600015 同窗口
        hfq 收益 +5.63%/东财、+5.63% 腾讯 vs 真实 +10.03%；600519 +14.59% vs
        +18.31%。收益率被系统性压向 0，会让 ±2% 判定带失真。新浪 hfq 与 qfq
        收益率逐位一致（同一 raw × 常数因子），故 hfq 路径固定走新浪。
        """
        monkeypatch.setattr("finance_agent.data.akshare_client._AK_MAX_RETRIES", 1)
        monkeypatch.setattr("finance_agent.data.akshare_client._AK_RETRY_DELAY", 0)
        mock_ak.stock_zh_a_daily.return_value = self._sina_df()
        client.fetch_kline("600519", days=2, adjust="hfq")
        _, sina_kwargs = mock_ak.stock_zh_a_daily.call_args
        assert sina_kwargs.get("adjust") == "hfq"
        mock_ak.stock_zh_a_hist.assert_not_called()
        mock_ak.stock_zh_a_hist_tx.assert_not_called()

    @patch("finance_agent.data.akshare_client.ak")
    def test_fetch_kline_hfq_fail_closed(self, mock_ak, client, monkeypatch):
        """新浪 hfq 失败 → 返回空（宁可跳过结算，也不降级到失真源）。"""
        monkeypatch.setattr("finance_agent.data.akshare_client._AK_MAX_RETRIES", 1)
        monkeypatch.setattr("finance_agent.data.akshare_client._AK_RETRY_DELAY", 0)
        mock_ak.stock_zh_a_daily.return_value = pd.DataFrame()
        result = client.fetch_kline("600519", days=2, adjust="hfq")
        assert result.empty
        mock_ak.stock_zh_a_hist_tx.assert_not_called()


class TestDataGapLogging:
    """数据未正确拉取时必须有日志报错（可观测性：静默降级 = 隐性数据缺失）。

    背景（2026-09-08 审计）：东财行情接口被 TLS 风控封锁时 stock_quote 静默
    降级为仅名称（PE/PB/市值丢失无日志）、news/macro 失败静默返回空——下游
    与人工都无从得知数据维度缺失。以下用例钉死「降级/空返回必须留日志」契约。
    """

    @patch("finance_agent.data.akshare_client.ak")
    def test_quote_degraded_to_name_only_logs_error(self, mock_ak, client, caplog, monkeypatch):
        """行情主源失败、降级为仅名称时 MUST 留 ERROR 日志（PE/PB 丢失可观测）。"""
        monkeypatch.setattr(client, "_fetch_tencent_quote", lambda code: None)
        mock_ak.stock_zh_a_spot_em.return_value = None  # 主源全失败
        mock_ak.stock_info_a_code_name.return_value = pd.DataFrame(
            {"code": ["600519"], "name": ["贵州茅台"]}
        )
        with caplog.at_level("ERROR", logger="finance_agent.data.akshare_client"):
            result = client.fetch_stock_quote("600519")
        assert result.get("name") == "贵州茅台"  # fallback 仍返回名称
        assert any(
            "行情" in r.message or "PE" in r.message or "spot_em" in r.message
            for r in caplog.records
        ), "行情降级无 ERROR 日志"

    @patch("finance_agent.data.akshare_client.ak")
    def test_news_empty_logs_error(self, mock_ak, client, caplog):
        """新闻接口失败返回空列表时 MUST 留 ERROR 日志。"""
        mock_ak.stock_news_em.return_value = None
        with caplog.at_level("ERROR", logger="finance_agent.data.akshare_client"):
            result = client.fetch_news("600519")
        assert result == []
        assert any("news" in r.message or "新闻" in r.message for r in caplog.records), (
            "新闻空返回无 ERROR 日志"
        )

    @patch("finance_agent.data.akshare_client.ak")
    def test_macro_indicator_failure_logs_error(self, mock_ak, client, caplog):
        """宏观指标接口失败返回空列表时 MUST 留 ERROR 日志。"""
        mock_ak.macro_china_cpi.side_effect = ConnectionError("refused")
        with caplog.at_level("ERROR", logger="finance_agent.data.akshare_client"):
            result = client.fetch_macro_indicators()
        assert result["cpi"] == []
        assert any("cpi" in r.message for r in caplog.records), "宏观指标失败无 ERROR 日志"

    @patch("finance_agent.data.akshare_client.ak")
    def test_industry_fallback_logs_warning(self, mock_ak, client, caplog):
        """个股信息主源失败、走 cninfo fallback 时 MUST 留 WARNING 日志（降级路径可观测）。"""
        mock_ak.stock_individual_info_em.return_value = None
        mock_ak.stock_info_a_code_name.return_value = pd.DataFrame(
            {"code": ["600519"], "name": ["贵州茅台"]}
        )
        mock_ak.stock_industry_change_cninfo.return_value = pd.DataFrame({"行业名称": ["白酒"]})
        with caplog.at_level("WARNING", logger="finance_agent.data.akshare_client"):
            result = client.fetch_industry("600519")
        assert result.get("name") == "贵州茅台"
        assert any(
            "降级" in r.message or "fallback" in r.message or "cninfo" in r.message
            for r in caplog.records
        ), "行业 fallback 无 WARNING 日志"


class TestFetchStockQuoteTencentPrimary:
    """update-quote-primary-source：腾讯单标的直查为主源。

    GOLDEN 内联（与 TestFetchTencentQuote.GOLDEN 同串）——本类在文件中
    位于该类之前，类体执行期不可前向引用。
    """

    GOLDEN = (
        'v_sh688072="1~拓荆科技~688072~640.00~656.68~663.00~3387770~1660152~1727618'
        "~639.79~9~639.75~3~639.47~2~639.00~8~638.99~39~640.00~6~640.04~2~640.14~2"
        "~640.30~10~640.32~4~~20260930161437~-16.68~-2.54~675.00~635.73"
        "~640.00/3387770/2200617467~3387770~220062~1.19~85.97~~675.00~635.73~5.98"
        "~1818.80~1869.91~14.55~788.02~525.34~0.81~~20260930~161437"
    )

    @staticmethod
    def _gbk_response(payload: str):
        resp = requests.Response()
        resp.status_code = 200
        resp._content = payload.encode("gbk")
        return resp

    @patch("finance_agent.data.akshare_client.ak")
    @patch("finance_agent.data.akshare_client.requests.get")
    def test_tencent_primary_no_spot_call(self, mock_get, mock_ak, client):
        mock_get.return_value = self._gbk_response(self.GOLDEN)
        result = client.fetch_stock_quote("688072")
        assert result["price"] == 640.00
        assert result["market_cap"] == pytest.approx(1869.91e8)
        assert "PE" not in result
        # 主源命中 → 不触发东财 spot 翻页
        mock_ak.stock_zh_a_spot_em.assert_not_called()
        assert client.sources_seen["market_cap"] == {"tencent"}

    @patch("finance_agent.data.akshare_client.ak")
    @patch("finance_agent.data.akshare_client.requests.get")
    def test_tencent_fail_falls_back_to_eastmoney(self, mock_get, mock_ak, client):
        mock_get.side_effect = ConnectionError("refused")
        mock_ak.stock_zh_a_spot_em.return_value = pd.DataFrame(
            {
                "代码": ["688072"],
                "名称": ["拓荆科技"],
                "最新价": [640.0],
                "总市值": [1.86e11],
                "市净率": [14.0],
            }
        )
        result = client.fetch_stock_quote("688072")
        assert result["price"] == 640.0
        assert result["market_cap"] == 1.86e11  # 东财主源单位=元（C1 契约）
        assert client.sources_seen["market_cap"] == {"eastmoney"}


class TestFetchStockQuoteBaiduFallback:
    """add-quote-baidu-fallback：东财行情失败时回退百度估值+腾讯日线。"""

    @pytest.fixture(autouse=True)
    def _tencent_primary_down(self, monkeypatch):
        """本类钉死第二回退语义：腾讯主源与东财 spot 均不可达。"""
        monkeypatch.setattr(
            "finance_agent.data.akshare_client.AKShareClient._fetch_tencent_quote",
            lambda self, code: None,
        )

    @patch("finance_agent.data.akshare_client.ak")
    def test_baidu_market_cap_pb_and_tencent_price(self, mock_ak, client):
        """东财失败 → 百度总市值/PB + 腾讯最新收盘价并入 result。"""
        mock_ak.stock_zh_a_spot_em.return_value = None  # 东财主源失败
        # 百度估值：总市值 + 市净率（各返回 df，末行最新）
        mock_ak.stock_zh_valuation_baidu.side_effect = [
            __import__("pandas").DataFrame(
                {"date": [__import__("datetime").date(2026, 9, 7)], "value": [1846.54]}
            ),
            __import__("pandas").DataFrame(
                {"date": [__import__("datetime").date(2026, 9, 7)], "value": [14.52]}
            ),
        ]
        # 腾讯日线：最新收盘 632.0
        mock_ak.stock_zh_a_hist_tx.return_value = __import__("pandas").DataFrame(
            {"date": [__import__("datetime").date(2026, 9, 8)], "close": [632.0]}
        )
        mock_ak.stock_info_a_code_name.return_value = __import__("pandas").DataFrame(
            {"code": ["688072"], "name": ["拓荆科技"]}
        )

        result = client.fetch_stock_quote("688072")

        assert result.get("market_cap") == 1846.54e8  # 百度亿元 ×1e8 归一到元（终审 C1）
        assert result.get("PB") == 14.52
        assert result.get("price") == 632.0
        assert result.get("name") == "拓荆科技"
        # PE 不推导（留给下游），不出现
        assert "PE" not in result or result["PE"] is None

    @patch("finance_agent.data.akshare_client.ak")
    def test_baidu_pb_failure_keeps_market_cap(self, mock_ak, client):
        """百度市净率失败不影响总市值（部分成功，不抛异常）。"""
        mock_ak.stock_zh_a_spot_em.return_value = None
        mock_ak.stock_zh_valuation_baidu.side_effect = [
            __import__("pandas").DataFrame(
                {"date": [__import__("datetime").date(2026, 9, 7)], "value": [1846.54]}
            ),
            ConnectionError("baidu pb refused"),
        ]
        mock_ak.stock_zh_a_hist_tx.return_value = __import__("pandas").DataFrame(
            {"date": [__import__("datetime").date(2026, 9, 8)], "close": [632.0]}
        )
        mock_ak.stock_info_a_code_name.return_value = __import__("pandas").DataFrame(
            {"code": ["688072"], "name": ["拓荆科技"]}
        )

        result = client.fetch_stock_quote("688072")

        assert (
            result.get("market_cap") == 1846.54e8
        )  # 百度亿元 ×1e8 归一到元（终审 C1）  # 总市值保留
        assert "PB" not in result or result["PB"] is None  # PB 缺失不抛
        assert result.get("price") == 632.0

    @patch("finance_agent.data.akshare_client.ak")
    def test_all_fallback_fail_returns_name_only(self, mock_ak, client, caplog):
        """百度腾讯全失败 → 仅名称 + ERROR 日志。"""
        mock_ak.stock_zh_a_spot_em.return_value = None
        mock_ak.stock_zh_valuation_baidu.side_effect = ConnectionError("baidu refused")
        mock_ak.stock_zh_a_hist_tx.side_effect = ConnectionError("tencent refused")
        mock_ak.stock_info_a_code_name.return_value = __import__("pandas").DataFrame(
            {"code": ["688072"], "name": ["拓荆科技"]}
        )
        with caplog.at_level("ERROR", logger="finance_agent.data.akshare_client"):
            result = client.fetch_stock_quote("688072")
        assert result.get("name") == "拓荆科技"
        assert "PE" not in result or result["PE"] is None
        assert any("行情" in r.message for r in caplog.records), "全部回退失败无 ERROR 日志"


class TestFetchQuarterlyIncomeExtended:
    """季度利润表扩展：单季营收/营业成本列。"""

    @staticmethod
    def _quarterly_df() -> pd.DataFrame:
        return pd.DataFrame(
            {
                "REPORT_DATE": pd.to_datetime(
                    ["2026-06-30", "2026-03-31", "2025-12-31", "2025-06-30"]
                ),
                "PARENT_NETPROFIT": [7.72e8, 5.71e8, 3.70e8, 0.94e8],
                "OPERATE_INCOME": [1.80e9, 1.12e9, 2.10e9, 0.95e9],
                "OPERATE_COST": [1.07e9, 0.68e9, 1.30e9, 0.65e9],
            }
        )

    @patch("finance_agent.data.akshare_client.ak")
    def test_revenue_and_cost_columns_present(self, mock_ak, client):
        mock_ak.stock_profit_sheet_by_quarterly_em.return_value = self._quarterly_df()
        df = client.fetch_quarterly_income("688072", quarters=2)
        assert "营业收入(单季)" in df.columns
        assert "营业成本(单季)" in df.columns
        row = df[df["季度"] == "2026Q2"].iloc[0]
        assert row["营业收入(单季)"] == 1.80e9
        assert row["营业成本(单季)"] == 1.07e9

    @patch("finance_agent.data.akshare_client.ak")
    def test_missing_cost_yields_none_not_zero(self, mock_ak, client):
        df_partial = self._quarterly_df().drop(columns=["OPERATE_COST"])
        mock_ak.stock_profit_sheet_by_quarterly_em.return_value = df_partial
        df = client.fetch_quarterly_income("688072", quarters=4)
        assert df["营业成本(单季)"].isna().all()
        assert df["营业收入(单季)"].notna().all()

    @patch("finance_agent.data.akshare_client.ak")
    def test_revenue_yoy_computed_in_wide_window(self, mock_ak, client):
        """营收同比在宽窗口（截断前）算好随行携带。

        quarters=1 时最终只保留 2026Q2，但宽窗口 head(1*2+2)=4 行仍含
        2025Q2（OPERATE_INCOME=0.95e9），故截断后 2026Q2 行仍携带
        (1.80e9 - 0.95e9) / 0.95e9 * 100 ≈ 89.47。
        """
        mock_ak.stock_profit_sheet_by_quarterly_em.return_value = self._quarterly_df()
        df = client.fetch_quarterly_income("688072", quarters=1)
        assert "营收同比" in df.columns
        assert len(df) == 1  # 最终截断到最近 1 季
        assert df.iloc[0]["营收同比"] == pytest.approx(89.47, abs=0.01)

    @patch("finance_agent.data.akshare_client.ak")
    def test_nan_normalized_to_none_at_exit(self, mock_ak, client):
        """D3：出口 NaN 归一——records 中 None 经 pd.DataFrame 构造变 float64 NaN，
        消费端 `is None` 判空失效，违反「不产出伪值」契约；出口必须归回 None。

        宽窗口仅 2 行（2026-06-30 与 2025-06-30）：2026Q2 的同比/营收同比可算
        （float），2025Q2 找不到 2024 同期 → 同比/营收同比为 None。同比列因
        float 与 None 混列被构造成 float64+NaN——正是判空失效的场景。
        """
        df = pd.DataFrame(
            {
                "REPORT_DATE": pd.to_datetime(["2026-06-30", "2025-06-30"]),
                "PARENT_NETPROFIT": [7.72e8, 0.94e8],
                "OPERATE_INCOME": [1.80e9, 0.95e9],
                "OPERATE_COST": [1.07e9, 0.65e9],
            }
        )
        mock_ak.stock_profit_sheet_by_quarterly_em.return_value = df
        out = client.fetch_quarterly_income("688072", quarters=2)

        # 混列场景成立：2026Q2 同比确实算出（非恒 None），2025Q2 缺同期必须 None
        assert isinstance(out.iloc[0]["同比"], float)
        assert out.iloc[1]["同比"] is None
        # 核心断言：出口全列不允许残留 float NaN——None 是唯一合法「缺失」表示
        for col in out.columns:
            for v in out[col].tolist():
                assert not (isinstance(v, float) and pd.isna(v)), f"列 {col} 残留 NaN: {v!r}"


class TestFetchLatestPeriodSnapshot:
    """最新报告期快照：不限年报，取最新已披露报告期。"""

    @staticmethod
    def _inc_df() -> pd.DataFrame:
        return pd.DataFrame(
            {
                "报告日": ["20260630", "20251231", "20250630", "20241231"],
                "营业总收入": [2912864261.46, 6519094874.63, 1954146173.65, 5000000000.0],
                "营业成本": [1718464963.55, 4240523945.89, 1329638462.72, 3200000000.0],
                "归母净利润": [1342753980.93, 927000000.0, 94287965.0, 700000000.0],
            }
        )

    @staticmethod
    def _bs_df() -> pd.DataFrame:
        return pd.DataFrame(
            {
                "报告日": ["20260630", "20251231", "20250630"],
                "资产总计": [25312149848.91, 19823566917.19, 17553660550.0],
                "负债合计": [12112639298.53, 12708096577.24, 12127248749.77],
                "存货": [8832503986.79, 7825778934.48, 8322530306.59],
                "合同负债": [5130654458.79, 4851847248.0, 4535774320.25],
            }
        )

    @patch("finance_agent.data.akshare_client.ak")
    def test_snapshot_from_h1_report(self, mock_ak, client):
        mock_ak.stock_financial_report_sina.side_effect = lambda stock, symbol: (
            self._inc_df() if symbol == "利润表" else self._bs_df()
        )
        snap = client.fetch_latest_period_snapshot("688072")
        assert snap["报告日"] == "2026-06-30"
        assert snap["期类型"] == "中报"
        assert snap["营业总收入(累计)"] == 29.13
        assert snap["归母净利润(累计)"] == 13.43
        # 毛利率 = 1 - 17.18/29.13 = 41.0%
        assert snap["毛利率(%)"] == 41.0
        # 负债率 = 121.13/253.12 = 47.85%
        assert snap["资产负债率(%)"] == 47.85
        assert snap["存货"] == 88.33
        assert snap["合同负债"] == 51.31

    @patch("finance_agent.data.akshare_client.ak")
    def test_yoy_vs_same_period_prior_year(self, mock_ak, client):
        mock_ak.stock_financial_report_sina.side_effect = lambda stock, symbol: (
            self._inc_df() if symbol == "利润表" else self._bs_df()
        )
        snap = client.fetch_latest_period_snapshot("688072")
        # 同比按 raw 元值计算（#190 修正：舍入基期传播误差）——
        # 营收精确：(29.1286 - 19.5415)/19.5415 = 49.06%
        assert snap["营收同比(%)"] == 49.06
        assert snap["上年同期归母净利润"] == 0.94288  # 元级展示精度
        # 归母精确：(13.42754 - 0.94288)/0.94288 = 1324.10%
        # （旧舍入口径 13.43/0.94 会得 1328.72%——传播误差已修）
        assert snap["归母净利同比(%)"] == 1324.1

    @patch("finance_agent.data.akshare_client.ak")
    def test_no_prior_period_yoy_none_marked_missing(self, mock_ak, client):
        inc = self._inc_df()[self._inc_df()["报告日"] != "20250630"]
        mock_ak.stock_financial_report_sina.side_effect = lambda stock, symbol: (
            inc if symbol == "利润表" else self._bs_df()
        )
        snap = client.fetch_latest_period_snapshot("688072")
        assert snap["营收同比(%)"] is None
        assert "上年同期数据缺失" in " ".join(snap["missing"])

    @patch("finance_agent.data.akshare_client.ak")
    def test_balance_sheet_missing_fields_partial_snapshot(self, mock_ak, client):
        bs = pd.DataFrame({"报告日": ["20260630"]})
        mock_ak.stock_financial_report_sina.side_effect = lambda stock, symbol: (
            self._inc_df() if symbol == "利润表" else bs
        )
        snap = client.fetch_latest_period_snapshot("688072")
        assert snap["存货"] is None
        assert "存货" in snap["missing"]
        assert snap["毛利率(%)"] == 41.0  # 利润表部分照常装配

    @patch("finance_agent.data.akshare_client.ak")
    def test_income_statement_failure_raises(self, mock_ak, client):
        """利润表整体不可用 → _sina_report 重试后抛 RuntimeError（由 fetch 层降级）。"""
        mock_ak.stock_financial_report_sina.side_effect = ConnectionError("RST")
        with pytest.raises(RuntimeError):
            client.fetch_latest_period_snapshot("688072")

    @patch("finance_agent.data.akshare_client.ak")
    def test_balance_sheet_neighbor_period_fallback_marked_missing(self, mock_ak, client):
        """BS 无同报告日行回退最新一期 → missing 标注（M1，邻期值不得伪装同期值）。"""
        bs = self._bs_df()[self._bs_df()["报告日"] == "20251231"]
        mock_ak.stock_financial_report_sina.side_effect = lambda stock, symbol: (
            self._inc_df() if symbol == "利润表" else bs
        )
        snap = client.fetch_latest_period_snapshot("688072")
        assert snap["报告日"] == "2026-06-30"  # 快照期仍为中报
        assert snap["存货"] == 78.26  # 回退取 20251231 行
        assert "资产负债表非同期" in " ".join(snap["missing"])

    @patch("finance_agent.data.akshare_client.ak")
    def test_prior_period_nan_values_marked_missing(self, mock_ak, client):
        """同期行存在但营收/归母净利全为 NaN → 同比 None 且 missing 标注（M2）。"""
        inc = self._inc_df()
        inc.loc[inc["报告日"] == "20250630", ["营业总收入", "归母净利润"]] = float("nan")
        mock_ak.stock_financial_report_sina.side_effect = lambda stock, symbol: (
            inc if symbol == "利润表" else self._bs_df()
        )
        snap = client.fetch_latest_period_snapshot("688072")
        assert snap["上年同期营业总收入"] is None
        assert snap["上年同期归母净利润"] is None
        assert snap["营收同比(%)"] is None
        assert snap["归母净利同比(%)"] is None
        assert "上年同期数据缺失" in " ".join(snap["missing"])


class TestFetchIndustryCninfoLatest:
    """cninfo 行业变更史取现行条目：按变更日期降序取最新非空行业中类。

    bug 实录（Task 12 验收发现）：变更史 iloc[0] 是最旧条目——拓荆科技拿到
    2021 年「其它专用机械」而非现行「半导体设备」，行业阈值覆盖永不命中。
    """

    @staticmethod
    def _history() -> pd.DataFrame:
        return pd.DataFrame(
            {
                "变更日期": ["2021-07-12", "2022-03-29"],
                "行业中类": ["其它专用机械", "半导体设备"],
            }
        )

    @patch("finance_agent.data.akshare_client.ak")
    def test_latest_change_date_wins(self, mock_ak, client):
        mock_ak.stock_industry_change_cninfo.return_value = self._history()
        assert client._fetch_industry_cninfo("688072") == "半导体设备"

    @patch("finance_agent.data.akshare_client.ak")
    def test_nan_industry_skipped(self, mock_ak, client):
        df = pd.DataFrame(
            {"变更日期": ["2022-03-29", "2022-03-29"], "行业中类": [float("nan"), "半导体设备"]}
        )
        mock_ak.stock_industry_change_cninfo.return_value = df
        assert client._fetch_industry_cninfo("688072") == "半导体设备"

    @patch("finance_agent.data.akshare_client.ak")
    def test_same_date_multi_standard_prefers_shenwan_zhongzheng(self, mock_ak, client):
        # 688072 实录：同日 2022-04-20 巨潮「集成电路」与中证「半导体设备」并存，
        # 无 tie-break 时不稳定排序随机取「集成电路」→ 行业阈值覆盖不命中
        df = pd.DataFrame(
            {
                "变更日期": ["2021-07-12", "2022-03-29", "2022-03-29", "2022-04-20", "2022-04-20"],
                "行业中类": ["其它专用机械", "半导体设备", float("nan"), "集成电路", "半导体设备"],
                "分类标准": [
                    "申银万国行业分类标准(旧)",
                    "申银万国行业分类标准",
                    "证监会行业分类标准（2012）",
                    "巨潮行业分类标准",
                    "中证行业分类标准",
                ],
            }
        )
        mock_ak.stock_industry_change_cninfo.return_value = df
        assert client._fetch_industry_cninfo("688072") == "半导体设备"


class TestFetchPeerData:
    """update-quote-primary-source T3：同业财务数据抓取复用三级链。

    腾讯主源 mock + spot 快速失败 → 百度回退路径；spot 命中路径见
    TestFetchPeerDataSharedSpot。
    """

    @pytest.fixture(autouse=True)
    def _fast_spot_failure(self, monkeypatch):
        """共享 spot 表拉取快速失败 → 腾讯失败标的命中本类 mock 的百度回退。"""
        with patch("finance_agent.data.akshare_client.ak") as mock_ak:
            mock_ak.stock_zh_a_spot_em.side_effect = ConnectionError("RST")
            monkeypatch.setattr("finance_agent.data.akshare_client._AK_MAX_RETRIES", 1)
            monkeypatch.setattr("finance_agent.data.akshare_client._AK_RETRY_DELAY", 0)
            yield

    @pytest.fixture(autouse=True)
    def _stub_financial_group(self, client, monkeypatch):
        """add-peer-comparison：存量用例不断言财务组——stub 为全失败（字段组级降级路径）。"""

        def _boom(code):
            raise ValueError("stub: 存量用例不覆盖财务组")

        monkeypatch.setattr(client, "fetch_latest_period_snapshot", _boom)

    def test_mixed_success_skips_failed_peer(self, client, monkeypatch):
        calls = []

        def fake_tencent(code):
            calls.append(code)
            if code == "688012":
                return {"name": "中微公司", "code": code, "PB": 10.0}
            return None  # 腾讯失败 → spot(fixture 失败) → 百度 name-only

        monkeypatch.setattr(client, "_fetch_tencent_quote", fake_tencent)
        monkeypatch.setattr(
            client, "_quote_fallback_baidu_tx", lambda code: {"name": "X", "code": code}
        )
        df = client.fetch_peer_data(["688012", "002371"])
        assert df is not None and len(df) == 1
        assert df.iloc[0]["name"] == "中微公司"
        assert df.iloc[0]["PB"] == 10.0
        assert calls == ["688012", "002371"]

    def test_quote_without_pe_pb_skipped(self, client, monkeypatch):
        monkeypatch.setattr(
            client, "_fetch_tencent_quote", lambda code: {"name": "X", "code": code}
        )
        df = client.fetch_peer_data(["600001"])
        assert df is None

    def test_quote_nan_pe_pb_skipped(self, client, monkeypatch):
        """停牌 peer 的 NaN PE/PB（东财 spot 实测行为）按缺数处理，不得写入行毒化均值。"""
        monkeypatch.setattr(
            client,
            "_fetch_tencent_quote",
            lambda code: {"name": "X", "PE": float("nan"), "PB": float("nan")},
        )
        assert client.fetch_peer_data(["600001"]) is None

    def test_nan_pe_with_valid_pb_normalized(self, client, monkeypatch):
        """NaN PE 但 PB 有值：行内 PE 归一为 None，PB 保留。"""
        monkeypatch.setattr(
            client,
            "_fetch_tencent_quote",
            lambda code: {"name": "X", "PE": float("nan"), "PB": 3.2},
        )
        df = client.fetch_peer_data(["600001"])
        assert df is not None and len(df) == 1
        assert df.iloc[0]["PE"] is None
        assert df.iloc[0]["PB"] == 3.2

    def test_all_failed_returns_none(self, client, monkeypatch):
        monkeypatch.setattr(client, "_fetch_tencent_quote", lambda code: None)
        monkeypatch.setattr(
            client, "_quote_fallback_baidu_tx", lambda code: {"name": "X", "code": code}
        )
        assert client.fetch_peer_data(["600001", "600002"]) is None

    def test_empty_input_returns_none(self, client):
        assert client.fetch_peer_data([]) is None


class TestFetchPeerDataHeterogeneousRows:
    """终审 C1/I2：混合双行（一 peer 回退链无 PE、一 peer 东财 PE 有值）时
    DataFrame 构造把 None 强转回 float64 NaN——行级归一在构造边界失效，
    NaN 毒化同业均值并伪装成 fair。出口必须复用 _normalize_nan 根因归一。
    """

    @pytest.fixture(autouse=True)
    def _stub_financial_group(self, client, monkeypatch):
        """add-peer-comparison：存量用例不断言财务组——stub 为全失败（字段组级降级路径）。"""

        def _boom(code):
            raise ValueError("stub: 存量用例不覆盖财务组")

        monkeypatch.setattr(client, "fetch_latest_period_snapshot", _boom)

    @patch("finance_agent.data.akshare_client.ak")
    def test_mixed_none_and_value_pe_no_nan_leak(self, mock_ak, client, monkeypatch):
        monkeypatch.setattr(client, "_fetch_tencent_quote", lambda code: None)
        monkeypatch.setattr("finance_agent.data.akshare_client._AK_MAX_RETRIES", 1)
        monkeypatch.setattr("finance_agent.data.akshare_client._AK_RETRY_DELAY", 0)
        mock_ak.stock_zh_a_spot_em.return_value = pd.DataFrame(
            {
                "名称": ["中微公司"],
                "代码": ["688012"],
                "最新价": [200.0],
                "总市值": [1.5e11],
                "市盈率-动态": [55.0],
                "市净率": [9.0],
            }
        )
        mock_ak.stock_zh_valuation_baidu.return_value = pd.DataFrame({"value": [11.26]})
        mock_ak.stock_zh_a_hist_tx.return_value = pd.DataFrame(
            {"date": ["2026-09-29"], "open": [1.0], "close": [1.1], "high": [1.2], "low": [0.9]}
        )
        df = client.fetch_peer_data(["688012", "002371"])
        assert df is not None and len(df) == 2
        # 出口无 NaN（is None 可靠判空）：spot 行 PE=55.0，回退行 PE=None
        assert df.iloc[0]["PE"] == 55.0
        assert df.iloc[1]["PE"] is None
        assert not any(isinstance(v, float) and pd.isna(v) for v in df["PE"].tolist())


class TestFetchPeerDataSharedSpot:
    """同业批抓取共享单次全市场 spot 表（效率挂账收口：N×spot → 1×）。

    update-quote-primary-source T3：腾讯主源失败后共享 spot 才启用——主源
    健康时逐标的 1 请求、零 spot 调用（见 test_tencent_primary_serves_peers_no_spot）。
    """

    @pytest.fixture(autouse=True)
    def _stub_financial_group(self, client, monkeypatch):
        """add-peer-comparison：存量用例不断言财务组——stub 为全失败（字段组级降级路径）。"""

        def _boom(code):
            raise ValueError("stub: 存量用例不覆盖财务组")

        monkeypatch.setattr(client, "fetch_latest_period_snapshot", _boom)

    @staticmethod
    def _spot_df() -> pd.DataFrame:
        return pd.DataFrame(
            {
                "名称": ["中微公司", "北方华创", "贵州茅台"],
                "代码": ["688012", "002371", "600519"],
                "最新价": [200.0, 300.0, 1800.0],
                "总市值": [1.5e11, 2.0e11, 2.0e12],
                "市盈率-动态": [55.0, 48.0, 25.0],
                "市净率": [9.0, 8.0, 8.5],
            }
        )

    @patch("finance_agent.data.akshare_client.ak")
    def test_spot_table_serves_all_peers_without_fallback(self, mock_ak, client, monkeypatch):
        monkeypatch.setattr(client, "_fetch_tencent_quote", lambda code: None)
        monkeypatch.setattr("finance_agent.data.akshare_client._AK_MAX_RETRIES", 1)
        monkeypatch.setattr("finance_agent.data.akshare_client._AK_RETRY_DELAY", 0)
        mock_ak.stock_zh_a_spot_em.return_value = self._spot_df()
        df = client.fetch_peer_data(["688012", "002371"])
        assert df is not None and len(df) == 2
        assert df.iloc[0]["PE"] == 55.0 and df.iloc[0]["PB"] == 9.0
        # spot 表全覆盖 → 不触发百度/腾讯回退
        mock_ak.stock_zh_valuation_baidu.assert_not_called()
        mock_ak.stock_zh_a_hist_tx.assert_not_called()
        # 共享断言：N peer 只拉 1 次全市场 spot 表（效率挂账：N× → 1×）
        assert mock_ak.stock_zh_a_spot_em.call_count == 1

    @patch("finance_agent.data.akshare_client.ak")
    def test_tencent_primary_serves_peers_no_spot(self, mock_ak, client, monkeypatch):
        """主源健康：逐标的单请求服务全批，MUST NOT 触发东财 spot 翻页。"""

        def fake_tencent(code):
            return {
                "name": {"688012": "中微公司", "002371": "北方华创"}[code],
                "code": code,
                "PB": {"688012": 10.36, "002371": 11.26}[code],
            }

        monkeypatch.setattr(client, "_fetch_tencent_quote", fake_tencent)
        df = client.fetch_peer_data(["688012", "002371"])
        assert df is not None and len(df) == 2
        assert df.iloc[0]["PB"] == 10.36
        # 腾讯全命中 → 东财 spot/百度/腾讯日线零调用（请求量治理的核心断言）
        mock_ak.stock_zh_a_spot_em.assert_not_called()
        mock_ak.stock_zh_valuation_baidu.assert_not_called()

    def test_peer_pe_follows_serving_source(self, client, monkeypatch):
        """腾讯主源无 PE（spec 不消费）→ peer PE=None、PB 有值仍入行（PB 口径比较）。"""
        monkeypatch.setattr(
            client,
            "_fetch_tencent_quote",
            lambda code: {"name": "中微公司", "code": code, "PB": 10.36},
        )
        df = client.fetch_peer_data(["688012"])
        assert df is not None
        assert df.iloc[0]["PE"] is None
        assert df.iloc[0]["PB"] == 10.36

    @patch("finance_agent.data.akshare_client.ak")
    def test_spot_miss_peer_falls_back_to_quote_chain(self, mock_ak, client, monkeypatch):
        monkeypatch.setattr("finance_agent.data.akshare_client._AK_MAX_RETRIES", 1)
        monkeypatch.setattr("finance_agent.data.akshare_client._AK_RETRY_DELAY", 0)
        # 腾讯主源 down：本类钉的是 spot 未命中 → 百度+腾讯日线回退链
        monkeypatch.setattr(client, "_fetch_tencent_quote", lambda code: None)
        mock_ak.stock_zh_a_spot_em.return_value = self._spot_df()
        mock_ak.stock_zh_valuation_baidu.return_value = pd.DataFrame({"value": [11.26]})
        mock_ak.stock_zh_a_hist_tx.return_value = pd.DataFrame(
            {"date": ["2026-09-29"], "open": [1.0], "close": [1.1], "high": [1.2], "low": [0.9]}
        )
        df = client.fetch_peer_data(["688012", "600300"])
        assert df is not None and len(df) == 2
        # 688012 来自 spot 表；600300 表未命中 → 走 quote 回退链（百度 PB，PE 缺）
        assert df.iloc[0]["PE"] == 55.0
        assert df.iloc[1]["PE"] is None and df.iloc[1]["PB"] == 11.26


class TestFetchPeerDataFinancialGroup:
    """add-peer-comparison：估值组+财务组字段扩展与字段组级降级。"""

    def test_extended_columns_full_data(self, client, monkeypatch):
        monkeypatch.setattr(
            client,
            "_fetch_tencent_quote",
            lambda code: {
                "name": "五粮液",
                "code": code,
                "PE": 15.0,
                "PB": 3.2,
                "market_cap": 5e11,
            },
        )
        monkeypatch.setattr(
            client,
            "fetch_latest_period_snapshot",
            lambda code: {
                "营收同比(%)": 7.1,
                "归母净利同比(%)": 8.2,
                "毛利率(%)": 76.5,
                "报告日": "2026-06-30",
            },
        )
        df = client.fetch_peer_data(["000858"])
        assert df is not None and len(df) == 1
        assert list(df.columns) == [
            "name",
            "code",
            "PE",
            "PB",
            "total_mv",
            "revenue_yoy",
            "netprofit_yoy",
            "gross_margin",
            "report_period",
        ]
        row = df.iloc[0]
        assert row["total_mv"] == 5000.0  # 5e11 元 → 5000 亿
        assert row["revenue_yoy"] == 7.1
        assert row["netprofit_yoy"] == 8.2
        assert row["gross_margin"] == 76.5
        assert row["report_period"] == "2026-06-30"

    def test_financial_group_failure_degrades_fields_not_rows(self, client, monkeypatch):
        """财务组全失败：行保留（估值组完整），财务列缺失占位——字段组级降级。"""
        monkeypatch.setattr(
            client,
            "_fetch_tencent_quote",
            lambda code: {"name": "X", "code": code, "PE": 20.0, "PB": 3.0, "market_cap": 1e11},
        )

        def _boom(code):
            raise ValueError(f"股票 {code} 利润表数据不可用")

        monkeypatch.setattr(client, "fetch_latest_period_snapshot", _boom)
        df = client.fetch_peer_data(["000858"])
        assert df is not None and len(df) == 1
        row = df.iloc[0]
        assert row["PE"] == 20.0 and row["total_mv"] == 1000.0
        assert pd.isna(row["revenue_yoy"]) and pd.isna(row["netprofit_yoy"])
        assert pd.isna(row["gross_margin"]) and pd.isna(row["report_period"])

    def test_market_cap_missing_degrades_field_only(self, client, monkeypatch):
        """回退链 quote 无 market_cap：字段 None 占位，不丢行不阻断。"""
        monkeypatch.setattr(
            client,
            "_fetch_tencent_quote",
            lambda code: {"name": "X", "code": code, "PE": 20.0, "PB": 3.0},
        )
        monkeypatch.setattr(
            client,
            "fetch_latest_period_snapshot",
            lambda code: {
                "营收同比(%)": 1.0,
                "归母净利同比(%)": 2.0,
                "毛利率(%)": 50.0,
                "报告日": "2026-06-30",
            },
        )
        df = client.fetch_peer_data(["000858"])
        assert df is not None and len(df) == 1
        assert pd.isna(df.iloc[0]["total_mv"])
        assert df.iloc[0]["revenue_yoy"] == 1.0


class TestFetchTencentQuote:
    """update-quote-primary-source：腾讯 qt.gtimg.cn 单标的行情直查（新主源）。

    金样本：2026-10-01 sh688072 实抓串（field 位序见 _TENCENT_FIELD_IDX）。
    总市值/流通市值单位=亿 ×1e8 归一到元；PE 字段（TTM 口径）MUST NOT 消费。
    """

    GOLDEN = (
        'v_sh688072="1~拓荆科技~688072~640.00~656.68~663.00~3387770~1660152~1727618'
        "~639.79~9~639.75~3~639.47~2~639.00~8~638.99~39~640.00~6~640.04~2~640.14~2"
        "~640.30~10~640.32~4~~20260930161437~-16.68~-2.54~675.00~635.73"
        "~640.00/3387770/2200617467~3387770~220062~1.19~85.97~~675.00~635.73~5.98"
        "~1818.80~1869.91~14.55~788.02~525.34~0.81~~20260930~161437"
    )

    @staticmethod
    def _gbk_response(payload: str):
        resp = requests.Response()
        resp.status_code = 200
        resp._content = payload.encode("gbk")
        return resp

    @patch("finance_agent.data.akshare_client.requests.get")
    def test_golden_sample_mapping(self, mock_get, client):
        mock_get.return_value = self._gbk_response(self.GOLDEN)
        result = client._fetch_tencent_quote("688072")
        assert result is not None
        assert result["name"] == "拓荆科技"
        assert result["code"] == "688072"
        assert result["price"] == 640.00
        assert result["change"] == -16.68
        assert result["pct_change"] == -2.54
        assert result["high"] == 675.00
        assert result["low"] == 635.73
        assert result["turnover_rate"] == 1.19
        assert result["market_cap"] == pytest.approx(1869.91e8)  # 亿 → 元
        assert result["float_market_cap"] == pytest.approx(1818.80e8)
        assert result["PB"] == 14.55

    @patch("finance_agent.data.akshare_client.requests.get")
    def test_pe_field_not_consumed(self, mock_get, client):
        """腾讯串携带 TTM 口径市盈率（field 39=85.97），quote MUST NOT 输出 PE 键。"""
        mock_get.return_value = self._gbk_response(self.GOLDEN)
        result = client._fetch_tencent_quote("688072")
        assert "PE" not in result
        assert "PE_ttm" not in result
        assert "PE_static" not in result

    @patch("finance_agent.data.akshare_client.requests.get")
    def test_truncated_string_missing_market_cap_returns_none(self, mock_get, client):
        """关键字段（price/market_cap）缺失 → None（触发回退），不抛异常。"""
        truncated = 'v_sh688072="1~拓荆科技~688072~640.00'  # 只有 4 段
        mock_get.return_value = self._gbk_response(truncated)
        assert client._fetch_tencent_quote("688072") is None

    @patch("finance_agent.data.akshare_client.requests.get")
    def test_request_exception_returns_none(self, mock_get, client):
        mock_get.side_effect = ConnectionError("refused")
        assert client._fetch_tencent_quote("688072") is None

    @patch("finance_agent.data.akshare_client.requests.get")
    def test_non_numeric_optional_field_skipped(self, mock_get, client):
        """可选字段非数值（如换手率位是 '-'）跳过该键，不炸解析。"""
        bad = self.GOLDEN.replace("~1.19~85.97~", "~-~85.97~")
        mock_get.return_value = self._gbk_response(bad)
        result = client._fetch_tencent_quote("688072")
        assert result is not None
        assert "turnover_rate" not in result
        assert result["market_cap"] == pytest.approx(1869.91e8)

    def test_symbol_prefix(self, client):
        """深市代码走 sz 前缀（_to_sina_symbol 复用）。"""
        assert client._to_sina_symbol("002371") == "sz002371"
        assert client._to_sina_symbol("920002") == "bj920002"  # 北交所 92 新号段
        assert client._to_sina_symbol("900901") == "sh900901"  # 沪 B 保持 sh


class TestFetchMarketCapsBulk:
    """市值兜底链（design「市值兜底源（腾讯批量）」）：qt.gtimg.cn 批量报价取流通市值。

    串形与单标的相同（`v_<symbol>="...";` 批量拼接，`;` 分隔）；field 44 =
    流通市值（亿）×1e8 归一到元。整批失败/整串不可解析 → ERROR + None
    （调用方 cap_data_missing，MUST NOT 以成交额等替代口径冒充）；个别码缺失
    （停牌/退市/字段空）→ WARNING 并返回已解析子集（覆盖校验交调用方）。
    """

    FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "tencent_batch_quotes_sample.txt"

    @staticmethod
    def _gbk_response(payload: str | bytes):
        resp = requests.Response()
        resp.status_code = 200
        resp._content = payload if isinstance(payload, bytes) else payload.encode("gbk")
        return resp

    @staticmethod
    def _quote_line(symbol: str, code: str, float_cap: str) -> str:
        """与真实串同形的报价行（88 段；仅代码/价格/市值段填值）。"""
        fields = [""] * 88
        fields[0], fields[1], fields[2], fields[3] = "1", "示例", code, "10.00"
        fields[44], fields[45] = float_cap, float_cap
        body = "~".join(fields)
        return f'v_{symbol}="{body}";'

    @patch("finance_agent.data.akshare_client.requests.get")
    def test_real_batch_sample_parses_float_caps(self, mock_get, client):
        """真实抓取样本（2026-10-16，GBK 原始字节）：五码全解，数值=流通市值（元）。"""
        mock_get.return_value = self._gbk_response(self.FIXTURE.read_bytes())

        caps = client.fetch_market_caps_bulk(["600519", "000001", "300750", "688981", "430047"])

        assert caps is not None
        assert caps["600519"] == pytest.approx(16613.58e8)  # 茅台流通市值 ~1.66 万亿元
        assert caps["000001"] == pytest.approx(2231.65e8)
        assert caps["300750"] == pytest.approx(11801.91e8)
        assert caps["688981"] == pytest.approx(2053.81e8)  # A 股流通口径（非总市值 8790 亿）
        assert caps["430047"] == pytest.approx(14.71e8)
        assert client.sources_seen["market_cap"] == {"tencent"}
        # 单请求批量（非逐标的）：URL 携带全部代码
        url = mock_get.call_args.args[0]
        assert mock_get.call_count == 1
        assert "sh600519" in url and "sz300750" in url and "bj430047" in url

    @patch("finance_agent.data.akshare_client.requests.get")
    def test_prefixed_codes_accepted_and_normalized(self, mock_get, client):
        """入参兼容带交易所前缀形 → 返回键统一 6 位裸码。"""
        mock_get.return_value = self._gbk_response(
            self._quote_line("sh600519", "600519", "16613.58")
        )

        caps = client.fetch_market_caps_bulk(["sh600519"])

        assert caps == {"600519": pytest.approx(16613.58e8)}

    def test_bj_920_segment_uses_bj_prefix(self, client):
        """北交所 92 新号段 → bj（腾讯仅认 bj；sh/sz 空响应）；沪 B 900xxx 保持 sh。

        覆盖修复：新浪 spot 含 ~351 个 92xxxx 码，若错走 sh 前缀，兜底批量对它们
        全缺 → 参与集覆盖不全 → 每日 cap_data_missing 永不产行。
        """
        assert client._to_sina_symbol("920002") == "bj920002"
        assert client._to_sina_symbol("920008") == "bj920008"
        assert client._to_sina_symbol("900901") == "sh900901"  # 沪 B 不得一刀切进 bj
        assert client._to_sina_symbol("430047") == "bj430047"  # 既有北交所号段行为不变

    @patch("finance_agent.data.akshare_client.requests.get")
    def test_batch_url_uses_bj_for_920_segment(self, mock_get, client):
        """批量请求 URL：92 码走 bj，900 沪 B 仍走 sh（请求与解析两侧同时验证）。"""
        mock_get.return_value = self._gbk_response(
            self._quote_line("bj920002", "920002", "20.65")
            + "\n"
            + self._quote_line("sh900901", "900901", "12.34")
        )

        caps = client.fetch_market_caps_bulk(["920002", "900901"])

        assert caps == {
            "920002": pytest.approx(20.65e8),
            "900901": pytest.approx(12.34e8),
        }
        url = mock_get.call_args.args[0]
        assert "bj920002" in url and "sh900901" in url
        assert "sh920002" not in url

    @patch("finance_agent.data.akshare_client.requests.get")
    def test_real_batch_sample_includes_bj_920_segment(self, mock_get, client):
        """金样本含北交所 92 新号段行（bj920002 万达轴承 / bj920008 成电光信，实抓）。"""
        mock_get.return_value = self._gbk_response(self.FIXTURE.read_bytes())

        caps = client.fetch_market_caps_bulk(["920002", "920008"])

        assert caps is not None
        assert caps["920002"] == pytest.approx(20.65e8)
        assert caps["920008"] == pytest.approx(6.98e8)
        url = mock_get.call_args.args[0]
        assert "bj920002" in url and "bj920008" in url

    @patch("finance_agent.data.akshare_client.requests.get")
    def test_splits_into_chunks_of_100(self, mock_get, client, monkeypatch):
        """>100 码切批（≤100 码/批）+ 批间小睡；每批各自请求。"""
        monkeypatch.setattr("finance_agent.data.akshare_client._TENCENT_BATCH_SLEEP_S", 0.0)

        def fake_get(url: str, timeout: float):
            symbols = url.split("=", 1)[1].split(",")
            body = "\n".join(
                self._quote_line(symbol, symbol[2:], f"{index + 1}.5")
                for index, symbol in enumerate(symbols)
            )
            return self._gbk_response(body)

        mock_get.side_effect = fake_get

        caps = client.fetch_market_caps_bulk([f"{index:06d}" for index in range(150)])

        assert caps is not None
        assert len(caps) == 150
        assert mock_get.call_count == 2
        for call in mock_get.call_args_list:
            symbols = call.args[0].split("=", 1)[1].split(",")
            assert len(symbols) <= 100

    @patch("finance_agent.data.akshare_client.requests.get")
    def test_unparseable_body_returns_none_and_logs_error(self, mock_get, client, caplog):
        """整串不可解析（网关错误页等）→ ERROR + None，不返回空 dict 冒充。"""
        mock_get.return_value = self._gbk_response("<html>gateway error</html>")

        with caplog.at_level("ERROR", logger="finance_agent.data.akshare_client"):
            caps = client.fetch_market_caps_bulk(["600519"])

        assert caps is None
        assert client.sources_seen["market_cap"] == set()
        assert any("批量" in record.getMessage() for record in caplog.records), "无 ERROR 日志"

    @patch("finance_agent.data.akshare_client.requests.get")
    def test_request_exception_returns_none(self, mock_get, client):
        mock_get.side_effect = ConnectionError("refused")

        assert client.fetch_market_caps_bulk(["600519"]) is None
        assert client.sources_seen["market_cap"] == set()

    @patch("finance_agent.data.akshare_client.requests.get")
    def test_transient_request_error_retries_same_batch(self, mock_get, client, monkeypatch):
        """单批瞬时断连（SSL EOF/RemoteDisconnected）→ 重试同批，不整批放弃。"""
        monkeypatch.setattr(
            "finance_agent.data.akshare_client._TENCENT_BATCH_RETRY_SLEEP_S",
            0.0,
            raising=False,
        )
        mock_get.side_effect = [
            requests.exceptions.SSLError("EOF occurred in violation of protocol"),
            requests.exceptions.ConnectionError("Remote end closed connection"),
            self._gbk_response(self._quote_line("sh600519", "600519", "16613.58")),
        ]

        caps = client.fetch_market_caps_bulk(["600519"])

        assert caps == {"600519": pytest.approx(16613.58e8)}
        assert mock_get.call_count == 3
        assert client.sources_seen["market_cap"] == {"tencent"}

    @patch("finance_agent.data.akshare_client.requests.get")
    def test_retry_exhausted_returns_none(self, mock_get, client, monkeypatch, caplog):
        """连续失败至重试上限 → 仍返回 None（全覆盖否则 cap_data_missing 语义不变）。"""
        monkeypatch.setattr(
            "finance_agent.data.akshare_client._TENCENT_BATCH_RETRY_SLEEP_S",
            0.0,
            raising=False,
        )
        mock_get.side_effect = requests.exceptions.ConnectionError("refused")

        with caplog.at_level("ERROR", logger="finance_agent.data.akshare_client"):
            caps = client.fetch_market_caps_bulk(["600519"])

        assert caps is None
        assert mock_get.call_count == 3
        assert client.sources_seen["market_cap"] == set()
        assert any("重试" in record.getMessage() for record in caplog.records)

    @patch("finance_agent.data.akshare_client.requests.get")
    def test_incomplete_coverage_warns_but_returns_parsed(self, mock_get, client, caplog):
        """条数不齐：返回已解析子集 + WARNING（缺失数/总数可审计）。"""
        mock_get.return_value = self._gbk_response(
            self._quote_line("sh600519", "600519", "16613.58")
        )

        with caplog.at_level("WARNING", logger="finance_agent.data.akshare_client"):
            caps = client.fetch_market_caps_bulk(["600519", "000001"])

        assert caps == {"600519": pytest.approx(16613.58e8)}
        assert any("不齐" in record.getMessage() for record in caplog.records), "无覆盖警告"

    @patch("finance_agent.data.akshare_client.requests.get")
    def test_empty_cap_field_skipped_as_missing(self, mock_get, client):
        """流通市值字段为空的码（停牌/退市形）跳过，不写 0/NaN 冒充。"""
        mock_get.return_value = self._gbk_response(
            self._quote_line("sh600519", "600519", "")
            + "\n"
            + self._quote_line("sz000001", "000001", "2231.65")
        )

        caps = client.fetch_market_caps_bulk(["600519", "000001"])

        assert caps == {"000001": pytest.approx(2231.65e8)}

    def test_empty_codes_returns_none(self, client, caplog):
        with caplog.at_level("WARNING", logger="finance_agent.data.akshare_client"):
            assert client.fetch_market_caps_bulk([]) is None


class TestQuoteSourceCaliber:
    """口径裁决单测（update-quote-primary-source design §2）。

    双源形：腾讯主源与百度回退各自的 market_cap/PB 期望值独立钉死，
    MUST NOT 跨源融合；market_cap 统一为元；PE 双路径均不产出。
    """

    @patch("finance_agent.data.akshare_client.requests.get")
    def test_tencent_caliber_golden(self, mock_get, client):
        mock_get.return_value = TestFetchTencentQuote._gbk_response(TestFetchTencentQuote.GOLDEN)
        result = client.fetch_stock_quote("688072")
        assert result["market_cap"] == pytest.approx(1869.91e8)  # 元
        assert result["PB"] == 14.55  # 腾讯口径，原样保留
        assert "PE" not in result

    @patch("finance_agent.data.akshare_client.ak")
    def test_baidu_caliber_golden(self, mock_ak, client, monkeypatch):
        monkeypatch.setattr(
            "finance_agent.data.akshare_client.AKShareClient._fetch_tencent_quote",
            lambda self, code: None,
        )
        mock_ak.stock_zh_a_spot_em.return_value = None
        mock_ak.stock_zh_valuation_baidu.side_effect = [
            pd.DataFrame({"date": [date(2026, 9, 7)], "value": [1869.91]}),
            pd.DataFrame({"date": [date(2026, 9, 7)], "value": [14.71]}),
        ]
        mock_ak.stock_zh_a_hist_tx.return_value = pd.DataFrame(
            {"date": [date(2026, 9, 8)], "close": [640.0]}
        )
        mock_ak.stock_info_a_code_name.return_value = pd.DataFrame(
            {"code": ["688072"], "name": ["拓荆科技"]}
        )
        result = client.fetch_stock_quote("688072")
        assert result["market_cap"] == pytest.approx(1869.91e8)  # 元（×1e8 归一）
        assert result["PB"] == 14.71  # 百度口径，与腾讯原样并存、不融合
        assert "PE" not in result


class TestSnapshotCreditImpairment:
    """add-banking-industry-calibration：快照增列信用减值损失及同比（列存在即纳入）。

    光大 601818 形态：-24% 净利增长的真实驱动（信用减值 208.79 亿 vs 159.02 亿，
    +31.3%）——快照不携带该列则报告无法回答「主动提储还是资产质量恶化」。
    """

    def _bank_inc_df(self):
        return pd.DataFrame(
            {
                "报告日": ["20260630", "20250630", "20241231"],
                "营业总收入": [13_620_000_000.0, 12_950_000_000.0, 26_400_000_000.0],
                "营业成本": [None, None, None],
                "归母净利润": [9_050_000_000.0, 11_540_000_000.0, 41_600_000_000.0],
                "信用减值损失": [20_879_000_000.0, 15_902_000_000.0, 32_100_000_000.0],
            }
        )

    def _bank_bs_df(self):
        return pd.DataFrame(
            {
                "报告日": ["20260630"],
                "资产总计": [770_000_000_000.0],
                "负债合计": [700_000_000_000.0],
            }
        )

    @patch("finance_agent.data.akshare_client.ak")
    def test_bank_snapshot_carries_credit_impairment(self, mock_ak, client):
        mock_ak.stock_financial_report_sina.side_effect = lambda stock, symbol: (
            self._bank_inc_df() if symbol == "利润表" else self._bank_bs_df()
        )
        snap = client.fetch_latest_period_snapshot("601818")
        assert snap["信用减值损失"] == 208.79
        # 同比按原始元值计算（#190 纪律）：(208.79 - 159.02)/159.02 = 31.30%
        assert snap["信用减值损失同比(%)"] == 31.3

    @patch("finance_agent.data.akshare_client.ak")
    def test_no_credit_impairment_column_absent(self, mock_ak, client):
        inc = self._bank_inc_df().drop(columns=["信用减值损失"])
        mock_ak.stock_financial_report_sina.side_effect = lambda stock, symbol: (
            inc if symbol == "利润表" else self._bank_bs_df()
        )
        snap = client.fetch_latest_period_snapshot("601818")
        assert "信用减值损失" not in snap
        assert "信用减值损失同比(%)" not in snap

    @patch("finance_agent.data.akshare_client.ak")
    def test_credit_impairment_no_prior_period_absent(self, mock_ak, client):
        inc = self._bank_inc_df()[self._bank_inc_df()["报告日"] != "20250630"]
        mock_ak.stock_financial_report_sina.side_effect = lambda stock, symbol: (
            inc if symbol == "利润表" else self._bank_bs_df()
        )
        snap = client.fetch_latest_period_snapshot("601818")
        assert "信用减值损失同比(%)" not in snap


class TestFetchKlineLastBarAttr:
    """issue #623：fetch_kline 成功帧 MUST 携带末根 bar 日期（attrs）。

    消费方是 nodes/fetch 的新鲜度守卫——回退源静默陈旧（688297 2026-11-24
    实证：新浪回退帧止于昨收）必须留下可判定的标记。
    """

    @patch("finance_agent.data.akshare_client.ak")
    def test_eastmoney_path_sets_last_bar_attr(self, mock_ak, client):
        mock_ak.stock_zh_a_hist.return_value = pd.DataFrame(
            {
                "日期": pd.to_datetime(["2026-08-01", "2026-08-02", "2026-08-03"]),
                "开盘": [4500.0] * 3,
                "收盘": [4510.0, 4530.0, 4540.0],
                "最高": [4520.0] * 3,
                "最低": [4490.0] * 3,
                "成交量": [100.0] * 3,
            }
        )
        result = client.fetch_kline("600519", days=3)
        assert result.attrs["last_bar_date"] == "2026-08-03"

    @patch("finance_agent.data.akshare_client.ak")
    def test_sina_fallback_path_sets_last_bar_attr(self, mock_ak, client, monkeypatch):
        monkeypatch.setattr("finance_agent.data.akshare_client._AK_MAX_RETRIES", 1)
        monkeypatch.setattr("finance_agent.data.akshare_client._AK_RETRY_DELAY", 0)
        mock_ak.stock_zh_a_hist.side_effect = ConnectionError("RST")
        mock_ak.stock_zh_a_daily.return_value = pd.DataFrame(
            {
                "date": ["2026-08-01", "2026-08-02"],
                "open": [4500.0, 4520.0],
                "high": [4520.0, 4540.0],
                "low": [4490.0, 4510.0],
                "close": [4510.0, 4530.0],
                "volume": [100.0, 110.0],
            }
        )
        result = client.fetch_kline("600519", days=2)
        assert result.attrs["last_bar_date"] == "2026-08-02"

    @patch("finance_agent.data.akshare_client.ak")
    def test_tx_fallback_path_sets_last_bar_attr(self, mock_ak, client, monkeypatch):
        monkeypatch.setattr("finance_agent.data.akshare_client._AK_MAX_RETRIES", 1)
        monkeypatch.setattr("finance_agent.data.akshare_client._AK_RETRY_DELAY", 0)
        mock_ak.stock_zh_a_hist.side_effect = ConnectionError("RST")
        mock_ak.stock_zh_a_daily.return_value = pd.DataFrame()
        mock_ak.stock_zh_a_hist_tx.return_value = pd.DataFrame(
            {
                "date": ["2026-08-01", "2026-08-02", "2026-08-03"],
                "open": [4500.0] * 3,
                "high": [4520.0] * 3,
                "low": [4490.0] * 3,
                "close": [4510.0, 4530.0, 4540.0],
                "volume": [100.0] * 3,
                "amount": [1e8] * 3,
                "turnover": [0.01] * 3,
            }
        )
        result = client.fetch_kline("600519", days=3)
        assert result.attrs["last_bar_date"] == "2026-08-03"


class TestFetchMarketRefBulk:
    """extend-factor-library-coverage §8：腾讯批量参考数据（流通市值/总市值/换手率）。"""

    @staticmethod
    def _gbk_response(payload: str):
        resp = requests.Response()
        resp.status_code = 200
        resp._content = payload.encode("gbk")
        return resp

    def _line(self, symbol: str, code: str, float_cap: str, total_cap: str, turnover: str) -> str:
        fields = [""] * 88
        fields[0], fields[1], fields[2], fields[3] = "1", "示例", code, "10.00"
        fields[38], fields[44], fields[45] = turnover, float_cap, total_cap
        return f'v_{symbol}="{"~".join(fields)}";'

    @patch("finance_agent.data.akshare_client.requests.get")
    def test_parses_three_fields(self, mock_get, client):
        mock_get.return_value = self._gbk_response(
            self._line("sh600519", "600519", "18405.70", "18405.70", "0.32")
        )
        ref = client.fetch_market_ref_bulk(["600519"])
        assert ref is not None
        got = ref["600519"]
        assert got["float_cap"] == pytest.approx(18405.70e8)
        assert got["total_cap"] == pytest.approx(18405.70e8)
        # 腾讯换手率为百分数（0.32）→ 归一为小数（0.0032）
        assert got["turnover"] == pytest.approx(0.0032)

    @patch("finance_agent.data.akshare_client.requests.get")
    def test_unparseable_batch_returns_none(self, mock_get, client):
        mock_get.return_value = self._gbk_response("not-a-quote;")
        assert client.fetch_market_ref_bulk(["600519"]) is None

    @patch("finance_agent.data.akshare_client.requests.get")
    def test_caps_bulk_still_returns_float_caps(self, mock_get, client):
        # 既有接口返回类型不变（dict[str, float]），内部复用 ref 解析
        mock_get.return_value = self._gbk_response(
            self._line("sh600519", "600519", "16613.58", "17000.00", "0.50")
        )
        caps = client.fetch_market_caps_bulk(["600519"])
        assert caps == {"600519": pytest.approx(16613.58e8)}


class TestFetchSymbolShareHistory:
    """extend-factor-library-coverage §9：新浪不复权日线的流通股本/换手率（回填源）。"""

    @staticmethod
    def _frame() -> pd.DataFrame:
        return pd.DataFrame(
            {
                "date": ["2026-11-24", "2026-11-25"],
                "open": [10.0, 10.2],
                "high": [10.3, 10.4],
                "low": [9.9, 10.1],
                "close": [10.2, 10.3],
                "volume": [1.0e6, 1.1e6],
                "amount": [1.0e7, 1.1e7],
                "outstanding_share": [1.0e9, 1.0e9],
                "turnover": [0.011, 0.012],
            }
        )

    @patch("finance_agent.data.akshare_client.ak")
    def test_parses_share_history(self, mock_ak, client):
        mock_ak.stock_zh_a_daily.return_value = self._frame()
        frame = client.fetch_symbol_share_history("600519", "2026-11-24", "2026-11-25")
        assert frame is not None
        assert list(frame.columns) == ["date", "close", "outstanding_share", "turnover"]
        assert frame.loc[0, "close"] == pytest.approx(10.2)
        assert frame.loc[0, "outstanding_share"] == pytest.approx(1.0e9)
        assert frame.loc[0, "turnover"] == pytest.approx(0.011)

    @patch("finance_agent.data.akshare_client.ak")
    def test_missing_share_column_returns_none(self, mock_ak, client):
        mock_ak.stock_zh_a_daily.return_value = self._frame().drop(columns=["outstanding_share"])
        assert client.fetch_symbol_share_history("600519", "2026-11-24", "2026-11-25") is None


class TestAkShareRealApiContract:
    """真实 akshare API 对账：整模块 MagicMock 会把端点改名/签名漂移吞成静默通过。

    静态扫描源码中所有 ``ak.<端点>`` 引用与调用点，对已安装的真实 akshare 校验：
    1) 端点属性存在；2) 调用 kwargs / 位置参数数量能被真实签名 bind 接受。
    这样只需升级 akshare 或改调用参数，契约测试先红，不依赖人工记忆。
    """

    def test_referenced_endpoints_exist_and_signatures_accept_call_sites(self):
        import ast
        import inspect
        from pathlib import Path

        import akshare

        src_root = Path(__file__).resolve().parents[2] / "src" / "finance_agent"
        refs: set[str] = set()
        calls: list[tuple[str, str, int, list, list]] = []
        for path in src_root.rglob("*.py"):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            imports_ak = any(
                isinstance(node, ast.Import)
                and any(a.name == "akshare" and a.asname == "ak" for a in node.names)
                for node in ast.walk(tree)
            )
            if not imports_ak:
                continue
            for node in ast.walk(tree):
                if (
                    isinstance(node, ast.Attribute)
                    and isinstance(node.value, ast.Name)
                    and node.value.id == "ak"
                ):
                    refs.add(node.attr)
                if not isinstance(node, ast.Call):
                    continue
                fn = node.func
                attr = None
                call_args: list[ast.expr] = []
                # 直接调用 ak.foo(...)
                if (
                    isinstance(fn, ast.Attribute)
                    and isinstance(fn.value, ast.Name)
                    and fn.value.id == "ak"
                ):
                    attr = fn.attr
                    call_args = list(node.args)
                # _call_ak(ak.foo, ...)
                elif (
                    isinstance(fn, ast.Name)
                    and fn.id == "_call_ak"
                    and node.args
                    and isinstance(node.args[0], ast.Attribute)
                    and isinstance(node.args[0].value, ast.Name)
                    and node.args[0].value.id == "ak"
                ):
                    attr = node.args[0].attr
                    call_args = list(node.args[1:])
                if attr is None:
                    continue
                if any(isinstance(a, ast.Starred) for a in call_args) or any(
                    k.arg is None for k in node.keywords
                ):
                    continue
                # _call_ak 自身的包装参数不转发给 akshare 端点
                is_wrapper_call = isinstance(fn, ast.Name) and fn.id == "_call_ak"
                wrapper_kw = {"failure_sink"} if is_wrapper_call else set()
                kw_names = [k.arg for k in node.keywords if k.arg and k.arg not in wrapper_kw]
                calls.append((path.name, attr, node.lineno, call_args, kw_names))

        assert refs, "源码中应存在 ak.* 端点引用"
        missing = sorted(ref for ref in refs if not hasattr(akshare, ref))
        assert missing == [], f"akshare 端点不存在（升级改名/误拼）: {missing}"

        problems: list[str] = []
        checked = 0
        for filename, attr, lineno, args, kwargs in calls:
            real = getattr(akshare, attr, None)
            if real is None:
                continue
            try:
                sig = inspect.signature(real)
            except (TypeError, ValueError):
                continue
            try:
                sig.bind(*([None] * len(args)), **dict.fromkeys(kwargs, None))
            except TypeError as exc:
                problems.append(f"{filename}:{lineno} ak.{attr} 调用签名不兼容: {exc}")
            checked += 1
        assert checked > 0
        assert problems == [], "\n".join(problems)
