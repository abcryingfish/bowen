# 知识图谱节点中文展示名 (display_name) —— 字段约定与前端改造指令

> 背景: 前端节点文字此前直接渲染 `graph_id`(如 `driver:industry:gold_price`), 难读。
> 方案: 不新增中文ID、不改 graph_id(它仍是系统唯一键); 改为在后端补齐一个**给人看的干净中文名**
> 字段 `display_name`, 前端渲染时优先读它。

## 一、字段约定(后端已按此写入)
- **字段名(固定): `display_name`**(全小写下划线, 跨 Driver/Sector/Stock 等所有节点统一)
- 它与系统身份字段分工:
  - `graph_id`  → 唯一/程序用, **不改**(前端/查询/接口都继续用它做键)
  - `display_name` → **前端首选展示文字**(给人看)
  - 其他字段(`name`/`driver_label` 等) → 保留详情/tooltip 用, 前端不必依赖
- **回退规则**: 节点缺 `display_name` 时, 前端再回退到它现有的取名逻辑(`name`→`graph_id`)。保证老节点不裂。

## 二、已补齐 display_name 的黄金节点(2026-09-03)
**11 条 Driver**
| graph_id | display_name |
|---|---|
| driver:industry:gold_price | 黄金价格 |
| driver:macro:cb_gold_buying | 央行购金 |
| driver:macro:fed_rate_path | 美联储降息预期 |
| driver:macro:usd_index | 美元指数 |
| driver:macro:real_rate | 美国实际利率 |
| driver:macro:geopolitics | 地缘避险 |
| driver:macro:de_dollarization | 去美元化 |
| driver:industry:miner_profit_leverage | 矿企盈利弹性 |
| driver:industry:gold_etf_investment | 黄金ETF资金流 |
| driver:industry:gold_jewelry_demand | 金饰消费需求 |
| driver:industry:gold_supply | 黄金供给 |

**2 个 Sector**: `sector:ths:gold_concept`→黄金概念, `sector:ths:precious_metal`→贵金属
**10 只矿股 Stock**: 紫金矿业/山东黄金/中金黄金/赤峰黄金/山金国际/湖南黄金/招金黄金/西部黄金/四川黄金/盛达资源

## 三、给前端 agent 的标准指令(可直接整段复制)
> “知识图谱/板块图节点文字目前渲染的是 `graph_id`(如 `driver:industry:gold_price`)。
> 请把节点文字渲染逻辑改为: **优先使用每个节点的 `display_name` 字段**;
> 该字段缺失时再回退到现有逻辑。注意: `display_name` 仅用于展示, 不要用它做身份/唯一键,
> 程序内查询与关联仍用 `graph_id`。相关 Driver/Sector/Stock 节点的 `display_name` 已由后端补齐。”

## 四、给其他 agent 的补字段方法(若后续新增节点要补)
- 存字符串字段 `display_name` 即可。命名原则: 中文、关键词式、无括弧赘述、一看即懂该因素是“什么”。
  示例: “央行购金”“黄金ETF资金流”“美元指数”, 而非 “国际金价(LBMA/COMEX)”。
- 写入用 cypher: `MATCH (n {graph_id:$g}) SET n.display_name=$dn`。
- ⚠️ Neo4j 5.x 语法注意: 判断属性有无不要用 `EXISTS(n.prop)`(已废弃报错), 用 `n.prop IS NOT NULL`。
