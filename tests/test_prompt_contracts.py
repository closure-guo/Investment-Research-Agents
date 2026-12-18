"""提示词行为契约（enhance-agent-prompt-quality）。

prompt 是行为契约的一部分：分析师必须含反幻觉硬规则与分析方法论，
辩论者必须含对抗性指令，决策层必须含语义契约，research_manager 必须
含评级表态，deep_mode 必须含输出约束。
"""

from pathlib import Path

import pytest

_PROMPTS_DIR = Path(__file__).resolve().parents[1] / "src/finance_agent/prompts"


def _load(name: str) -> str:
    if not name.endswith(".md"):
        name = f"{name}.md"
    return (_PROMPTS_DIR / name).read_text(encoding="utf-8")


ANALYSTS = ["fundamental_analyst", "macro_analyst", "technical_analyst", "sentiment_analyst"]


@pytest.mark.parametrize("name", ANALYSTS)
class TestAnalystAntiHallucination:
    def test_has_methodology_section(self, name):
        assert "## 分析方法论" in _load(f"{name}.md")

    def test_has_hard_rules_section(self, name):
        assert "## 反幻觉硬规则" in _load(f"{name}.md")

    def test_mandates_data_sufficiency_declaration(self, name):
        assert "数据不足" in _load(f"{name}.md")

    def test_mandates_period_annotation_discipline(self, name):
        """期次标注纪律（add-period-key-citation-validation）：多期次并存数值不得裸引。"""
        text = _load(f"{name}.md")
        assert "显式标注期次" in text
        assert "裸引" in text


class TestSentimentCaliberDisclosure:
    """板块口径显式化（update-report-data-disclosure，issue #233）。"""

    def test_mandates_sector_caliber_annotation(self):
        text = _load("sentiment_analyst.md")
        assert "板块口径" in text
        assert "混写" in text or "误读" in text


DEBATERS = ["bull_debater", "bear_debater", "risk_debater"]


@pytest.mark.parametrize("name", DEBATERS)
class TestDebaterAdversarialInstruction:
    def test_has_debate_discipline_section(self, name):
        assert "## 辩论纪律" in _load(f"{name}.md")

    def test_mandates_refute_opponent(self, name):
        text = _load(f"{name}.md")
        assert "反驳" in text
        assert "对方" in text

    def test_mandates_period_annotation_discipline(self, name):
        """辩论者引用财务数据同样承担期次标注纪律（issue #231）。"""
        text = _load(f"{name}.md")
        assert "显式标注期次" in text


DECISION_PROMPTS = ["trader", "risk_judge", "fund_manager"]


@pytest.mark.parametrize("name", DECISION_PROMPTS)
class TestDecisionSemantics:
    def test_has_semantics_section(self, name):
        assert "## 决策语义" in _load(f"{name}.md")


class TestTraderSemantics:
    def test_position_size_defined(self):
        text = _load("trader.md")
        assert "light" in text
        assert "moderate" in text
        assert "heavy" in text

    def test_confidence_anchored(self):
        assert "≥0.7" in _load("trader.md")


class TestRiskJudgeSemantics:
    def test_balanced_evidence_guidance(self):
        text = _load("risk_judge.md")
        # update-decision-buy-gates：均衡带=披露义务，增量检查仅约束方向翻转
        assert "均衡" in text
        assert "倾向 hold/watch" not in text
        assert "仅披露义务，不约束方向" in text
        assert "不受增量检查约束" in text
        assert "否决纪律与参数协商" in text
        assert "可执行参数缺口" in text


class TestFundManagerSemantics:
    def test_decision_options_defined(self):
        text = _load("fund_manager.md")
        assert "approve" in text
        assert "reject" in text
        assert "return" in text

    def test_action_confidence_contract(self):
        """D1：approve 必含操作定性（action）与置信度（confidence）的格式与语义说明。"""
        text = _load("fund_manager.md")
        assert '"action"' in text and '"confidence"' in text
        assert "操作定性" in text
        # approve 的对象是最终方案而非对裁决的赞成票（round5 误判根因）
        assert "最终交易方案" in text

    def test_reasoning_boundary_clause(self):
        """D2：审批理由职责边界——限定范围 + 禁止方向性投资背书（含反例锚点）。"""
        text = _load("fund_manager.md")
        assert "职责边界" in text
        assert "风控结论的一致性" in text
        assert "长期价值投资" in text  # 反例锚点
        assert "MUST NOT" in text


