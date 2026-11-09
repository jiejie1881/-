# 物流系统 — 长期记忆 API 文档（`/api/v1/agent/memories`）

- 服务位置：`backend/app/api/v1/endpoints/agent_memory.py`（路由前缀 `/agent/memories`，经 `app/api/v1/router.py` 挂到 `/api/v1`）
- 鉴权：JWT Bearer（`CurrentUser` = `get_current_user`），全局 `enforce_rbac` 生效
- **身份来源**：`user_id` 只取当前登录用户；请求体 `MemoryInput` 为 `extra='forbid'` → 携带 `user_id/tenant_id` 返回 `422`
- 作用域：`tenant_id = agent_memory_tenant_id`（默认 `logistics`）、`project_id = agent_memory_project_id`（默认 `logistics-dispatch`）
- 未启用：`agent_memory_enabled=false` → 所有端点 `503`「长期记忆未启用」
- 该模块**就地演进自既有原型**：旧端点（`GET/POST /agent/memories`、`/search`、`/sync`、`PUT/DELETE /{id}`）语义保持兼容

---

## 1. 写入

`POST /api/v1/agent/memories`（兼容旧契约：必须显式 `confirmed: true`）

```json
{
  "content": "夜间调度优先分配给 A 车队",
  "memory_type": "preference",
  "memory_key": "dispatch.night_fleet",
  "importance": 0.7,
  "confirmed": true,
  "source": "user_explicit",
  "confidence": 1.0,
  "metadata": {"channel": "web"},
  "expires_at": null
}
```

| 字段 | 必填 | 说明 |
| --- | --- | --- |
| `content` | 是 | 1–2000 字符；命中密钥/身份/手机号规则 → `ValueError("请勿保存敏感信息")` |
| `memory_type` | 否 | `preference/habit/rule/decision/project/task/context/profile/task_summary`，默认 `preference` |
| `memory_key` | 否 | ≤191，同 `(tenant,user,project,type,key)` 幂等 |
| `importance`/`confidence` | 否 | 0–1 |
| `confirmed` | 是 | 必须为 `true`（防止误写入） |
| `source_conversation_id` / `source` / `source_ref` / `metadata` / `expires_at` | 否 | 来源追溯与过期 |

返回：`{"memory_id","status":"ACTIVE","content","version",...}`（`idempotent` 时返回既有行）

## 2. 列表 / 检索 / 统计

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/agent/memories?limit=100` | 排除 `DELETED`，按 `updated_at` 倒序 |
| GET | `/agent/memories/search?q=<文本>&top_k=5&threshold=0.6` | Chroma 语义检索 → 回 MySQL 复核（版本号、状态、过期）→ `{"memory_id","content","memory_type","score","importance","version"}` |
| GET | `/agent/memories/stats` | `{tenant_id, project_id, embedding_version, mysql_active_memories, chroma_vectors, outbox_pending, consistent}` |

## 3. 同步与重建

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| POST | `/agent/memories/sync` | 排空 Outbox（兼容旧 `sync()` 语义：扫该用户 PENDING/DELETED 行） |
| POST | `/agent/memories/rebuild-index` | 清空记忆集合 + 按 MySQL 全量重放 → `{mysql_active_memories, chroma_vectors, consistent}` |

## 4. 会话摘要

`POST /api/v1/agent/memories/session-summaries`

```json
{"session_id": "conv-1024", "summary": "确认 11/09 凌晨 3 点夜班车次调整", "message_count": 6, "link_memory": true}
```

`link_memory=true` 时联动写 `memory_type=task_summary`、`memory_key=session:<session_id>` 的记忆（幂等 upsert）。

## 5. 单条操作

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/agent/memories/{memory_id}` | 详情 |
| GET | `/agent/memories/{memory_id}/versions` | 版本历史（可按 `limit`） |
| PUT | `/agent/memories/{memory_id}` | 更新（内容变更 → `version+1` + 版本快照 + 审计 + Outbox UPSERT） |
| POST | `/agent/memories/{memory_id}/archive` | 归档：`status=ARCHIVED`，保留内容、**删除向量** |
| DELETE | `/agent/memories/{memory_id}?hard=false` | 默认软删（墓碑 + Outbox DELETE）；`hard=true` → 先删向量，再删行/版本/发件箱，审计 `HARD_DELETE`，返回 `{"status":"PURGED"}` |

跨用户访问一律 `404`（`NotFoundError("记忆不存在")`），不泄露存在性。

## 6. 错误语义

| 情况 | 结果 |
| --- | --- |
| 未启用 | 503「长期记忆未启用」 |
| 内容过期/缺失 | 422（Pydantic） |
| 敏感内容 | 400「请勿保存敏感信息」 |
| 非本人记忆 | 404 |
| 索引版本冲突 | 启动/装配期 `MemoryIndexMismatchError`（同名集合 `embedding_version` 不一致） |
