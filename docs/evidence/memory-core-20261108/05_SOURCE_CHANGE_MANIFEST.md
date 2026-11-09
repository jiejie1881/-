# 物流系统 — 变更清单（实际改动文件）

- 仓库：`C:\Users\34655\Documents\ChatGPT\物流管理项目`（**不在会话工作区内**，跨目录只读审计 + 本项目内整改）
- 变更范围：仅"长期记忆基础设施"；**未修改** `docker-compose.yml` / `deploy/` / 前端 / 小程序 / 既有 Agent 图
- 未删除任何历史文件；未删除既有测试；未降低任何断言
- 重要背景：`backend/app/models/agent_memory.py`、`backend/app/services/agent_memory_service.py`、`backend/app/api/v1/endpoints/agent_memory.py`、`backend/tests/test_agent_user_memory.py` 在本轮之前是**未提交的工作区文件**（git untracked），本轮在其基础上重写/扩展，而非新增并行系统

## 1. 新增/重写文件

| 文件 | 行数 | 作用 |
| --- | --- | --- |
| `backend/app/models/agent_memory.py` | 168 | 5 张表：`AgentMemory`（旧名 `AgentUserMemory` 别名）、`AgentMemoryVersion`、`AgentMemoryAudit`、`AgentMemoryOutbox`、`AgentSessionSummary`；兼容只读属性 `content`/`embedding_id` |
| `backend/app/services/agent_memory_index.py` | 141 | Chroma 适配层：`MemoryIndex`（`count/upsert/delete/query/get/reset`）+ `build_memory_index()` + `MemoryIndexMismatchError` |
| `backend/app/services/agent_memory_service.py` | 777 | Memory Service：`save/update/list/list_memories/version_history/search/delete/archive/sync/sync_outbox/rebuild_index/stats/write_session_summary/owned/validate_content`（保留旧签名兼容） |
| `backend/app/api/v1/endpoints/agent_memory.py` | 173 | `/api/v1/agent/memories/*` 12 个端点（旧端点语义保持） |
| `backend/alembic/versions/20261108_30_agent_memory.py` | 164 | 迁移：建 5 表 + 索引/唯一约束；`down_revision=20261027_29`（原草稿只建 `agent_user_memories`，真实库从未执行，本轮按规范重写） |
| `backend/tests/test_agent_memory_core.py` | 317 | 13 项真实测试（真实 MySQL + 真实 Chroma 目录） |
| `backend/tests/test_agent_user_memory.py` | 117 | 既有 11 项测试（已适配 5 表与迁移往返） |
| `backend/scripts/run_memory_acceptance.py` | 147 | 三阶段独立进程验收：`write` / `search` / `migration` |
| `docs/evidence/memory-core-20261108/**` | — | 本组交付文档与 `logs/` |

## 2. 修改文件

| 文件 | 改动 | 原因 |
| --- | --- | --- |
| `backend/app/core/config.py` | +49 行：`agent_memory_tenant_id="logistics"`、`agent_memory_project_id="logistics-dispatch"`、`agent_memory_embedding_version="bge-m3-1024"`、`agent_memory_embedding_dimension=1024`（既有 `agent_memory_enabled=False`、`agent_memory_vector_dir` 保留） | 记忆运行参数与维度核验 |
| `backend/app/models/__init__.py` | 导出 5 个记忆模型（保留 `AgentUserMemory`） | 让 Alembic / 测试 `create_all` 能发现 |

> `backend/app/core/config.py` 在 `git diff` 中显示 +129 行，其中约 80 行属本轮之前的未提交改动（与本任务无关），本轮新增约 49 行。

## 3. 依赖

| 环境 | 状态 |
| --- | --- |
| `.venv-rag`（实际使用） | `chromadb 1.5.9`、`sqlalchemy`、`alembic`、`pymysql`、`pytest` 已可用，**无新增依赖** |
| `.venv`（项目自带） | **已损坏**：`pyvenv.cfg`/脚本指向不存在的 `D:\pythonkaifa\python.exe` → 本轮未使用，也未修复 |

## 4. 未改动的关键既有能力（避免重复开发）

- Agent 图与工作流：`backend/app/agent/{graph_workflow,task_workflow,dispatch_workflow}.py`（`AsyncSqliteSaver` 检查点保持原样）
- 会话表：`backend/app/models/agent_conversation.py`（`agent_conversations`/`agent_messages`）
- RAG：`backend/app/rag/**`（`ChromaVectorStore`、`OpenAICompatibleEmbeddingClient`、`logistics_knowledge` 集合一律未改）
- 认证：`backend/app/api/auth_dependencies.py`、`app/domain/enums.py`

## 5. 数据与运行产物

| 项 | 值 |
| --- | --- |
| 一次性 MySQL | 容器 `t1-logi-mysql-7c8443fe`，宿主端口 32769，库 `logistics_memory_test`（收尾已删除） |
| 迁移 head | `20261108_30`（30 个迁移全部执行成功） |
| 5 张表 | `agent_memories`/`agent_memory_versions`/`agent_memory_audits`/`agent_memory_outbox`/`agent_session_summaries` |
| 记忆 Chroma 目录 | `agent_data/memory_chroma`（配置默认）或验收临时目录，与 `rag_data/chroma` 分离 |
| 默认开关 | `agent_memory_enabled=false`（生产需显式开启） |

## 6. Git 落位情况（提交审计结论）

本仓库在收尾提交前，工作区已被一次范围很广的外部提交一并纳入：

| 项 | 值 |
| --- | --- |
| commit | `545d12e` `feat(logistics): integrate Agent V2.1, memory and business workflows` |
| 作者/时间 | `jiejie <3465566191@qq.com>` / `2026-11-09 10:32:54 +0800` |
| 已包含的记忆代码 | `backend/alembic/versions/20261108_30_agent_memory.py`（164 行）、`backend/app/api/v1/endpoints/agent_memory.py`（173）、`backend/app/models/agent_memory.py`（168）、`backend/app/services/agent_memory_index.py`（141）、`backend/app/services/agent_memory_service.py`（777）、`backend/tests/test_agent_memory_core.py`（317） |
| 同提交中的无关内容 | 大量 Agent V2.1 改动（`app/agent/**` 等）+ `frontend/src/views/agent/AgentMemoryView.vue`（非本任务产物） |

结论与处理：
1. 记忆**代码**与无关改动已在同一提交内混合，无法在不重写历史的前提下拆分 → 本任务**不改写历史、不 reset**。
2. 已对 HEAD 的实际内容重新执行迁移与 24 项记忆测试（`logs/logistics-head-verification.log`：`20261108_30 (head)`、24 passed）。
3. 本轮仅提交仍处于未跟踪状态的记忆相关产物：`docs/evidence/memory-core-20261108/` 与 `backend/scripts/run_memory_acceptance.py`。
4. 仓库中其余未跟踪条目（`backend/tools/`、`.github/`、`GITHUB_RELEASE_*.md` 等，共 300+ 项）保持原样，未做任何清理或删除。
