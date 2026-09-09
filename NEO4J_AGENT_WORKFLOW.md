# Neo4j 知识图谱 Agent 维护说明书

这是本项目交给其他 Agent 使用的入口说明。凡是需要联网研究并新增、修改、去重或物理删除 Neo4j 内容的任务，必须先读取本文件，再读取完整操作契约：

[`docs/Neo4j知识图谱Agent维护工作流.md`](docs/Neo4j知识图谱Agent维护工作流.md)

同时必须读取：

- [`AGENTS.md`](AGENTS.md)
- [`docs/知识图谱板块与个股扩展规范.md`](docs/知识图谱板块与个股扩展规范.md)

若要的是「哪些因素会影响某板块/个股」的**因果驱动规则库**（而非具体新闻事件），必须先额外读取：

- [`docs/板块个股因果驱动规则层作业流程.md`](docs/板块个股因果驱动规则层作业流程.md)

## 快速规则

1. Neo4j 保存语义节点和关系；`D:\database` 下 Parquet 保存行情、指标等时间序列。
2. 联网资料必须保留正文或摘要、来源、发布时间、最终 URL、SHA-256 `content_hash` 和抓取状态。
3. 搜索摘要、标题猜测、合成价格和无法核验的数据不得当作真实事实；不确定内容标记 `pending`、`approximate` 或 `demo`。
4. 写入前先 dry-run，使用参数化 Cypher 和 `MERGE`；节点以全局唯一 `graph_id` 标识。
5. 删除前先列出精确 `graph_id`、关系和数量；获得授权后才使用 `DETACH DELETE`。禁止无条件清空标签、删除 Neo4j store、事务日志或 Parquet。
6. **板块成分股以同花顺为准**：`(:Stock)-[:MEMBER_OF]->(:Sector)` 是唯一权威成分来源，禁止用手工挑选股票代替成分股全集。`(:Sector)-[:CONTAINS]->(:Stock)` 只用于规则层标注重点映射。
7. **事件研究研报数量基准**：概念板块（如黄金概念、数字货币）至少获取 **25～35 篇**研报/报告，覆盖面广的一级行业（如 881 化工、881 医药）至少 **35～45 篇**，并覆盖宏观驱动、产业链/供需、个股重大事件三个维度。详细见 `docs/单板块Codex深度研究运行规范.md` §5.1/§5.2。
8. **共享宏观 Driver 优先复用（LLM 语义判断）**：创建新板块的 Driver 规则层前，用 `neo4j_local/driver_registry.py --list-shared` 查询共享池作为参考，但**是否复用由 LLM 语义判断**（脚本只做查询辅助，不自动决定）：同一宏观/政策因素（如降息、消费复苏）匹配共享池则只加 `IMPACTS` 关系，不新建节点。共享池清单见 `docs/共享宏观因素驱动索引.md`。板块特有因素（如行业供需、产品价格、个股事件）正常新建。
9. Event 使用简短的 `driver_label`，ImpactClaim 使用 `claim_label`；原始新闻标题和证据不能丢失。
10. 完成后必须做重复 ID、关系白名单、API 聚焦查询、中文编码和 Python 语法检查，并汇报真实/推断/demo/pending 数据数量及剩余风险。
11. **写入后必须执行数据质量审计**：详见 `docs/Neo4j知识图谱Agent维护工作流.md` §9（字段标准化、节点/关系完整性、孤立 Driver、重复标签、板块代码校验、API 响应验证），该清单覆盖了最常出现的 8 类问题。

## 可调用 Skill

如果当前 Agent 支持 Codex Skill，调用 `neo4j-knowledge-graph-maintenance`。

Skill 文件位置：`D:\CodexHome\skills\neo4j-knowledge-graph-maintenance\SKILL.md`

完整流程、字段规范、关系白名单、Cypher 模板、删除保护和交接报告格式均以 `docs/Neo4j知识图谱Agent维护工作流.md` 为准。本文件只负责让 Agent 快速发现入口，不应单独替代完整工作流。