class TestResearchManagerStance:
    def test_has_stance_section(self):
        assert "## 评级表态" in _load("research_manager.md")

    def test_mandates_direction(self):
        text = _load("research_manager.md")
        assert "看多" in text
        assert "看空" in text
        assert "中性" in text


class TestResearchManagerAssumptionTable:
    """add-rm-assumption-table：固定 4 行假设表契约。"""

    def test_fixed_four_dimensions_and_json_example(self):
        text = _load("research_manager.md")
        assert "assumption_table" in text
        for dim in ("H1 竞争格局", "H2 成长驱动", "H3 盈利质量", "H4 估值与预期"):
            assert dim in text

    def test_evidence_cites_debate_argument_numbers(self):
        text = _load("research_manager.md")
        assert "角色+轮次+论点序号" in text
        assert "禁止引入辩论记录中不存在的论据" in text

    def test_inflection_signal_status_coupling(self):
        text = _load("research_manager.md")
        assert "可观察" in text
        assert "MUST NOT 为「成立」" in text

    def test_insufficient_evidence_degrades_honestly(self):
        text = _load("research_manager.md")
        assert "如实降级该行 status" in text
        assert "禁止编造证据或空话填充" in text


class TestDeepModeOutputConstraint:
    def test_has_output_constraint_section(self):
        assert "## 输出约束" in _load("deep_mode.md")

    def test_bounded_to_tool_output(self):
        assert "工具输出" in _load("deep_mode.md")


def _capture_focus_summary_system_prompt() -> str:
    """行为方式捕获 _build_focus_summary 实际构造的 system prompt（不读源码文本）。"""
    from unittest.mock import patch

    from finance_agent.nodes.report import _build_focus_summary

    captured: dict[str, str] = {}

    def fake_complete_text(messages, **kwargs):  # noqa: ARG001
        captured["system"] = messages[0]["content"]
        return "贵州茅台基本面稳健，现金流充沛，估值处于合理区间。", {"finish_reason": "stop"}

    state = {
        "stock_name": "贵州茅台",
        "api_key": "test-key",
        "analyst_reports": {"fundamental": {"summary": "营收稳健增长"}},
    }
    with patch("finance_agent.nodes.report.complete_text", side_effect=fake_complete_text):
        out = _build_focus_summary(state, "现金流", ["财务"])
    assert out, "前置：摘要构建分支未产出文本（未走到 LLM 提示词构造）"
    return captured["system"]


class TestReportSummaryGrounding:
    def test_mandates_material_only(self):
        system = _capture_focus_summary_system_prompt()
        assert "仅基于" in system
        assert "不得引入" in system


SRC_DIR = Path(__file__).resolve().parents[1] / "src/finance_agent"


def _string_literals(path: Path) -> list[str]:
    """AST 字符串常量（只扫字符串字面量，不受注释/文档误报影响）。"""
    import ast

    tree = ast.parse(path.read_text(encoding="utf-8"))
    return [
        node.value
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
    ]


class TestStockParsingConvergence:
    def test_stock_parsing_prompt_lives_only_in_react_agent(self):
        # nlp.py 必须不存在；股票解析提示词文本必须只出现在 react_agent.py 一处
        assert not (SRC_DIR / "nlp.py").exists()
        hits = []
        for py in SRC_DIR.rglob("*.py"):
            if any("你是A股股票代码解析助手" in s for s in _string_literals(py)):
                hits.append(str(py.relative_to(SRC_DIR)))
        assert hits == ["react_agent.py"], hits

    def test_react_system_prompt_removed(self):
        import finance_agent.react_agent as ra

        assert not hasattr(ra, "REACT_SYSTEM_PROMPT")


