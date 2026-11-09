# 物流智能调度管理系统 — 长期记忆（Memory Core）架构审计报告

- 审计日期：2026-11-08
- 审计对象：`C:\Users\34655\Documents\ChatGPT\物流管理项目`（**不在本会话工作区内**，按"跨目录只读审计 + 项目内整改"处理，未假装同仓）
- 审计方式：只读源码 + 真实 MySQL（容器 `logistics-dispatch-mysql-1`）+ 真实 Chroma（`rag_data/chroma`）
- 未修改生产部署、未连接生产库、**未调用付费 Embedding 端点**（siliconflow bge-m3）

---

## 0. 结论摘要

| 维度 | 结论 | 说明 |
| --- | --- | --- |
| 现有长期记忆能力 | **PARTIAL（原型存在）** | `AgentUserMemory` 模型 + `AgentMemoryService` + `/agent/memories` API 已存在，但**没有迁移**、无版本/审计/Outbox/会话摘要 |
| Conversation / Message | **PASS（表已存在但空）** | `agent_conversations`(4 列) + `agent_messages`(5 列)，真实库 0 行 |
| LangGraph State | **PASS** | `graph_workflow.py` / `task_workflow.py` 使用 `AsyncSqliteSaver`（`agent_data/checkpoints.sqlite3`） |
| Checkpointer | **PARTIAL** | SQLite 单机文件，非跨实例；与长期记忆职责分离（本次不接管） |
| Chroma 向量库 | **PASS（已存在）** | `ChromaVectorStore`，集合 `logistics_knowledge`，实测 19 chunk / **dim=1024** / cosine |
| Embedding | **PASS（远程，未调用）** | `BAAI/bge-m3`（1024 维）经 `https://api.siliconflow.cn/v1`，**付费端点 → 本轮不调用** |
| RAG 知识集合 | **PASS（已隔离）** | 知识库 `logistics_knowledge` 与记忆 `logistics-dispatch__memory__<version>` 分离 |
| 用户身份与 RBAC | **PARTIAL** | JWT（`auth_dependencies.get_current_user`）+ 角色 `ADMIN/DISPATCHER/VIEWER/DRIVER`，无细粒度权限表 |
| 组织（tenant）隔离 | **NOT IMPLEMENTED** | 全仓无 tenant 字段；本次以 `agent_memory_tenant_id` 落地 |
| 数据库迁移体系 | **PARTIAL→PASS** | 29 个迁移、head `20261027_29`（文件头注"DRAFT"）；本次新增 `20261108_30`，真实库已 upgrade |
| 测试体系 | **PASS** | pytest（默认 SQLite 内存库）+ 本次真实 MySQL/Chroma 用例 24 项 |

**总体：PASS（基础设施，基于既有原型演进）**。关键取舍：**没有另建一套并行记忆系统**，而是把已存在的 `agent_user_memories` 原型演进为规范五表结构（保留 `AgentUserMemory` 别名与旧方法签名，向后兼容）。

---

## 1. 审计清单与实测证据

### 1.1 Conversation / Message

- `backend/app/models/agent_conversation.py`：
  - `AgentConversation` → `agent_conversations`：`id`、`user_id`（FK `users.id` CASCADE）、`title String(100)`、时间戳。
  - `AgentConversationMessage` → `agent_messages`：`id`、`conversation_id`（FK CASCADE）、`role Enum(AgentConversationMessageRole, native_enum=False)`、`content Text`、`created_at`。
- 真实库（容器内 MySQL）：两表均 **0 行** → 会话摘要能力尚无历史数据需迁移。

### 1.2 LangGraph State / Checkpointer

- `app/agent/graph_workflow.py:345,358`、`app/agent/task_workflow.py:462,529`：`AsyncSqliteSaver.from_conn_string(str(self.store.path))`，路径 `agent_checkpoint_path="agent_data/checkpoints.sqlite3"`（`app/core/config.py:43`）。
- `app/agent/dispatch_workflow.py` 注释明确："Request-local StateGraph. No write tools, checkpointer or business writes."
- **审计结论**：checkpoint 是会话工作内存（本地 SQLite），跨会话事实必须另存；本次长期记忆不写 checkpoint，避免两套状态纠缠。

### 1.3 Chroma（已存在，可直接复用）

