# 物流系统 — 长期记忆测试报告

- 日期：2026-11-08 / 2026-11-09
- 运行环境：Windows + PowerShell；物流项目 Python 环境 `C:\Users\34655\Documents\ChatGPT\物流管理项目\.venv-rag`（内置 `chromadb 1.5.9`）；项目自带 `.venv` **已损坏**（指向不存在的 `D:\pythonkaifa\python.exe`），未使用
- 数据库：**一次性 MySQL 8.4**（容器 `t1-logi-mysql-7c8443fe`，宿主端口 32769，库 `logistics_memory_test`）；单测默认用 SQLite 内存库（`tests/conftest.py:3`）
- 向量库：**真实 Chroma 1.5.9 持久化目录**（临时目录，非内存替身）
- Embedding：**确定性 8 维替身**（`tests/test_agent_memory_core.py::DeterministicEmbedding`）；生产配置为 `BAAI/bge-m3`（1024 维，远程 siliconflow）

---

## 1. 需求覆盖矩阵（8 类必需测试）

| # | 要求 | 用例（`tests/test_agent_memory_core.py` 等） | 结果 |
| --- | --- | --- | --- |
| 1 | MySQL CRUD | `test_write_get_list_update_versions` | PASS |
| 2 | Chroma 写入与召回 | `test_vector_metadata_and_recall` | PASS |
| 3 | MySQL↔Chroma 同步 | `test_outbox_pending_failed_and_recovered`（pending→投影、失败退避→恢复）、`test_deleted_row_is_not_projected` | PASS |
| 4 | 重启恢复 | `scripts/run_memory_acceptance.py write`（pid 42712）→ `search`（pid **53320**，独立进程）召回 2 条、`consistent=true` | PASS |
| 5 | 用户/租户隔离 | `test_user_isolation`、`test_tenant_and_project_isolation`（+ 既有 `test_agent_user_memory.py` 跨用户 404） | PASS |
| 6 | 删除与索引清理 | `test_soft_delete_then_hard_delete`、`test_archive_keeps_row_but_drops_vector` | PASS |
| 7 | 幂等 | `test_idempotent_write_and_rebuild` | PASS |
| 8 | 迁移 | `scripts/run_memory_acceptance.py migration`（`downgrade -1` → 5 表消失 → `upgrade head` → 回归）；既有 `test_memory_migration_roundtrip` | PASS |

附加：`test_audit_does_not_store_plaintext`（只存 `value_sha256`）、`test_embedding_version_isolation_rejected`（`MemoryIndexMismatchError`）、`test_session_summary_links_task_memory`、`test_sensitive_content_rejected`。

## 2. 执行结果

| 套件 | 命令 | 结果 | 日志 |
| --- | --- | --- | --- |
| 记忆核心（真实 MySQL 32769 + 真实 Chroma 目录） | `pytest tests/test_agent_memory_core.py tests/test_agent_user_memory.py -q` | **24 passed**（13 新 + 11 既有） | — |
| 记忆 + Agent 回归子集 | `pytest tests/test_agent_memory_core.py tests/test_agent_user_memory.py tests/test_agent_api.py tests/test_agent_conversations.py tests/test_agent_service.py tests/test_agent_reliability_mysql.py -q` | **80 passed / 7 skipped / 0 failed** | `logs/logistics-memory-regression.log` |
| 全量回归（SQLite 内存库） | `pytest -q --ignore=tests/test_rag_fusion_replay.py` | 1568 passed / 21 skipped / **30 failed / 51 errors**（全部为环境门禁用例，见 §4，与本任务无关） | `logs/logistics-pytest-full.log` |
| 迁移（真实 MySQL） | `alembic upgrade head` | 30 个迁移全部执行，head = **20261108_30** | — |
| 跨进程重启恢复 | `scripts/run_memory_acceptance.py write / search` | write pid 42712 → search pid 53320，`hits=2`，`consistent=true` | `logs/logistics-acceptance.log` |
| 迁移往返 | `scripts/run_memory_acceptance.py migration` | `tables_after_downgrade=[]` → `tables_after_upgrade` 5 表回归 | 同上 |
| **HEAD 状态复验**（提交后） | `alembic upgrade head` + `pytest tests/test_agent_memory_core.py tests/test_agent_user_memory.py -q`，`DATABASE_URL` 指向一次性 MySQL 32770 | `20261108_30 (head)`；**24 passed / 0 failed**，pytest_exit=0 | `logs/logistics-head-verification.log` |