class TestCycleFitMethodology:
    """周期适配方法论契约（update-agent-prompt-cycle-fit）。"""

    def test_fundamental_relative_and_cycle_aware(self):
        text = _load("fundamental_analyst.md")
        assert "同业" in text
        assert "周期" in text or "环境" in text

    def test_technical_mandates_rsa_blunting_in_strong_trend(self):
        text = _load("technical_analyst.md")
        assert "钝化" in text
        assert "趋势" in text

    def test_macro_mandates_m1_m2_scissors(self):
        text = _load("macro_analyst.md")
        assert "剪刀差" in text

    def test_macro_mandates_stale_downweight(self):
        text = _load("macro_analyst.md")
        assert "滞后" in text


class TestTechnicalArrayOrderContract:
    """incident 022：引用 -1 前须核对序列尾部（正序，末尾=最新）。"""

    def test_technical_prompt_mandates_tail_verification(self):
        text = _load("technical_analyst.md")
        assert "序列尾部" in text or "末尾" in text
        assert "正序" in text


class TestClaimSemanticDeclarationPrompts:
    """harden-citation-semantic-coverage：分析师 prompt 声明 metric_name/period。"""

    @pytest.mark.parametrize(
        "prompt", ["technical_analyst", "macro_analyst", "fundamental_analyst"]
    )
    def test_data_analyst_prompts_declare_metric_name_and_period(self, prompt):
        text = (_PROMPTS_DIR / f"{prompt}.md").read_text(encoding="utf-8")
        assert '"metric_name"' in text
        assert '"period"' in text

    def test_prompts_declare_coverage_discipline(self):
        """覆盖纪律：正文每个关键数值须可追溯到 claim（ALCE recall 压力）。"""
        for prompt in ("technical_analyst", "macro_analyst", "fundamental_analyst"):
            text = (_PROMPTS_DIR / f"{prompt}.md").read_text(encoding="utf-8")
            assert "正文" in text and "claim" in text.lower()

    def test_sentiment_prompt_declares_optional_fields(self):
        """舆情分析师以 entity claim 为主：metric_name/period 标注为可选。"""
        text = (_PROMPTS_DIR / "sentiment_analyst.md").read_text(encoding="utf-8")
        assert "metric_name" in text


class TestOutOfVocabNullRule:
    """三标的冒烟实证（2026-09-01）：词表外 metric_name 判 FAIL 全为误报 →
    prompt 须指引「词表外/不确定置 null」；fundamental 另需 growth/quarterly 申报规则。"""

    @pytest.mark.parametrize(
        "prompt", ["technical_analyst", "macro_analyst", "fundamental_analyst"]
    )
    def test_prompts_mandate_null_for_out_of_vocab(self, prompt):
        text = (_PROMPTS_DIR / f"{prompt}.md").read_text(encoding="utf-8")
        assert "置 null" in text and "词表" in text

    def test_fundamental_mandates_growth_base_metric(self):
        """growth_rates.* 引用填基指标名（勿带 增长率/同比 后缀）。"""
        text = (_PROMPTS_DIR / "fundamental_analyst.md").read_text(encoding="utf-8")
        assert "基指标名" in text


@pytest.mark.parametrize("name", ANALYSTS)
class TestClaimDirectionDiscipline:
    """ehr-style-claim-direction：分析师 claim 申报纪律含 direction 必填。"""

    def test_mentions_direction_declaration(self, name):
        text = _load(f"{name}.md")
        assert "direction" in text
        assert "direction=negative" in text

    def test_has_negative_modifier_example(self, name):
        # 「下滑 X%」→ stated_value=X、direction=negative 的申报示例
        text = _load(f"{name}.md")
        assert "下滑 X%" in text
        assert "direction=negative" in text


