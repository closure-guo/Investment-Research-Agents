# 子代理 A 报告原文：学术 LLM 交易智能体框架与独立复现

> 以下为调研子代理 A 于 2026-12-26 返回的报告原文（19 次工具调用），仅清理了转义字符。
> 主会话事后二次核对：StockBench、Beta-Not-Alpha 与本报告一致；LiveTradeBench 的「买入持有跑赢全部智能体 / 市场约 +7.5%」**在原文中未得到支持**（论文未给基准）；AMA「实时跑赢买入持有」按全文表 1 属混合。详见 `主会话-核实记录.md`。

---

## 一、自称业绩（原论文，均为回测自称）

### 1. TradingAgents: Multi-Agents LLM Financial Trading Framework
- **作者/机构/日期/URL**：Yijia Xiao, Edward Sun, Di Luo, Wei Wang（Tauric Research）｜v1 2024-12-28，v7 2025-06-03｜https://arxiv.org/abs/2412.20138
- **证据档位**：T4（3 只股票 × 3 个月，无成本，未防泄漏）
- **设定**（已核实 arxiv HTML 全文）：美股 AAPL/GOOGL/AMZN 三只；2024-01-01–2024-03-29（仅约 3 个月，因每次决策需 11 次 LLM 调用+20 次工具调用）；基准为 B&H、MACD、KDJ+RSI、ZMR、SMA；**全文未建模任何交易成本**；正文声称仅用当日之前数据，但市场分析师示例日志日期为 2024 年 11 月，与回测窗口不符（潜在泄漏疑点）。
- **关键数字**（自称）：CR 26.62%（AAPL）/24.36%（GOOGL）/23.21%（AMZN）；Sharpe 8.21/6.39/5.60；MDD ≤2.11%；同窗 AAPL 的 B&H 为 −5.23%。
- **独立复现**：见下方 Luxembourg 复现研究。
- **证据方向**：自称「有 alpha」，但档位 T4，数字不可信程度高。

### 2. FinAgent / FinMem / HedgeAgents（自称，仅经搜索摘要核实，未逐条读全文）
- FinAgent（KDD 2024，https://arxiv.org/abs/2402.18485）：自称对 12 个基线「平均提升 36%+」——注意是**相对提升**；单个数据集自称 92.27% 收益。T4。
- FinMem（https://arxiv.org/abs/2311.13743，被引 400+）：在 HedgeAgents 论文的对比回测中被评为 47.67% ARR / 221.99% TR。
- HedgeAgents（https://arxiv.org/abs/2502.13165）：自称 3 年 ~70% 年化 / ~400% 总收益。T4，未找到任何外部复现。
- **证据方向**：均为作者自报小股票篮子回测，属「自称」。

## 二、独立第三方复现 / 统一重评

### 3. Reproducibility in the TradingAgents Framework
- **作者/机构/日期/URL**：Koviazin, Mudarisov, Polyachenko, State（University of Luxembourg）｜IC-AIF 2026（ACM）｜https://dl.acm.org/doi/10.1145/3800973.3801029（页面 403，数字经检索摘要核实）
- **证据档位**：独立复跑（T4 设定：单只 GOOGL × 3 个月）
- **设定/发现**：用 GPT-4o 与 Qwen3:30B 复跑 TradingAgents，交易 GOOGL 2025 年 5–7 月，变动 temperature/seed/sampling；发现 Qwen3 跨运行显著变异，**LLM 输出方差直接转化为收益方差，动摇原论文报告的可复现性**。引用该文的后续工作转述：GPT-4o 系 agent 在训练截止之后的时段评估时 Sharpe 缩水约 51–62%（此转述未核实原始表格）。
- **证据方向**：原 TradingAgents 结论不可稳定复现。

### 4. StockBench: Can LLM Agents Trade Stocks Profitably In Real-world Markets?
- **作者/日期/URL**：Yanxu Chen, Zijun Yao 等，Juanzi Li 团队（清华）｜v1 2025-10-02，v2 2026-03-02｜https://arxiv.org/abs/2510.02209
- **证据档位**：T3−（决策窗口晚于多数模型训练截止、防污染设计；但**未建模交易成本**、仅 4 个月）
- **设定**（已核实 HTML 全文）：13 个 SOTA LLM agent（GPT-5、O3、Claude-4-Sonnet、Kimi-K2、Qwen3-235B、DeepSeek-V3.1、GLM-4.5 等）；20 只 DJIA 高权重股；2025-03-03–06-30 共 82 个交易日；Limitations 明确承认无 slippage/成本，即真实市场下数字只会更差。
- **关键数字**：B&H = +0.4%（MDD −15.2%）；绝对收益最高 Qwen3-235B-Think +2.5%；风险调整最优 Kimi-K2 +1.9%（Sortino 0.0420）。注意一处**内部张力**：摘要称「多数模型难以跑赢 B&H」，但 Table 2 中被动基准排第 12/14——名义上多数 agent 略高于 B&H，只是领先幅度仅 1–2 个百分点且无显著性检验。
- **证据方向**：混合偏负——没有任何 agent 取得有意义的超额；扣掉成本后 1–2 pp 的领先大概率转负。

