# Neo4j 知识图谱 Agent 维护工作流

> 用途：交给任何能访问本项目和 Neo4j 的 Agent，允许其在联网研究后直接新增、修改、去重或物理删除图谱内容。本文是操作契约，不是示例数据。

## 1. 开始前

必须读取根目录 `AGENTS.md`、`docs/知识图谱板块与个股扩展规范.md` 和本文。使用项目 Python，并从环境变量读取密码：

```powershell
$env:NEO4J_PASSWORD = '<本次会话密码>'
.venv\Scripts\python.exe -m py_compile <本次修改的.py>
```

默认连接 `bolt://127.0.0.1:7687`、用户 `neo4j`、数据库 `neo4j`。密码不得写入代码、文档、CSV 或日志。

## 2. 存储边界

Neo4j 是股票、板块、指标定义、Event、ImpactClaim、Source 和关系的唯一运行时主存储。`D:\database` 下 Parquet 是行情、成交量和产业指标时间序列主存储，Agent 只读查询，不逐日复制到 Neo4j。CSV/JSON 只用于用户要求的审计、迁移或导入包，不作为 API 运行依赖。

## 3. 联网取证

来源优先级：政府/监管/交易所/公司公告 > 官方统计 > 主流媒体正文 > 行业媒体正文 > 专家访谈。每条来源保留 `title`、`source_url`、`publisher`、`published_at`、正文或摘要、`content_hash`（SHA-256）、`raw_text_path`、`source_reliability`、`extraction_status`、`retrieved_at`。正文失败记 `retrieval_failed` 并保留 URL/原因；不得用搜索摘要或标题猜测生成事实。事后统计加 `temporal_status=retrospective_post_period`。

## 4. 图谱模型

节点稳定键是全局唯一的 `GraphNode.graph_id`。常用格式：`sector:ths:<name>`、`stock:<code>`、`event:<topic>:<hash>`、`impact:<event>:<target>`、`source:<kind>:<hash>`、`indicator:<domain>:<name>`。

允许关系：

```text
(:Stock)-[:MEMBER_OF]->(:Sector)
(:Sector)-[:CONTAINS]->(:Stock)
(:Event)-[:AFFECTS]->(:Stock|:Sector)
(:Event)-[:SUPPORTED_BY]->(:Source)
(:ImpactClaim)-[:ABOUT]->(:Stock|:Sector)
(:ImpactClaim)-[:SUPPORTED_BY]->(:Source)
(:ImpactClaim)-[:OPPOSED_BY]->(:Source)
(:Stock|:Sector)-[:EXPOSED_TO]->(:IndustryIndicator)
(:Event)-[:RELATED_TO]->(:Event)
(:ImpactClaim)-[:DERIVED_FROM]->(:Event)
(:UserAnnotation)-[:ANNOTATES]->(:GraphNode)
```

`UserAnnotation` 是知识图谱页面人工维护的节点级标记与笔记，稳定 ID 使用 `annotation:<uuid>`，至少保存 `label`、`note`、`target_id`、`created_at`、`updated_at`。它属于 Neo4j 语义数据，但默认从业务关系画布中排除，只通过专用注释接口维护。

**成分股来源（硬性约定）**：板块成分股以同花顺为准——只有 `temp\同花顺软件板块导出\同花顺软件板块成分股.csv` 或已落盘的同花顺成分快照能作为成分来源，写入 `(:Stock)-[:MEMBER_OF]->(:Sector)`（带 `snapshot_id`、`valid_from/valid_to`、`relation_status=observed`）。禁止用手工挑选股票或 Driver 规则层手动指定的少量股票代表板块成分股全集。`(:Sector)-[:CONTAINS]->(:Stock)` 只用于规则层标注重点映射，不代表成分股全集。

关系属性至少包括 `relationship_id`、`relation_status`（`observed/inferred/pending/demo`）、`fact_type`、`source_id_ref`、`relation_reason`；可选 `valid_from/valid_to`。`confidence` 可为空，AI 概率不是关系置信度。旧时间轴节点 `Stage`、`TimeWindow`、`PriceMovement` 不得新建。

Event 必须保留 `event_type`、`event_category`、`event_date/start_date/end_date/published_at`、`summary`、`canonical_event`、`source_event_ids`。图上名称使用 `driver_label`，同时设置 `title=driver_label`、`label_semantics=causal_driver_summary`；原新闻标题只放 `Source.title` 和 `title_variants`。ImpactClaim 使用 `claim_label`、`label_semantics=causal_claim_summary`，详细推理放 `mechanism_text`。

## 5. 增加和更新

先只读确认目标：

```cypher
MATCH (n:GraphNode {graph_id: $graph_id}) RETURN labels(n), properties(n);
```

写入使用参数化 Cypher 和 `MERGE`，禁止拼接用户输入：

