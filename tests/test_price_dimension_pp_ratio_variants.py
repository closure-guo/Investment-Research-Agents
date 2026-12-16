"""fix-analysis-pipeline-gaps 14.x：价位校验非价格记号新变体（比率阈值 1 / 百分点 pp）。"""

from finance_agent.metrics.price_text import alias_occurrences, extract_commitments


def _values(text: str, scale: float = 8.5) -> list[float]:
    return [
        c.value for c in extract_commitments(text, scale=scale, aliases=alias_occurrences(text))
    ]


def test_ratio_threshold_one_not_price_603390_variant():
    # 603390（12-08）复现：「经营现金流与净利润之比回升至 1 以上」的阈值 1
    text = "待经营现金流与净利润之比回升至 1 以上且存货自 2.86 亿元去化后再评估。"
    assert 1.0 not in _values(text)


def test_percentage_point_pp_not_price_605162_variant():
    # 605162（12-09）复现：百分点单位（pp）的数值不是价位
    text = "VaR95 5.43% vs 止损距离 6.2% 冗余不足 1pp；机构 Q3 -1.42pp 净减持。"
    vals = _values(text)
    assert 1.0 not in vals and 1.42 not in vals


def test_pp_suffix_with_space_and_upper_case():
    assert 1.0 not in _values("冗余不足 1 PP。")
    assert 1.0 not in _values("冗余不足 1pp，另差 2 个百分点。")


def test_real_prices_still_detected():
    text = "止损 8.50，目标 9.80，现价 8.99，跌破 7.93 清仓。"
    vals = set(_values(text))
    assert {8.5, 9.8, 8.99, 7.93} <= vals


def test_pp_not_exempt_when_ascii_identifier_continues():
    # 「1ppp」类标识符后紧跟 ASCII 字母数字 → 不按百分点单位豁免（防泄漏）
    from finance_agent.metrics.price_text import classify

    text = "买入 8.5ppp 覆盖"
    # 仅验证 pp 守卫：该数字仍按价位候选/量纲外常规路径处理（非 NON_PRICE 语境豁免）
    span = (text.index("8.5"), text.index("8.5") + 3)
    dim = classify(text, span, aliases=alias_occurrences(text), scale=8.5)
    assert dim != "non_price"


def test_ebitda_multiple_not_price():
    # 603390（12-08）首轮实证：「净债务/EBITDA -2.56」的 2.56 是倍数不是价位
    assert 2.56 not in _values("净债务/EBITDA -2.56 为净现金结构。", scale=8.5)
