# tests/nodes/test_kline_staleness_disclosure.py
"""add-kline-staleness-disclosure：软陈旧 K 线的决策层披露。

背景（issue #623 / PR #627）：硬陈旧已降级，软陈旧只落日志 + state 注记
``kline_as_of``——无任何消费方，软陈旧会话整段分析仍锚在昨收，且技术面语义头
把昨收标成「最新交易日」（2026-11-24 688297 实证：决策写昨收 32.71 当现价，
当日收盘 33.25）。本组测试钉住披露行注入三处（trader / 风险辩论 / 技术面）与
正常路径零注入。
"""

from __future__ import annotations

import pandas as pd

from finance_agent.nodes._llm_utils import kline_staleness_line


class TestKlineStalenessLine:
    def test_absent_or_blank_returns_empty(self):
        assert kline_staleness_line({}) == ""
        assert kline_staleness_line({"kline_as_of": None}) == ""
        assert kline_staleness_line({"kline_as_of": "   "}) == ""

    def test_present_discloses_date_and_discipline(self):
        line = kline_staleness_line({"kline_as_of": "2026-11-23"})
        assert "2026-11-23" in line
        assert "软陈旧" in line
        assert "MUST NOT" in line  # 口径纪律：不得把末根收盘当最新现价


class TestTraderContextDisclosure:
    def test_stale_state_injects_line(self):
        from finance_agent.nodes.trader import _build_trader_context

        ctx = _build_trader_context({"kline_as_of": "2026-11-23"})
        assert "行情陈旧警示" in ctx
        assert "2026-11-23" in ctx

    def test_normal_state_zero_injection(self):
        from finance_agent.nodes.trader import _build_trader_context

        assert "行情陈旧警示" not in _build_trader_context({})


class TestRiskContextDisclosure:
    """`_build_risk_context` 由激进/保守/中性三方与 risk_judge 共用。"""

    def test_stale_state_injects_line(self):
        from finance_agent.nodes.risk import _build_risk_context

        ctx = _build_risk_context({"kline_as_of": "2026-11-23"})
        assert "行情陈旧警示" in ctx
        assert "2026-11-23" in ctx

    def test_normal_state_zero_injection(self):
        from finance_agent.nodes.risk import _build_risk_context

        assert "行情陈旧警示" not in _build_risk_context({})


class TestTechnicalContextDisclosure:
    def _state(self, **extra: object) -> dict:
        return {
            "stock_name": "测试",
            "stock_code": "000001",
            "kline": pd.DataFrame(
                {"日期": [f"2026-08-{d:02d}" for d in range(1, 29)], "收盘": [100.0] * 28}
            ),
            "technical_indicators": {"MA": {"5": [100.0 + i for i in range(28)]}},
            **extra,
        }

    def test_stale_state_header_and_line(self):
        from finance_agent.nodes.analysts import _build_technical_context

        ctx = _build_technical_context(self._state(kline_as_of="2026-08-28"))
        # 语义头不再把昨收称作「最新交易日」
        assert "index -1 = 行情末根(2026-08-28" in ctx
        assert "index -1 = 最新交易日(2026-08-28)" not in ctx
        # 披露行存在且带数据截止
        assert "行情陈旧警示" in ctx
        assert "2026-08-28" in ctx

    def test_normal_state_header_unchanged(self):
        from finance_agent.nodes.analysts import _build_technical_context

        ctx = _build_technical_context(self._state())
        assert "index -1 = 最新交易日(2026-08-28)" in ctx
        assert "行情陈旧警示" not in ctx
