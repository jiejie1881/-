"""长期记忆验收：跨进程重启恢复 + 真实 MySQL 迁移往返。

用法（每个阶段都是**独立进程**，用于验证持久化而非进程内缓存）：

    set DATABASE_URL=mysql+pymysql://root:***@127.0.0.1:PORT/logistics_memory_test
    python scripts/run_memory_acceptance.py write   --chroma-dir .tmp-memory-chroma
    python scripts/run_memory_acceptance.py search  --chroma-dir .tmp-memory-chroma
    python scripts/run_memory_acceptance.py migration

注意：``write`` 与 ``search`` 使用确定性测试向量（8 维），与生产 ``bge-m3``(1024 维)
处于不同 collection（集合名含 embedding_version），因此不会污染生产索引。
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

TENANT = 'tenant-acceptance'
PROJECT = 'logistics-dispatch'
VERSION = 'test-deterministic-8'


class DeterministicEmbedding:
    def embed_query(self, text: str) -> list[float]:
        buckets = [0.0] * 8
        for index, char in enumerate(str(text)):
            buckets[index % 8] += (ord(char) % 17) / 17.0
        norm = sum(value * value for value in buckets) ** 0.5 or 1.0
        return [value / norm for value in buckets]


def _service(chroma_dir: str):
    from app.infrastructure.database.session import SessionLocal
    from app.services.agent_memory_index import build_memory_index
    from app.services.agent_memory_service import AgentMemoryService

    index = build_memory_index(persist_dir=chroma_dir, project_id=PROJECT, embedding_version=VERSION)
    return AgentMemoryService(SessionLocal(), index, DeterministicEmbedding(),
                              tenant_id=TENANT, project_id=PROJECT, embedding_version=VERSION)


def cmd_write(chroma_dir: str) -> dict:
    service = _service(chroma_dir)
    first = service.save(7, '跨进程重启后仍可召回：固定周三保养车辆', memory_type='rule',
                         memory_key='acceptance.restart')
    second = service.save(7, '跨进程重启后仍可召回：优先市区早班', memory_type='preference',
                          memory_key='acceptance.shift')
    outbox = service.sync_outbox(limit=50)
    stats = service.stats(7)
    return {
        'phase': 'write',
        'memory_ids': [first.memory_id, second.memory_id],
        'outbox': outbox,
        'stats': stats,
        'chroma_dir': chroma_dir,
        'process': os.getpid(),
    }


def cmd_search(chroma_dir: str) -> dict:
    service = _service(chroma_dir)
    hits = service.search(7, '跨进程重启后仍可召回：固定周三保养车辆', top_k=3, threshold=0.0)
    stats = service.stats(7)
    return {
        'phase': 'search',
        'process': os.getpid(),
        'hits': [{'memory_id': hit['memory_id'], 'content': hit['content']} for hit in hits],
        'stats': stats,
        'ok': bool(hits) and stats['chroma_vectors'] >= 2,
    }


def _tables() -> set[str]:
    from sqlalchemy import create_engine, inspect

    engine = create_engine(os.environ['DATABASE_URL'], future=True)
    try:
        return set(inspect(engine).get_table_names())
    finally:
        engine.dispose()


MEMORY_TABLES = {'agent_memories', 'agent_memory_versions', 'agent_memory_audits',
                 'agent_memory_outbox', 'agent_session_summaries'}


def _alembic(*args: str) -> dict:
    completed = subprocess.run([sys.executable, '-m', 'alembic', *args], cwd=BACKEND,
                               capture_output=True, text=True, encoding='utf-8', errors='replace')
    tail = (completed.stdout + completed.stderr).strip().splitlines()[-3:]
    return {'args': list(args), 'exit_code': completed.returncode, 'tail': tail}


def cmd_migration() -> dict:
    before = _tables()
    downgrade = _alembic('downgrade', '-1')
    after_downgrade = _tables()
    upgrade = _alembic('upgrade', 'head')
    after_upgrade = _tables()

    from app.models.agent_memory import AgentMemory  # noqa: F401 - 触发表元数据注册
    from app.infrastructure.database.base import Base

    return {
        'phase': 'migration',
        'tables_before': sorted(MEMORY_TABLES & before),
        'downgrade': downgrade,
        'tables_after_downgrade': sorted(MEMORY_TABLES & after_downgrade),
        'upgrade': upgrade,
        'tables_after_upgrade': sorted(MEMORY_TABLES & after_upgrade),
        'ok': (MEMORY_TABLES <= before
               and not (MEMORY_TABLES & after_downgrade)
               and MEMORY_TABLES <= after_upgrade
               and downgrade['exit_code'] == 0 and upgrade['exit_code'] == 0),
        'mapped_tables': sorted(name for name in MEMORY_TABLES if name in Base.metadata.tables),
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('phase', choices=['write', 'search', 'migration'])
    parser.add_argument('--chroma-dir', default='agent_data/memory_chroma_acceptance')
    args = parser.parse_args(argv)

    if not os.environ.get('DATABASE_URL'):
        print(json.dumps({'ok': False, 'error': 'DATABASE_URL 未设置（需要一次性 MySQL）'}, ensure_ascii=False))
        return 2

    if args.phase == 'write':
        result = cmd_write(args.chroma_dir)
    elif args.phase == 'search':
        result = cmd_search(args.chroma_dir)
    else:
        result = cmd_migration()
    print(json.dumps(result, ensure_ascii=False, default=str, indent=2))
    return 0 if result.get('ok', True) else 1


if __name__ == '__main__':
    raise SystemExit(main())