### 5. LLM Trading Agents Earn Beta, Not Alpha: A Look-Ahead-Free Benchmark
- **作者/日期/URL**：Mengxiao (Jackson) Wang｜2026-11-14｜https://arxiv.org/abs/2611.19530
- **证据档位**：T3+（目前最严格的防前视回测：新闻按发布分钟回放、逐次检查前视风险）
- **设定**（已核实 abs 页）：rta-bench-1，覆盖美股上涨/熊市/崩盘三种行情；91 次运行 × 6 模型 × 4 厂商；对照组为同日同板块随机选股。
- **关键数字**：**91 次运行中没有任何 alpha 达到统计显著**；市场+风格暴露解释收益的**中位数 78%**；同一模型换随机种子平均差 **5.2 个百分点**（单次收益无法区分运气与实力）；决策不优于同板块随机选股；消融：**去掉新闻输入收益不变**——agent 只是买「正面新闻多的股票」。
- **证据方向**：无可检测 alpha（对「多智能体框架产生真 alpha」的直接否定）。

### 6. The Alpha Illusion: Reported Alpha from LLM Trading Agents Should Not Be Treated as Deployment Evidence
- **作者/日期/URL**：Yuxuan Ye, …, Zenglin Xu 等｜2026-05-16｜https://arxiv.org/abs/2605.16895
- **证据档位**：方法论审计/立场论文（非新回测）
- **内容**（已核实 abs 页）：点名审计 **FinCon、FinMem、TradingAgents、FinAgent、QuantAgent、FLAG-Trader** 及 FinBen 等基准；提出 6 项结构性检验（时间完整性/现实摩擦/反事实稳健性/预测校准/数值执行/多智能体分解），结论：**现有公开证据无法把「稳健预测能力」与「时间污染」区分开**；给出最低报告协议 P1–P6，建议把 LLM 降级为可审计的信息接口，置于独立校准/风险/执行模块上游。摘要未给重评后 alpha 具体数值。
- **证据方向**：对全部自称 alpha 的系统性质疑。

### 7. LiveTradeBench: Seeking Real-World Alpha with Large Language Models
- **URL**：https://arxiv.org/abs/2511.03628（H. Yu 等，2025-11）
- **证据档位**：T2（50 天真实实时评估）
- **设定**（abs 页核实）：21 个 LLM，实时交易美股 + Polymarket，输出百分比配置。
- **关键数字**：搜索摘要称「等权 B&H 跑赢所有股票 agent（窗口内市场约 +7.5%）」——此数字**未在原文页面逐条核实**；abs 页可核实的结论是「LMArena 高分不等于交易强」「静态评估与真实能力存在差距」。
- **证据方向**：无可检测 alpha（T2 档）。

### 8. Agent Market Arena / Live Multi-Market Trading Arena for LLM Agents（少数正面线索）
- **URL**：https://arxiv.org/abs/2510.11695（Qian, Peng, …, Ananiadou 等，2025-10）
- **证据档位**：T2（实时，crypto+美股；4 框架 × 5 骨干：GPT-4o/4.1、Claude-3.5-haiku/sonnet-4、Gemini-2.0-flash）
- **核实情况**：abs 页只给出「框架架构影响 > 模型骨干」这一结论；早前检索摘要称「agent 在实时环境一致跑赢 B&H」——**摘要页无数字，该正面说法未核实**，且 arena 为框架作者自建。
- **证据方向**：待核实（唯一方向偏正的实时基准）。

## 三、其他基准（线索级，未抓原文）
- FinBen（NeurIPS 2024，https://arxiv.org/abs/2402.12659）：42 数据集/24 任务含股票预测与交易，未逐条核实结果。
- QuantBench（https://arxiv.org/abs/2504.18600）：全流程量化基准，平台性质。
- Quant-Arena（https://arxiv.org/abs/2610.30113）：A 股真实数据端到端 LLM agent 基准+公开排行榜，未核实结论。

## 综合判断

总体上，**独立证据一致削弱「LLM 交易智能体有可复现超额收益」**，支持「当前 LLM 投研/交易智能体无法靠预测走势获得统计显著收益」：迄今最严格的防前视统一重评（Beta-not-Alpha，91 次运行）没有任何显著 alpha，beta+风格暴露解释 78% 收益，去新闻消融无差异；两个实时基准（StockBench 的截至期后窗口、LiveTradeBench）显示没有 agent 取得有意义超额，最强者仅 +2.5% vs B&H +0.4%（4 个月、未扣成本）；同类可复现性研究（Luxembourg）证明 TradingAgents 的收益随 seed/温度剧烈漂移。**经不起检验的正面结果**主要是：TradingAgents 的 Sharpe 8.2 / CR 26.6%（3 股 × 3 个月、无成本、种子不稳定）；HedgeAgents 的 3 年 400%（无任何外部复现）；FinAgent 的「36%+」实为相对基线提升而非绝对收益。唯一方向偏正的实时结果（AMA arena）出自框架作者自建、摘要无数字，未获独立确认。需注意剩余不确定性：各重评窗口都很短（3–4 个月）、股票池 20 只上下、StockBench 未建模成本——而 1–2 pp 的名义领先扣成本后大概率转负，这反而强化而非削弱上述结论。

## 找到但未来得及核实的线索
- LiveTradeBench 的具体数字（B&H +7.5%、跑赢全部 21 个 agent 的名单与收益）
- AMA（2510.11695）「agent 实时跑赢 B&H」的具体收益表
- Luxembourg 论文中「Sharpe 缩水 51–62%」的原始出处表
- BlindTrade（隐藏股票名后仍 2× 跑赢 S&P 500，来自 alphasignal 摘要）
- arXiv:2611.22177 "LLM Trading Agents Around Earnings and Bad News"；arXiv:2608.27734 "What survives honest evaluation? Leakage-safe…"；arXiv:2609.33470 LiveOption（期权叠加下 agent 跑输 B&H）；EvolveTrade 2609.17632；SSRN 上 Claude/DeepSeek-R1/Gemini 每日信号实时基准
- FinMem/FinAgent/HedgeAgents 原文自报数字（本次仅经搜索摘要，未逐条读全文表）
