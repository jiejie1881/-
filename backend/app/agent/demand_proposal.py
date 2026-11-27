"""Read-only glue for the Agent's "propose create delivery demand" tool.

The module resolves the store a user described in natural language, builds the
existing ``DeliveryDemandCreate`` DTO and produces the approval snapshot. It
never writes business data: the actual insert always goes through
``DeliveryDemandService.create`` inside the approved write executor.
"""
from __future__ import annotations

import hashlib
import json
from datetime import date
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.domain.enums import DeliveryPeriod, DeliveryPriority
from app.domain.exceptions import BusinessError, ConflictError, NotFoundError
from app.models.store import Store
from app.repositories.delivery_demand_repository import DeliveryDemandRepository
from app.schemas.delivery_demand import DeliveryDemandCreate

TOOL_NAME = "propose_create_delivery_demand"

PERIOD_LABELS = {DeliveryPeriod.MORNING: "上午", DeliveryPeriod.AFTERNOON: "下午"}
PRIORITY_LABELS = {
    DeliveryPriority.NORMAL: "普通",
    DeliveryPriority.HIGH: "高",
    DeliveryPriority.URGENT: "紧急",
}
REMARK_NOTICE = "系统未对特殊要求建模，确认后仍需人工安排；本操作仅记录该要求原文。"

_STORE_SUFFIXES = ("配送中心", "门店", "分店", "店")
_MIN_NAME_MATCH = 2


def _store_core(value: object) -> str:
    text = "".join(str(value).split())
    for suffix in _STORE_SUFFIXES:
        if text.endswith(suffix) and len(text) > len(suffix):
            return text[: -len(suffix)]
    return text


def _longest_common_substring(left: str, right: str) -> int:
    if not left or not right:
        return 0
    best = 0
    previous = [0] * (len(right) + 1)
    for char in left:
        current = [0] * (len(right) + 1)
        for index, other in enumerate(right, start=1):
            if char == other:
                current[index] = previous[index - 1] + 1
                if current[index] > best:
                    best = current[index]
        previous = current
    return best


def _select_store(session: Session, store_id: int | None, *, lock: bool) -> Store | None:
    query = select(Store).where(Store.id == store_id)
    if lock:
        query = query.with_for_update()
    return session.scalar(query.execution_options(populate_existing=True))


def resolve_store(
    session: Session,
    store_id: int | None,
    store_name: str | None,
    *,
    lock: bool = False,
) -> Store:
    """Resolve exactly one store, never guessing between plausible options."""
    if store_id is not None:
        store = _select_store(session, store_id, lock=lock)
        if store is None:
            raise NotFoundError("门店不存在，请确认门店名称或门店编号")
        return store
    name = (store_name or "").strip()
    if not name:
        raise BusinessError(
            "请提供配送门店名称或门店编号",
            status_code=400,
            code="AGENT_DEMAND_STORE_REQUIRED",
        )
    stores = session.scalars(
        select(Store).order_by(Store.id).execution_options(populate_existing=True)
    ).all()
    exact = [store for store in stores if store.name == name]
    if len(exact) == 1:
        return exact[0]
    core = _store_core(name)
    scored: list[tuple[int, Store]] = []
    for store in stores:
        score = _longest_common_substring(core, _store_core(store.name))
        if score >= _MIN_NAME_MATCH:
            scored.append((score, store))
    if not scored:
        raise BusinessError(
            f"未找到与“{name}”匹配的门店，请补充门店名称或门店编号",
            status_code=400,
            code="AGENT_DEMAND_STORE_NOT_FOUND",
        )
    best = max(score for score, _ in scored)
    candidates = [store for score, store in scored if score == best]
    if len(candidates) != 1:
        names = "、".join(sorted(store.name for store in candidates))
        raise BusinessError(
            f"“{name}”可能对应多个门店（{names}），请确认具体门店",
            status_code=400,
            code="AGENT_DEMAND_STORE_AMBIGUOUS",
        )
    return candidates[0]


def build_create_data(arguments: Any, store: Store) -> DeliveryDemandCreate:
    """Build the existing DTO; the model never supplies a store id by itself."""
    return DeliveryDemandCreate(
        date=arguments.date,
        store_id=store.id,
        period=arguments.period,
        quantity=arguments.quantity,
        priority=arguments.priority or DeliveryPriority.NORMAL,
    )