class TestCoverageSourcesPrompts:
    """新信源消费契约（add-analyst-data-coverage Task 5）。"""

    def test_fundamental_consumes_announcements_and_reports(self):
        text = _load("fundamental_analyst.md")
        assert "公司公告列表" in text
        assert "券商研报列表" in text
        assert "不得直接作为你的结论依据" in text  # 防锚定条款

    def test_sentiment_consumes_unlock_and_blocks(self):
        text = _load("sentiment_analyst.md")
        assert "限售解禁" in text
        assert "大宗交易" in text


class TestFreshnessAndValuationPrompt:
    """prompt 契约：最新报告期校验 + 估值数字依据（update-financial-freshness-and-valuation）。"""

    def test_fundamental_mandates_latest_period_crosscheck(self):
        text = _load("fundamental_analyst.md")
        # 输入清单含两个新数据段
        assert "估值快照" in text
        assert "最新报告期快照" in text
        # 分析要点：年报趋势与最新报告期冲突必须并陈
        assert "最新报告期" in text
        assert "MUST" in text

    def test_fundamental_mandates_valuation_numbers(self):
        text = _load("fundamental_analyst.md")
        assert "PE_caliber" in text
        # 缺估值数据时显式声明，不得无数值断言贵贱
        assert "估值数据缺失" in text


class TestNarrativeFreshnessContract:
    """update-narrative-freshness（#189）：论据期次新鲜度契约。"""

    def test_bear_prompt_requires_latest_period_and_reversal_pairing(self):
        # 直读权威源（本文件其余契约同款 _load），不走 loader：
        # loader 是 Langfuse production 优先，dev 环境 .env 密钥经 api 导入注入
        # 进程后，本机 Langfuse 的过期部署快照会令权威源契约误红（快照滞后非
        # 代码回归；AGENTS.md：prompts/*.md 是唯一权威源，Langfuse 仅为快照）。
        assert "最新披露" in _load("bear_debater.md")
        assert "并列呈现" in _load("bear_debater.md")

    def test_focus_summary_builder_requires_pairing(self):
        system = _capture_focus_summary_system_prompt()
        assert "最新披露期次" in system
        assert "并列呈现" in system
        assert "单边" in system


class TestDeepModePeerComparison:
    def test_has_peer_comparison_branch(self):
        text = _load("deep_mode.md")
        assert "类型 D" in text
        assert "peer_codes" in text

    def test_single_pipeline_constraint_preserved(self):
        """对比=单次管线：禁止多跑的纪律仍在。"""
        text = _load("deep_mode.md")
        assert "单次" in text
        assert "禁止为多标的分别发起多次完整分析" in text

    def test_ambiguous_primary_disclosure(self):
        text = _load("deep_mode.md")
        assert "已以" in text and "主视角" in text


class TestFundamentalPeerConsumption:
    def test_has_peer_consumption_rule(self):
        text = _load("fundamental_analyst.md")
        assert "同业对比材料消费" in text
        assert "peer_comparison" in text

    def test_missing_marker_and_caliber(self):
        text = _load("fundamental_analyst.md")
        assert "—" in text  # 缺失标记不得虚构补齐
        assert "口径" in text


# ---------------------------------------------------------------------------
# 周期语义契约（add-horizon-semantics-to-decision-layer）
# ---------------------------------------------------------------------------

from finance_agent.prompts.contracts import HORIZON_CONTRACT  # noqa: E402

DECISION_LAYER = ["trader", "risk_judge", "fund_manager"]


