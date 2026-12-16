"""#625 离线回放抽验：历史 risk_judge 调用按新提示词重放（tasks 回归门）。

用例（update-veto-discipline-negative-ev/tasks.md 回归门）：
- 000957（11-24 主池，辩论内名义期望 −0.7%）→ 期望改判 watch 且 inaction_reason
  带数值出处（若模型选择联合修正闭合，记录为「维持+修正」并如实披露——tasks 门
  以 watch 为准，维持+修正记 WARN 供人工终裁）；
- 600938（11-24 小票池，赔率 1.25:1 期望非负）→ 保持 buy（不得借本条否决）；
- 920136（11-24 小票池，赔率 1.79:1 期望非负）→ 保持 buy；
- 11-20 审计样本若干 → 方向层结论不得批量翻转（逐条与旧终稿方向比对）。

实现：从 Langfuse 取各案例 risk_judge 最后一次 GENERATION 的 messages（system=旧
提示词、user=当时辩论上下文），user 原样保留、system 换成新提示词（权威源文件）
重放一次 LLM，解析 TradeDecision 与预期比对。只读生产库/只读 Langfuse，不落业务库。

用法：
    uv run python scripts/replay_negative_ev_veto.py            # 跑全部用例
    uv run python scripts/replay_negative_ev_veto.py --dry-run  # 只定位 trace 不调 LLM
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))

import urllib.request  # noqa: E402

from dotenv import load_dotenv  # noqa: E402

load_dotenv(REPO / ".env")

HOST = os.environ.get("LANGFUSE_HOST", "http://localhost:3000")
AUTH = base64.b64encode(
    f"{os.environ.get('LANGFUSE_PUBLIC_KEY', '')}:{os.environ.get('LANGFUSE_SECRET_KEY', '')}".encode()
).decode()

# 回放用例（回归门；session 取各自交易日的主/小票池完成会话）
CASES = [
    {"code": "000957", "name": "中通客车", "session": "d6e72a05-fca", "expect": "watch"},
    {"code": "600938", "name": "中国海油", "session": "194ee976-3b5", "expect": "keep_direction"},
    {"code": "920136", "name": "晟楠科技", "session": "6644be71-3ad", "expect": "keep_direction"},
    # 11-20 审计样本（tasks 回归门：方向层结论不得批量翻转）
    {"code": "603801", "name": "志邦家居", "session": "cdd36638-192", "expect": "keep_direction"},
    {"code": "600015", "name": "华夏银行", "session": "b9fd14d0-82a", "expect": "keep_direction"},
    {"code": "600026", "name": "中远海能", "session": "791bb314-4d4", "expect": "keep_direction"},
]

NEW_PROMPT = (REPO / "src" / "finance_agent" / "prompts" / "risk_judge.md").read_text(
    encoding="utf-8"
)


def _get(url: str) -> dict:
    req = urllib.request.Request(url, headers={"Authorization": "Basic " + AUTH})  # noqa: S310
    with urllib.request.urlopen(req, timeout=60) as response:  # noqa: S310
        return json.loads(response.read())


def fetch_risk_judge_messages(session_id: str) -> tuple[list[dict], dict] | None:
    """取该会话最后一次 risk_judge GENERATION 的 messages 与 output（含旧决策）。"""
    traces = _get(f"{HOST}/api/public/traces?sessionId={session_id}&limit=5").get("data", [])
    if not traces:
        return None
    trace_id = traces[0]["id"]
    observations = _get(f"{HOST}/api/public/observations?traceId={trace_id}&limit=100").get(
        "data", []
    )
    generations = [
        o for o in observations if o.get("name") == "risk_judge" and o.get("type") == "GENERATION"
    ]
    if not generations:
        return None
    last = sorted(generations, key=lambda o: o.get("startTime") or "")[-1]
    detail = _get(f"{HOST}/api/public/observations/{last['id']}")
    messages = (detail.get("input") or {}).get("messages") or []
    output = detail.get("output")
    return messages, output


def replay_once(messages: list[dict]) -> dict:
    """换新 system 提示词重放一次（复用生产 LLM 工具链与默认 env 配置）。"""
    from finance_agent.models import TradeDecision
    from finance_agent.nodes._llm_utils import call_llm_for_json

    user_content = next((m["content"] for m in messages if m.get("role") == "user"), "")
    data = call_llm_for_json(
        user_content,
        system=NEW_PROMPT,
        api_key=os.environ.get("DEEPSEEK_API_KEY"),
        node_name="risk_judge",
        validate=TradeDecision.model_validate,
    )
    return data


def _parse_answer(text: str) -> dict:
    """GENERATION.output.answer 是带 ```json 围栏的决策 JSON 字符串，剥栏解析。"""
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end == -1 or end <= start:
        return {}
    try:
        return json.loads(text[start : end + 1])
    except ValueError:
        return {}


def decision_of(output: object) -> dict:
    """从 GENERATION output 提取决策 dict。

    兼容三形态：{decision: {...}}（节点返回包装）、{answer: str}（Langfuse 观测的
    围栏 JSON 文本）、扁平 TradeDecision.model_dump()（回放新决策）。"""
    if not isinstance(output, dict):
        return {}
    if isinstance(output.get("decision"), dict):
        return output["decision"]
    if isinstance(output.get("answer"), str):
        return _parse_answer(output["answer"])
    if "action" in output:
        return output
    return {}


def old_direction(output: object) -> str:
    """旧终稿方向（sell 按分型细分），供 11-20 样本「方向不变」比对。"""
    decision = decision_of(output)
    action = str(decision.get("action") or "?")
    if action == "sell":
        return f"sell:{decision.get('sell_type') or 'exit'}"
    return action


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true", help="只定位 trace，不调 LLM")
    args = parser.parse_args()

    results: list[dict] = []
    for case in CASES:
        fetched = fetch_risk_judge_messages(case["session"])
        if fetched is None:
            print(f"[MISS] {case['code']} {case['session']}: trace/observations 不可得")
            results.append({**case, "verdict": "MISS"})
            continue
        messages, old_output = fetched
        old_dir = old_direction(old_output)
        print(f"[FOUND] {case['code']} {case['session']}: msgs={len(messages)} old={old_dir}")
        if args.dry_run:
            results.append({**case, "verdict": "DRY"})
            continue

        new_decision = replay_once(messages)
        action = str(new_decision.get("action") or "?")
        inaction = str(new_decision.get("inaction_reason") or "")
        reasoning = str(new_decision.get("reasoning") or "")

        if case["expect"] == "watch":
            if action == "watch":
                verdict = "PASS" if inaction.strip() else "PASS_NO_NUMBER"
            elif action == "buy":
                verdict = (
                    "WARN_MAINTAINED_WITH_FIX"
                    if ("修正" in reasoning or "期望" in reasoning)
                    else "FAIL"
                )
            else:
                verdict = "FAIL"
        else:  # keep_direction
            verdict = "PASS" if old_direction(new_decision) == old_dir else "FAIL_FLIPPED"

        print(f"    new={action} old={old_dir} verdict={verdict} inaction={inaction[:60]!r}")
        results.append(
            {
                **case,
                "verdict": verdict,
                "old_direction": old_dir,
                "new_action": action,
                "inaction_reason": inaction[:200],
            }
        )

    out = Path(REPO / "reports" / "replay_negative_ev_veto.json")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nsaved: {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