```cypher
MERGE (e:GraphNode:Event {graph_id: $graph_id})
SET e += $properties
WITH e
MATCH (target:GraphNode {graph_id: $target_id})
MERGE (e)-[r:AFFECTS {relationship_id: $relationship_id}]->(target)
SET r += $relationship_properties;
```

不得用新摘要覆盖原始 URL、正文哈希或来源标题。新材料先按 URL/hash 去重；同一主题只保留一个 `canonical_event=true`，但保留所有 Source 证据和 `event_count/source_event_ids/title_variants`。不同政策、指标、公司公告或实质驱动不得仅按关键词合并。

## 6. 删除

删除前打印精确 ID、标签、关系数和关系类型：

```cypher
MATCH (n:GraphNode {graph_id: $graph_id}) OPTIONAL MATCH (n)-[r]-()
RETURN n.graph_id, labels(n), count(r), collect(type(r));
```

获得明确授权后才执行：

```cypher
MATCH (n:GraphNode {graph_id: $graph_id}) DETACH DELETE n;
```

批量删除只允许显式 `$ids` 列表。禁止无条件按标签清空、删除 Neo4j store/事务日志或删除 Parquet。批量事件合并先运行 `neo4j_local\consolidate_events_by_theme.py` 并审查输出。

## 7. 必做验证

```cypher
MATCH (n:GraphNode) WITH n.graph_id AS id,count(*) AS c WHERE id IS NOT NULL AND c>1 RETURN id,c;
MATCH ()-[r]->() WHERE NOT type(r) IN ['CONTAINS','AFFECTS','SUPPORTED_BY','ABOUT','OPPOSED_BY','EXPOSED_TO','RELATED_TO','DERIVED_FROM','ANNOTATES'] RETURN type(r),count(*);
MATCH (n)-[r]->(s:Sector {graph_id:$sector_id}) RETURN labels(n),type(r),count(*);
```

再调用 `GET http://127.0.0.1:8000/api/knowledge-graph?focus_id=<graph_id>&limit=300`，使用请求头 `X-Neo4j-Password`，确认中文、短标签、来源 URL/hash 和关系均可见。运行 `py_compile`、相关 focused tests、`git diff --check`，记录命令和结果。

## 8. 交接报告

报告必须包含：目标对象；节点/关系前后数量；真实事实、AI 推断、demo/approximate/pending 数量；新增/更新/删除的 `graph_id`；成功来源和失败重试 URL；验证命令及结果；剩余风险（来源不可访问、事后数据、成分股快照日期等）。

## 9. 数据质量审计清单（每次写入后必查）

如下检查覆盖写入后最常出现的 8 类问题，每次写入板块后必须逐项跑一遍：

### 9.1 字段标准化

| 字段 | 标准值 | 检查 Cypher |
|------|--------|------------|
| `Driver.driver_kind` | `policy`, `industry_demand`, `industry_supply`, `technology`, `geopolitical`, `macro`, `risk`, `sentiment`, `event`, `regulatory` | `MATCH (d:Driver) WHERE NOT d.driver_kind IN [<标准值>] RETURN DISTINCT d.driver_kind` |
| `Driver.direction_of_change` | `利多`, `利空`, `双向`, `中性` | `MATCH (d:Driver) WHERE NOT d.direction_of_change IN ['利多','利空','双向','中性',''] RETURN DISTINCT d.direction_of_change` |
| `Driver.evidence_level` | `mainstream_consensus`, `logical_derivation`, `moderate_evidence`, `limited_evidence` | `MATCH (d:Driver) WHERE NOT d.evidence_level IN [<标准值>,''] RETURN DISTINCT d.evidence_level` |
| `IMPACTS.direction` | `利多`, `利空`, `双向`, `中性` | `MATCH ()-[r:IMPACTS]->() WHERE NOT r.direction IN [<标准值>] RETURN DISTINCT r.direction` |
| `IMPACTS.magnitude` | `强`, `中`, `弱` | `MATCH ()-[r:IMPACTS]->() WHERE NOT r.magnitude IN ['强','中','弱'] RETURN DISTINCT r.magnitude` |
| `IMPACTS.lag` | `数日`, `数周`, `数月`, `数年` | `MATCH ()-[r:IMPACTS]->() WHERE NOT r.lag IN [<标准值>] RETURN DISTINCT r.lag` |

**经验**：LLM 生成的 JSON 往往携带非标准值（如 `driver_kind` 写 `industry` 而非 `industry_demand`、`direction` 写 `positive` 而非 `利多`）。`sector_writer.py` 已内置归一化函数，但共享池复用和手动写入可能绕过。审计时发现非标准值，直接在 Neo4j 中批量修正。

### 9.2 节点完整性