def approval_fingerprint(
    session: Session, arguments: dict[str, Any], store: Store, *, lock: bool
) -> str:
    """Bind consent to the resolved store identity and the approved arguments."""
    current = _select_store(session, store.id, lock=lock)
    if current is None:
        raise ConflictError("门店已不存在，请重新申请确认")
    payload = {
        "schema": 1,
        "tool": TOOL_NAME,
        "arguments": arguments,
        "store": {
            "id": current.id,
            "code": current.code,
            "name": current.name,
            "is_active": current.is_active,
        },
    }
    return hashlib.sha256(
        json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def build_preview(
    session: Session, arguments: dict[str, Any], *, lock: bool = False
) -> tuple[str, dict[str, Any], str, str]:
    """Return (summary, display_data, risk_level, risk_message) for approval."""
    from app.core.config import get_settings

    configured_origin = get_settings().dispatch_origin_name
    supplied_origin = arguments.get("origin")
    if supplied_origin and supplied_origin.strip() != configured_origin:
        raise BusinessError(
            f"起点与当前配送中心不一致。请核对起点：{configured_origin or '当前系统未配置名称'}",
            status_code=400,
            code="AGENT_DEMAND_ORIGIN_UNSUPPORTED",
        )
    store = resolve_store(
        session, arguments.get("store_id"), arguments.get("store_name"), lock=lock
    )
    if not store.is_active:
        raise ConflictError("不能为停用门店创建配送需求")
    raw_date = arguments["date"]
    demand_date = (
        date.fromisoformat(raw_date) if isinstance(raw_date, str) else raw_date
    )
    period = DeliveryPeriod(arguments["period"])
    existing = DeliveryDemandRepository(session).get_by_business_key(
        demand_date, store.id, period
    )
    if existing is not None:
        raise ConflictError("该门店当天同一时段已有配送需求")
    priority = DeliveryPriority(arguments.get("priority") or DeliveryPriority.NORMAL)
    remark = (arguments.get("remark") or "").strip()
    display: dict[str, Any] = {
        "发货仓库": configured_origin or "当前配送中心",
        "门店": f"{store.name}（#{store.id}）",
        "需求日期": demand_date.isoformat(),
        "配送时段": PERIOD_LABELS[period],
        "数量": f"{arguments['quantity']} kg",
        "优先级": PRIORITY_LABELS[priority],
        "备注/特殊要求": remark or "无",
        "业务提示": REMARK_NOTICE if remark else "无特殊要求",
        "approval_fingerprint": approval_fingerprint(session, arguments, store, lock=lock),
    }
    summary = (
        f"创建配送需求：{demand_date} {PERIOD_LABELS[period]} {store.name} "
        f"{arguments['quantity']}kg（{PRIORITY_LABELS[priority]}）"
    )
    return (
        summary,
        display,
        "MEDIUM",
        "确认后写入门店配送需求表并进入待派车状态；特殊要求不会自动保障，需人工安排。",
    )


def build_batch_preview(session, arguments, *, lock=False):
    items = arguments["demands"]
    # Resolve every store first, then acquire store locks in ascending order.
    resolved = [resolve_store(session, item.get("store_id"), item.get("store_name")) for item in items]
    keys = {(item["date"], store.id, item["period"]) for item, store in zip(items, resolved)}
    if len(keys) != len(items):
        raise ConflictError("同一批次内存在重复门店、日期和配送时段")
    previews = {}
    for index in sorted(range(len(items)), key=lambda i: resolved[i].id):
        previews[index] = build_preview(session, items[index], lock=lock)
    fingerprints = [previews[i][1]["approval_fingerprint"] for i in range(len(items))]
    return (
        f"批量创建 {len(items)} 条配送需求",
        {
            "需求明细": [
                f"{previews[i][1]['发货仓库']} → {previews[i][0]}"
                + (f"；备注：{items[i]['remark']}" if items[i].get("remark") else "")
                for i in range(len(items))
            ],
            "approval_fingerprint": hashlib.sha256("|".join(fingerprints).encode()).hexdigest(),
        },
        "MEDIUM",
        "确认后整批写入。任何一条校验失败，整批回滚。特殊配送要求需人工安排。",
    )
