# 物流系统 — 长期记忆运行说明（RUNBOOK）

## 1. 组件与依赖

| 组件 | 位置 | 说明 |
| --- | --- | --- |
| 记忆模型（5 表） | `backend/app/models/agent_memory.py` | `AgentMemory`（旧名 `AgentUserMemory` 别名）+ versions/audits/outbox/session_summaries |
| 迁移 | `backend/alembic/versions/20261108_30_agent_memory.py` | `down_revision=20261027_29`；重写了原草稿（草稿只建 `agent_user_memories` 且从未执行） |
| Service | `backend/app/services/agent_memory_service.py` | `save/update/list/list_memories/search/delete/archive/sync/sync_outbox/rebuild_index/stats/write_session_summary/version_history` |
| Chroma 适配层 | `backend/app/services/agent_memory_index.py` | `MemoryIndex`（与 chromadb.Collection 同名方法）+ `build_memory_index()` |
| Embedding | 复用 `backend/app/rag/embedding_client.py::OpenAICompatibleEmbeddingClient` | `BAAI/bge-m3`（1024 维，远程 openai-compatible） |
| API | `backend/app/api/v1/endpoints/agent_memory.py` | `/api/v1/agent/memories/*` |
| 既有依赖 | `chromadb>=1.0,<2.0`（`.venv-rag` 实测 1.5.9）、`langgraph-checkpoint-sqlite` | 无需新增三方包 |

## 2. 环境变量

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `agent_memory_enabled` | `False` | 默认关闭；关闭时端点 503「长期记忆未启用」 |
| `agent_memory_tenant_id` | `logistics` | 组织作用域（部署级） |
| `agent_memory_project_id` | `logistics-dispatch` | 项目作用域 = Chroma collection 前缀 |
| `agent_memory_vector_dir` | `agent_data/memory_chroma` | Chroma 持久化目录（与 RAG 的 `rag_data/chroma` **不同**） |
| `agent_memory_embedding_version` | `bge-m3-1024` | 写入向量 metadata；换模型必须换版本 |
| `agent_memory_embedding_dimension` | `1024` | 与 bge-m3 一致；与同名集合不一致将抛 `MemoryIndexMismatchError` |
| `RAG_EMBEDDING_*` | 见 `.env` | 生产复用 RAG 的 bge-m3 端点（`https://api.siliconflow.cn/v1`，**付费**） |

生产启用清单：`agent_memory_enabled=true` + 持久卷挂载 `agent_data/memory_chroma` + 确认 `RAG_EMBEDDING_API_KEY` 可用（否则 Embedding 调用失败，Outbox 会在退避后标记 FAILED）。

## 3. 部署步骤

```powershell
cd backend
..\.venv-rag\Scripts\python.exe -m alembic upgrade head     # -> 20261108_30
$env:agent_memory_enabled='true'
..\.venv-rag\Scripts\python.exe -m uvicorn app.main:app --host 0.0.0.0 --port 8000
```

或（容器内）设置同名环境变量后重启 backend 服务。**未修改** `docker-compose.yml`/`deploy/`。

## 4. 运维

| 场景 | 操作 |
| --- | --- |
| 一致性巡检 | `GET /api/v1/agent/memories/stats` → `consistent` / `outbox_pending` |
| 同步失败 | `POST /api/v1/agent/memories/sync`；仍失败查 `agent_memory_outbox.last_error`（表内最长 500 字符） |
| 换 Embedding 模型 | 改 `agent_memory_embedding_version`（如 `bge-m3-v2`）→ 新集合自动建立 → `POST /rebuild-index` 重新投影 |
| 用户删除 | `DELETE /{id}`（软删）或 `DELETE /{id}?hard=true`（彻底清除 + 审计 `HARD_DELETE`） |
| 归档 | `POST /{id}/archive`：保留行、移除向量 |

## 5. 本地验收

```powershell
# 一次性 MySQL（禁止用受保护的 3306 实例）
docker run -d --rm --name t1-logi-mysql-<rand> -e MYSQL_ROOT_PASSWORD=<rand> \
  -e MYSQL_DATABASE=logistics_memory_test -p 127.0.0.1:0:3306 mysql:8.4
# 取端口后：
$env:LOGISTICS_MEMORY_TEST_MYSQL_URL='mysql+pymysql://root:<pwd>@127.0.0.1:<port>/logistics_memory_test?charset=utf8mb4'
..\.venv-rag\Scripts\python.exe -m alembic upgrade head
..\.venv-rag\Scripts\python.exe -m pytest tests/test_agent_memory_core.py tests/test_agent_user_memory.py -q

# 跨进程重启恢复 + 迁移往返
..\.venv-rag\Scripts\python.exe scripts\run_memory_acceptance.py write
..\.venv-rag\Scripts\python.exe scripts\run_memory_acceptance.py search
..\.venv-rag\Scripts\python.exe scripts\run_memory_acceptance.py migration

docker rm -f t1-logi-mysql-<rand>
```

## 6. 故障排查

| 现象 | 原因 | 处理 |
| --- | --- | --- |
| 503「长期记忆未启用」 | `agent_memory_enabled=false` | 打开开关 |
| `MemoryIndexMismatchError` | 同名集合 `embedding_version` 与配置不符 | 改版本号或删除旧集合并 `rebuild-index` |
| 写入后检索为空 | Outbox 未排空 / Embedding 失败 | `POST /sync`；查 `last_error`（付费端点的 key/额度问题最常见） |
| `save()` 报 `TypeError` | 旧调用方传了新参数 | 已修：`save(..., source_ref=...)` 已支持 |
| 既有测试 `test_failed_embedding_is_retryable` 期望异常 | `sync()` 失败必须 re-raise（旧语义），不要改成吞异常 | 保持现状 |
| MySQL `DATETIME` 取整导致同步跳过 | `available_at` 微秒被四舍五入到秒 | 已修：统一 `replace(microsecond=0)` |