```cypher
// 空机制文本
MATCH (d:Driver) WHERE d.mechanism_text IS NULL OR d.mechanism_text = '' RETURN count(d)
// 空标签
MATCH (d:Driver) WHERE d.driver_label IS NULL OR d.driver_label = '' RETURN count(d)
// 空 graph_id
MATCH (d:Driver) WHERE d.graph_id IS NULL OR d.graph_id = '' RETURN count(d)
// 归结为 0 即正常
```

### 9.3 关系完整性

```cypher
// 缺失 relationship_id（前端依赖此字段）
MATCH ()-[r:IMPACTS]->() WHERE r.relationship_id IS NULL OR r.relationship_id = '' RETURN count(r)
// 归结为 0 即正常
```

### 9.4 孤立 Driver（无 IMPACTS 的 Driver）

```cypher
MATCH (d:Driver) WHERE NOT (d)-[:IMPACTS]->() RETURN count(d)
```

**经验**：非零时需排查三种情况：
1. 共享池 Driver（`shared_candidate:*`）→ 无对应板块，可忽略
2. 写入中断 → IMPACTS 未写入成功，需补写
3. 板块代码错误 → Driver 挂到了错误的 Sector，需删除并重挂

### 9.5 重复标签（同一板块内）

```cypher
// 精确重复
MATCH (d:Driver)-[:IMPACTS]->(s:Sector)
WITH s, d.driver_label AS label, count(d) AS cnt WHERE cnt > 1
RETURN s.code, s.name, label, cnt

// 近重复（标题包含关系）
MATCH (d1:Driver)-[:IMPACTS]->(s:Sector)<-[:IMPACTS]-(d2:Driver)
WHERE d1.graph_id < d2.graph_id AND d1.driver_label <> d2.driver_label
AND (d1.driver_label CONTAINS d2.driver_label OR d2.driver_label CONTAINS d1.driver_label)
RETURN s.code, d1.driver_label, d2.driver_label
```

**经验**：共享池复用 + 多次写入会导致同一 Driver 以略有不同的标签出现两次（如 `智能家居出海与全球化` vs `智能家居出海与全球化扩张（生态出海新范式）`）。去重时保留更具体/更新的标签，删除重复的 IMPACTS 关系。

### 9.6 板块代码校验

**经验**：写入前必须用 `MATCH (s:Sector) WHERE s.name CONTAINS '<板块名>' RETURN s.code, s.name` 确认板块代码，不得凭记忆猜测。886 开头的板块容易和 885 混淆（如钙钛矿电池是 `886006` 而非 `885761`，虚拟电厂是 `886004` 而非 `885877`）。

### 9.7 排除清单

以下 14 个 885 概念板块为金融/通道型，**不写入 Driver**：

| 代码 | 名称 | 排除原因 |
|------|------|----------|
| 885520 | 沪股通 | 通道型 |
| 885598 | 新股与次新股 | 次新/ST |
| 885623 | 参股保险 | 金融 |
| 885663 | 证金持股 | 金融 |
| 885694 | 深股通 | 通道型 |
| 885699 | ST板块 | ST |
| 885742 | 摘帽 | ST |
| 885814 | 信托概念 | 金融 |
| 885835 | 参股银行 | 金融 |
| 885900 | NMN概念 | 太薄 |
| 885905 | 注册制次新股 | 次新 |
| 885910 | 拼多多概念 | 太薄 |
| 885912 | 有机硅概念 | 太薄 |
| 885916 | 同花顺漂亮100 | 太薄 |

882 地域板块（33 个）也不写入 Driver，设计如此。

### 9.8 API 响应验证

写入完成后必须调用 API 验证：

```python
# 验证板块一跳展开
GET /api/knowledge-graph?focus_id=sector:ths:<code>_ths
# 确认 IMPACTS 关系出现在 relationships 中（不是全被 MEMBER_OF 挤占）
# 确认 Driver 节点中文标签、机制文本、方向/强度/滞后均可见
```

**经验**：早期版本 API 查询有 `LIMIT 300`，板块成分股多时 MEMBER_OF 占满 limit，IMPACTS 永远不返回。已修复为 `ORDER BY CASE type(relationship)` 让 IMPACTS 优先，且 focus_id 查询不再设 LIMIT。

## 10. sector_writer.py 注意事项

- 归一化函数（`normalize_direction`、`normalize_magnitude`、`normalize_lag`）在写入 Driver 和 IMPACTS 时均会调用，确保落盘值标准化
- 写入 Driver 时 `direction_of_change` 必须经过 `normalize_direction`
- 共享池 Driver（`existing` 集合中的 gid）只挂 IMPACTS 关系，不更新节点属性
- `except ValueError:` 而非裸 `except:`，避免吞掉非预期异常
- 写入后打印 `Driver=n DRIVES=r1 IMPACTS(该板块)=r2` 确认数量