class TestDecisionLayerHorizonContract:
    """决策层三 prompt 携带同源周期契约段（共享片段、字面一致）。"""

    @pytest.mark.parametrize("name", DECISION_LAYER)
    def test_carries_shared_horizon_contract(self, name):
        assert HORIZON_CONTRACT in _load(f"{name}.md")

    def test_contract_states_assessment_window(self):
        """契约段声明 T+20 考核口径（20 个交易日 / 沪深300 / ±2% 中性带）。"""
        assert "20 个交易日" in HORIZON_CONTRACT
        assert "沪深300" in HORIZON_CONTRACT
        assert "±2%" in HORIZON_CONTRACT

    def test_contract_buys_disclose_window_matching(self):
        """buy 不再承担催化剂证明义务：改为披露兑现窗口与考核窗口匹配（update-decision-buy-gates）。"""
        assert "兑现窗口与考核窗口的匹配情况" in HORIZON_CONTRACT
        assert "催化剂缺失本身不构成不买理由" in HORIZON_CONTRACT

    def test_contract_long_arguments_allowed_with_disclosure(self):
        """长线论据可作买入依据，须同步披露窗口错配风险（update-decision-buy-gates）。"""
        assert "长线论据（估值回归、产能释放等）可作为买入依据" in HORIZON_CONTRACT
        assert "窗口错配风险" in HORIZON_CONTRACT

    def test_contract_literal_20_tied_to_config(self):
        """字面 20 与 OUTCOME_DEFAULT_HORIZON_DAYS 联动声明存在。"""
        assert "OUTCOME_DEFAULT_HORIZON_DAYS" in HORIZON_CONTRACT


# ---------------------------------------------------------------------------
# 决策买入闸门拆除（update-decision-buy-gates Task 1）
# ---------------------------------------------------------------------------


def test_horizon_contract_is_settlement_not_gate():
    """周期契约段=纯结算口径：无催化剂义务、无长线禁令，有错配披露。"""
    text = HORIZON_CONTRACT
    assert "结算口径" in text and "而非决策门槛" in text
    assert "MUST 说明催化剂" not in text
    assert "MUST NOT 作为" not in text and "买入主因" not in text
    assert "窗口" in text and "OUTCOME_DEFAULT_HORIZON_DAYS" in text


def test_trader_has_stop_anchoring():
    md = _load("trader")
    assert "止损锚定与仓位预算" in md
    assert "max(2×日波动" in md or "max（2×日波动" in md
    assert "自由选边" in md
    # 回归修复（perfect_tight PARTIAL）：堵「带宽 vs 考核期波动」规避框架
    assert "预算化即定价" in md
    assert "不构成 trader 侧 watch 的独立理由" in md


def test_risk_judge_veto_discipline():
    md = _load("risk_judge")
    assert "否决纪律与参数协商" in md
    for kw in ("财务造假嫌疑", "退市", "流动性枯竭", "可执行参数缺口", "等比下调"):
        assert kw in md
    assert "倾向 hold/watch" not in md  # 旧倾向废除


def test_confidence_mid_band_deanchored():
    for name in ("trader", "risk_judge", "fund_manager"):
        md = _load(name)
        assert "示例 0.55" not in md
        assert "向示例值收敛" in md


class TestAnalystHorizonHint:
    """claim horizon_hint 申报纪律（可空申报，覆盖缺口不判 FAIL）。"""

    @pytest.mark.parametrize("name", ANALYSTS)
    def test_mandates_horizon_hint_declaration(self, name):
        text = _load(f"{name}.md")
        assert "horizon_hint" in text
        assert "short" in text and "mid" in text and "long" in text
        assert "覆盖缺口" in text

    @pytest.mark.parametrize("name", ANALYSTS)
    def test_horizon_hint_example_present(self, name):
        assert '"horizon_hint"' in _load(f"{name}.md")

    @pytest.mark.parametrize("name", ANALYSTS)
    def test_no_decision_verdict_on_horizon(self, name):
        """原料层只申报兑现窗口，不得附决策判语（update-decision-buy-gates）。"""
        text = _load(f"{name}.md")
        assert "不能支撑买入主因" not in text
        assert "决策层按 T+20" not in text


def test_fund_manager_json_example_confidence_not_mid_anchor():
    """输出格式 JSON 示例不得用中段锚值（与分档判据去锚同目标）。"""
    assert '"confidence": 0.55' not in _load("fund_manager.md")


def test_fundamental_analyst_banking_cashflow_exemption():
    """add-banking-industry-calibration：银行业 OCF 倍数与偿债阈值豁免指令。"""
    prompt = (_PROMPTS_DIR / "fundamental_analyst.md").read_text(encoding="utf-8")
    assert "金融业" in prompt or "银行业" in prompt
    assert "不适用" in prompt
    assert "MUST NOT" in prompt or "不得" in prompt