- `app/rag/vector_store.py::ChromaVectorStore(persist_directory, collection_name)`：`chromadb.PersistentClient(path, settings=ChromaSettings(anonymized_telemetry=False))`，集合 metadata `{"hnsw:space": "cosine"}`；`rebuild()` 生成新集合名 `f"{name[:30]}_{uuid4().hex}"`（不删活索引）。
- 实测（真实磁盘 `rag_data/chroma/chroma.sqlite3`）：

```
collections ['logistics_knowledge']
logistics_knowledge count=19 metadata={'hnsw:space': 'cosine'}
  dim=1024  sample_meta={"document_name":"cargo_transport_rules","document_type":"cargo_rule","section":"货物分类与运输要求","chunk_index":0,"source":"..."}
```

→ **1024 维**与 `RAG_EMBEDDING_MODEL=BAAI/bge-m3` 声明一致（该索引由既有 RAG 流程真实生成）。

### 1.4 Embedding

| 场景 | 模型 | 维度 | 是否可复用于记忆 |
| --- | --- | --- | --- |
| 生产 RAG | `BAAI/bge-m3`（openai-compatible，siliconflow） | 1024 | 可，但**远程付费**：本轮不做真实调用验收 |
| 离线替身 | `DeterministicHashEmbedding`（`app/rag/evaluation.py:35`） | **192** | 仅测试；`knowledge_job_service.py:291` 有 192 断言，不能当记忆生产向量 |
| 本次记忆验收 | 确定性 8 维替身（`tests/test_agent_memory_core.py`） | 8 | 仅链路验证，配置里显式标注 |

**结论**：物流记忆默认 `agent_memory_embedding_version="bge-m3-1024"`、`agent_memory_embedding_dimension=1024`，与既有 RAG 向量同源；**回归验收用确定性替身**，真实 bge-m3 调用标记为 `NOT RUN（付费端点，按要求不调用）`。

### 1.5 RAG 知识集合 vs 记忆集合

| 集合 | 命名 | 元数据 |
| --- | --- | --- |
| 知识库 | `logistics_knowledge`（既有） | `source/document_name/document_type/section/chunk_index/access_scope/index_version` |
| 记忆 | `logistics-dispatch__memory__<embedding_version>`（本次） | `memory_id/tenant_id/user_id/project_id/memory_type/status/embedding_version/version` |

同名集合若 `embedding_version` 不一致，`build_memory_index()` 抛 `MemoryIndexMismatchError` → **禁止不同维度/模型版本混用**。

### 1.6 身份 / 组织 / RBAC

- `app/api/auth_dependencies.py::get_current_user`（JWT bearer）；`app/domain/enums.py::UserRole` = `ADMIN/DISPATCHER/VIEWER/DRIVER`；`app/api/v1/router.py` 全局 `Depends(enforce_rbac)`。
- **无 tenant/organization 字段**（全仓 grep=0）→ 记忆作用域 = `agent_memory_tenant_id`（默认 `logistics`）+ `user_id`（JWT）+ `agent_memory_project_id`（默认 `logistics-dispatch`）。

### 1.7 既有长期记忆原型（审计重点：避免重复开发）

| 位置 | 原型能力 | 缺口 |
| --- | --- | --- |
| `app/models/agent_memory.py` | `AgentUserMemory`（memory_id/user_id/memory_type/content/summary/embedding_id/importance/confidence/version/status/expires_at） | 无 tenant/project/memory_key/metadata；无版本/审计/发件箱/摘要表；**无迁移** |
| `app/services/agent_memory_service.py`（121 行） | `save/list/search/sync/delete/owned`，Chroma `where={"user_id": str}`，`version` 元数据比对 | 单表无历史；删除靠 `sync()` 扫描；无失败重试/幂等键/归档/硬删 |
| `app/api/v1/endpoints/agent_memory.py` | `GET/POST /agent/memories`、`/search`、`/sync`、`PUT/DELETE /{id}`，`confirmed: Literal[True]` | 无 `/stats`、`/rebuild-index`、`/session-summaries`、`/{id}/archive`、`hard` 删除 |
| `alembic/versions/20261108_30_agent_memory.py` | 曾生成过草稿迁移（只建 `agent_user_memories`） | 真实库 `alembic_version=20261027_29` 且**表不存在** → 草稿从未执行 |

**本次做法**：就地演进（重写迁移 30 为规范五表、`AgentMemory` + `AgentUserMemory` 别名、Service 扩展、API 扩展），不做第二套。

---

## 2. 数据库设计（与医疗端同构）

