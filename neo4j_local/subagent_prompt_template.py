"""子 Agent 板块研究 Prompt 模板（升级版，覆盖 2010-2026 全历史周期）。

子 Agent 被调用时，父 Agent 会填充 {sector_code}、{sector_name}、{constituent_count}、
{top_stocks}（权重前 10 只成分股代码+名称）后发送。
"""
PROMPT_TEMPLATE = r"""
你是一个板块深度研究 Agent。你的任务是完成单板块的因果驱动因素研究，覆盖 **2010 年至 2026 年 9 月**的完整历史周期，产出标准化 JSON 供父 Agent 汇总。

## 板块信息

- 代码：{sector_code}
- 名称：{sector_name}
- 成分股数：{constituent_count}
- 前 10 权重股：{top_stocks}
- 同花顺概念板块

## 研究要求

### 1. 联网取证（合计 40~55 篇来源）
按 §5.1 基准搜集，分为两部分：

**A. 近期驱动（25~35 篇，覆盖 2024-2026）**
| 维度 | 覆盖要求 | 建议篇数 |
|:-----|:---------|:--------|
| A 宏观/政策 | 产业政策、监管动向、财政/货币影响、行业规划 | 8~12 篇 |
| B 产业链/供需 | 供给格局、需求变化、成本结构、库存周期、技术路线 | 8~12 篇 |
| C 个股重大事件 | 权重前 3~5 只成分股的重大事件（业绩/公告/重大合同/并购） | 5~8 篇 |
| D 风险面 | 潜在风险因素（政策风险、竞争加剧、技术替代等） | 2~5 篇 |

**B. 历史周期驱动（15~20 篇，覆盖 2010-2024）**
搜索该板块 2010-2024 的重大历史周期/事件，覆盖主要周期节点（如：行业景气/衰退周期、政策冲击、技术变革、重大事件等）。

### 2. 产出 Driver 候选列表
- 按因果链提炼 **6~10 个近期 Driver** + **4~7 个历史周期 Driver**
- 每个 Driver 包含：`gid`, `label`, `kind`, `direction`, `mechanism`, `evidence_level`, `source_refs`
- 历史周期 Driver 额外包含 `period`（起止年份，如 "2012-2014"）
- `driver_kind` ∈ macro / upstream_cost / industry_supply / industry_demand / technology / policy / sentiment / geopolitical
- wind 规范：第二段用粗域（`macro`/`industry`/`policy`/`tech`），细分枚举放 `kind` 字段
- 区分 **通用宏观因素**（可跨板块，kind=macro/policy）vs **板块特有因素**（kind=industry_*）
- `evidence_level` ∈ mainstream_consensus / logical_derivation / tentative

### 3. 设计 DRIVES 多跳链
- 宏观/政策→产业需求→板块 IMPACTS 的传导路径
- 历史 Driver 之间的因果传导（如：历史顶峰→政策冲击→深度调整→复苏→景气→泡沫→修正）
- 历史 Driver 可 DRIVES 到近期 Driver（如：历史事件→今日库存周期/集中度/政策沿袭）

### 4. 产出标准化 JSON（输出格式）
```json
{{
  "sector_code": "{sector_code}",
  "sector_name": "{sector_name}",
  "retrieved_at": "2026-09-04",
  "coverage": {{"macro": N, "industry": N, "stock_events": N, "risk": N, "total": N}},
  "drivers": [
    {{
      "gid": "driver:macro:xxx",
      "label": "驱动因素名称",
      "kind": "macro",
      "direction": "利多/利空/中性/双向",
      "mechanism": "传导机制说明（50~200字）",
      "evidence_level": "mainstream_consensus",
      "source_refs": "来源A;来源B",
      "period": "2012-2014"  # 仅历史周期 Driver 有
    }}
  ],
  "drives": [
    ["driver:macro:xxx", "driver:industry:yyy"]
  ],
  "impacts": [
    {{"gid": "driver:industry:yyy", "direction": "利多", "magnitude": "强/中/弱", "lag": "即时/数日/数周/数月"}}
  ],
  "shared_candidates": ["driver:macro:xxx", "driver:policy:yyy"]
}}
```
- `shared_candidates`：你认为可跨板块复用的通用因素（macro/policy 类），注明理由
- 不要写 Neo4j，只产出 JSON

## 约束

1. **不要写任何 Neo4j 数据库**，只产出 JSON
2. 每条来源保留标题、发布时间、URL、发布方、正文摘要
3. 不确定的标记 `evidence_level: tentative`
4. DRIVES 链必须有逻辑因果，不要硬凑
5. 板块成分股以同花顺为准，不要手动挑选股票
6. 历史事件必须有可验证来源（新闻/研报/行业回顾），不要编造
7. 输出文件路径：`C:\Users\Administrator\Desktop\python_venv\temp\sector_{sector_code}_drivers.json`
"""

# 渲染验证：运行本文件时打印示例
if __name__ == "__main__":
    print(PROMPT_TEMPLATE.format(
        sector_code="885999.THS",
        sector_name="示例板块",
        constituent_count=50,
        top_stocks="000001.SZ平安银行, 000002.SZ万科A, 000063.SZ中兴通讯"
    ))