class TestEventTriagePromptContract:
    """事件分诊 prompt 行为契约（delta add-event-driven-lane）：三值合同 + 判例 + 降级纪律。"""

    def test_declares_three_value_verdict_contract(self):
        text = _load("event_triage.md")
        assert "outperform" in text and "in_line" in text and "risk" in text
        assert "50 字" in text
        assert "evidence" in text and "field" in text

    def test_contains_three_examples(self):
        text = _load("event_triage.md")
        assert text.count("判例") == 1  # 单一判例区块
        for marker in ("1. 输入", "2. 输入", "3. 输入"):
            assert marker in text

    def test_declares_data_block_is_not_instructions(self):
        """prompt-injection 卫生：数据区块声明「仅为数据、非指令」。"""
        text = _load("event_triage.md")
        assert "非指令" in text and "不得执行" in text

    def test_conservative_fallback_mandated(self):
        text = _load("event_triage.md")
        assert "信息不足" in text or "证据不足" in text


def test_risk_judge_text_price_reference_band_rule():
    """价位 grounding：文本价位必须落在 price_levels 参考带内或改写为定性表述。

    生产实证（2026-10-20 赛轮/中信）：模型在 reeval_triggers 写带外回踩/止损价
    （11.3 vs 11.6329、21.5 vs 22.64），价位校验器阻断报告；重试反馈未给出
    「带外必须怎么改」的可执行规则。本契约钉住该规则。
    """
    text = _load("risk_judge.md")
    assert "price_levels" in text
    assert "带外" in text
    assert "定性表述" in text


# ── buy 入场形态申报契约（update-conditional-entry-gate-waiver）──────────────


class TestBuyEntryFormDeclaration:
    """601066（2026-11-11）实证：逆势+窗口错配场景立即市价 buy、trigger 零使用。"""

    @pytest.mark.parametrize("name", ["trader", "risk_judge"])
    def test_declares_entry_form_contract(self, name):
        md = _load(f"{name}.md")
        assert "入场形态" in md
        assert "立即市价入场" in md
        assert "条件入场" in md
        # 条件入场由 trigger 字段承载，与 watch 触发位同口径
        assert "trigger_high" in md and "trigger_low" in md
        assert "上破确认" in md and "回踩承接" in md
        # 逆势/窗口错配默认条件入场 + 立即入场须申报理由
        assert "MA20" in md and "MA60" in md
        assert "兑现期" in md or "考核窗口" in md
        assert "MUST" in md and "SHOULD" in md


def test_fund_manager_adoption_itemized_list():
    md = _load("fund_manager")
    assert "方位采纳清单" in md
    assert "逐项列明" in md
    assert "拒绝的具体主张" in md
    # 仅复述总结论不构成完整采纳声明
    assert "采纳中性方框架" in md
    assert "MUST NOT" in md


def test_risk_judge_negative_ev_veto_clause():
    """update-veto-discipline-negative-ev（#625）：辩论内负期望 MUST 二选一
    （联合修正闭合后维持 / 修正不可闭合降档 watch 且带数值出处）；赔率不足但
    期望非负不构成否决（600938/920136 族不得被借本条否决）。"""
    md = _load("risk_judge")
    assert "辩论内负期望" in md
    assert "期望非负" in md
    assert "不构成否决" in md
    # 输入纪律：MUST 取辩论中已申报的概率与价位，MUST NOT 自造
    assert "MUST NOT 自造" in md
    # 修正不可闭合 → inaction_reason 带数值出处
    assert "inaction_reason" in md


def test_risk_judge_veto_discipline_covers_all_actions():
    """二选一禁令覆盖 buy/sell（601066 案：缺口话术绕开申报输出 buy）。"""
    md = _load("risk_judge")
    assert "任何 action" in md
    # 弃权修正（以仓位/复核机制承担缺口）MUST 归入缺口申报，不得话术绕开
    assert "不构成缺口" in md
    assert "仓位档位" in md and "复核机制" in md