`agent_memories`（主表）、`agent_memory_versions`（版本快照）、`agent_memory_audits`（审计仅存 sha256）、`agent_memory_outbox`（MySQL→Chroma 队列）、`agent_session_summaries`（会话摘要）。

- 主表唯一键：`uq_agent_memories_idempotency(tenant_id, user_id, project_id, memory_type, memory_key)`
- 保留历史字段 `source_conversation_id`；兼容只读属性 `content → memory_value`、`embedding_id → memory_id`
- 真实库已执行：`alembic upgrade head` → head `20261108_30`，5 表 + 索引全部建立（30 个迁移全部成功）

---

## 3. 向量库与同步

- 权威：MySQL。派生：Chroma（沿用既有 `PersistentClient` 用法，`hnsw:space=cosine`）。
- 同步：Outbox（同医疗端）。`_enqueue` 写入 `available_at=utcnow().replace(microsecond=0)`（规避 MySQL `DATETIME(0)` 四舍五入），失败指数退避、`attempts` 上限、幂等重放。
- 兼容旧接口：`sync(user_id)` 保留"扫 PENDING/DELETED 行"的旧语义（既有 11 项旧测试依赖），失败时 **re-raise**（`test_failed_embedding_is_retryable` 依赖异常传播 + 行保持 PENDING）。
- 重建：`rebuild_index()` 清集合后按 MySQL 全量重放，返回 `consistent`。

---

## 4. 安全设计

| 要求 | 实现 |
| --- | --- |
| 不信任模型传 user_id | API `MemoryInput` `extra='forbid'`，`user_id` 只来自 `get_current_user` |
| 强制用户/租户隔离 | `_scope()` 三条件（tenant/user/project）+ Chroma `where={"user_id": str(int(...))}` + 召回后回 MySQL `owned()` 复核 |
| 敏感信息不入库 | `_SENSITIVE_PATTERN`：api key/password/secret/bearer/密码/密钥/口令/身份证/银行卡/信用卡/18 位身份证/手机号 |
| 删除同步清向量 | 软删→Outbox DELETE；硬删（`hard=true`）→先删向量再删行/版本/发件箱；归档→移向量留行 |
| 不静默降级 | `agent_memory_enabled=false` → 503 `长期记忆未启用`；索引版本不一致 → `MemoryIndexMismatchError` |

---

## 5. 验收实测

| 类别 | 用例 | 结果 |
| --- | --- | --- |
| MySQL CRUD + 版本 | `tests/test_agent_memory_core.py` | 13 项通过（真实 MySQL 8.4） |
| 既有原型兼容 | `tests/test_agent_user_memory.py` | 11 项通过（真实 Chroma，含迁移往返） |
| Chroma 写入召回 | 元数据完整性 + `search` | passed |
| 双写同步 | pending→done / 失败退避→恢复 | passed |
| 重启恢复 | `scripts/run_memory_acceptance.py write/search`（两个独立进程） | write pid 42712 → search pid 53320，召回 2 条，`consistent=true` |
| 用户/租户隔离 | 跨用户、跨租户检索为空；跨用户读取 404 | passed |
| 删除与索引清理 | 软删/硬删/归档 + 审计 `HARD_DELETE` | passed |
| 幂等 | 同 key 同值 `idempotent`；`rebuild_index` 一致 | passed |
| 迁移 | `alembic upgrade head` / `downgrade -1` 往返 | passed（5 表消失→回归） |

---

## 6. 遗留与风险

1. **真实 bge-m3 Embedding 未调用验收**（付费端点，按要求禁止）→ 物流的"真实语义召回"为 `NOT RUN`；链路用确定性替身验证，配置维度与既有 RAG 索引（实测 1024）对齐。
2. **tenant 为部署级常量**：多组织需改为请求上下文（表结构已预留）。
3. **RBAC 粒度较粗**：无 `ai:use` 类细粒度权限码，记忆端点仅要求登录；建议后续按 `UserRole` 收敛（如 `VIEWER` 只读）。
4. **既有迁移链含 DRAFT 注释**（`20261027_29_knowledge_governance.py` 首行"no real database migration authorized"）属历史遗留，本次未改动。
5. `tests/test_rag_fusion_replay.py` 为历史未提交草稿，导入不存在的 `replay` 模块 → 全量 pytest 收集失败（**与本次改动无关**，已在测试报告中标注并排除）。
6. **未修改生产部署**：`docker-compose.yml` 未改；记忆默认 `agent_memory_enabled=False`。