> 复验动机：本轮提交前该仓库工作区已被一次范围很广的外部提交（`545d12e feat(logistics): integrate Agent V2.1, memory and business workflows`）一并纳入，
> 记忆相关文件在 HEAD 中的版本与本轮实测版本存在注释/用例命名差异（服务 777 行、测试 317 行）。
> 因此对 **HEAD 实际内容**重新执行了迁移与 24 项记忆测试，结论仍为全部通过（上表最后一行）。

## 3. 关键实测数据

既有 Chroma 知识库（真实磁盘，用于核验 Embedding 维度）：

```
collections=['logistics_knowledge']  count=19  metadata={'hnsw:space':'cosine'}  dim=1024
```

→ 与 `RAG_EMBEDDING_MODEL=BAAI/bge-m3`（1024 维）一致；记忆集合命名 `logistics-dispatch__memory__<embedding_version>`，与知识库物理隔离。

记忆集合元数据（测试内断言）：`purpose=agent_long_term_memory`、`project_id=logistics-dispatch`、`embedding_version=test-deterministic-8`、`hnsw:space=cosine`；每条记录含 `memory_id/tenant_id/user_id/project_id/memory_type/status/embedding_version/version`。

真实库表（一次性 MySQL）：`agent_memories`、`agent_memory_versions`、`agent_memory_audits`、`agent_memory_outbox`、`agent_session_summaries` + `alembic_version=20261108_30`。

## 4. 全量回归中的 30 failed / 51 errors（**预先存在，环境门禁**）

| 文件 | 数量 | 原因（实测） |
| --- | --- | --- |
| `tests/test_rag_batch2_pointer.py` / `_ranking.py` / `_safety.py` | 51 errors | `fixture 'batch2_guard_attestation' not found` —— 该夹具未随仓库提供，用例需专用 attestation 环境 |
| `tests/test_budget_ledger_forensics.py` | 24 failed | `KeyError: 'R0_EVIDENCE_ROOT'`（用例要求先设置取证证据根目录） |
| `tests/test_ls8_answer_contract.py` / `test_ls9_semantic_contract.py` | 5 failed | `ValueError: Answer contract is restricted to isolated test evidence checkpoints`（仅在隔离证据检查点环境中允许） |
| `tests/test_agent_task3_browser.py` | 1 failed | `StopIteration`：用例要求 `tmp_path` 目录名以 `browser-live` 开头（需专用运行器） |
| `tests/test_rag_fusion_replay.py` | 收集失败（被排除） | 该文件为**未提交草稿**，`from replay.frozen_replay import ...` 模块不存在 |

以上均与长期记忆改动无关（不导入 `agent_memory*`），且失败信息表明需要特定环境/夹具；
本轮**未修改这些用例、未放宽断言、未把它们计为 PASS**。

## 5. 未运行 / 不计入 PASS 的项

| 项 | 状态 | 原因 |
| --- | --- | --- |
| 真实 `BAAI/bge-m3` Embedding 调用验收 | **NOT RUN** | 远程付费端点（`https://api.siliconflow.cn/v1`），按要求不调用付费模型；维度 1024 通过既有 Chroma 索引实测核验 |
| 生产 MySQL / 生产 Chroma 目录 | **NOT RUN（禁止）** | 只用一次性 MySQL + 临时目录 |
| 物流 `.venv` | **BLOCKED（环境损坏）** | 指向不存在的 `D:\pythonkaifa\python.exe`，改用 `.venv-rag` |
| 自动记忆提取/检索策略 | **NOT IMPLEMENTED（任务明确排除）** | 仅提供显式 API 与会话摘要联动 |

## 6. 结论

物流端长期记忆基础设施（就地演进既有原型）**8 类必需测试全部真实执行并通过**；
真实 MySQL 迁移（30 个迁移、head `20261108_30`）、真实 Chroma 持久化、跨进程重启恢复、迁移往返均已验证。
真实语义模型的端到端验收因"付费端点"约束为 **NOT RUN**，已在结论中标注为 PARTIAL 的组成部分。
