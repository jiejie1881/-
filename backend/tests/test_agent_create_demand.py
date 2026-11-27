"""Agent may only create a delivery demand through the existing HITL path."""
from __future__ import annotations

import asyncio
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from unittest import mock

import pytest
from pydantic import ValidationError
from sqlalchemy import func, select

from app.agent.demand_proposal import REMARK_NOTICE, build_preview, resolve_store
from app.agent.exceptions import (
    AgentModelResponseError,
    AgentToolNotFoundError,
)
from app.agent.schemas.tool import ProposeCreateDeliveryDemandArgs
from app.agent.task_plan import Intent, TaskPlan, route_intent, validate_plan
from app.agent.tool_execution import AgentToolContext, AgentToolExecutorRegistry
from app.agent.tool_registry import AgentToolRegistry
from app.agent.write_tools import ProposeCreateDeliveryDemandTool, build_write_tool_executors
from app.core.config import get_settings
from app.domain.enums import (
    AgentPendingActionStatus,
    DeliveryDemandStatus,
    DeliveryPeriod,
    DeliveryPriority,
    UserRole,
)
from app.domain.exceptions import AgentPendingActionError, BusinessError, PermissionDeniedError
from app.domain.permissions import Permission
from app.models.agent_pending_action import AgentPendingAction
from app.models.audit_log import AuditLog
from app.models.delivery_demand import DeliveryDemand
from app.models.store import Store
from app.models.user import User
from app.services.agent_pending_action_service import AgentPendingActionService
from app.services.audit_log_service import AuditLogService
from app.services.auth_service import AuthService
from app.services.delivery_demand_service import DeliveryDemandService
from app.services.dispatch_plan_service import DispatchPlanService

TOOL = "propose_create_delivery_demand"
DEMAND_DATE = date(2026, 12, 24)
CREATE_QUERY = "帮我创建一条配送需求，配送到长沙梅溪湖门店，需要配送20箱，上午10点前送达，高优先级"


@pytest.fixture(autouse=True)
def _writes_enabled(monkeypatch):
    monkeypatch.setattr(get_settings(), "agent_write_tools_enabled", True)


@pytest.fixture
def store(session):
    row = Store(code="ST-T-001", name="梅溪湖中央店")
    session.add(row)
    session.commit()
    session.refresh(row)
    return row


def build_service(session):
    registry = AgentToolRegistry()
    executors = AgentToolExecutorRegistry(
        build_write_tool_executors(DispatchPlanService(session)), registry
    )
    return AgentPendingActionService(session, executors, 15), registry


def current_admin(session) -> User:
    return session.scalar(select(User).where(User.username == "test-admin"))


def demand_values(store, **overrides):
    values = {
        "date": DEMAND_DATE.isoformat(),
        "period": "MORNING",
        "quantity": "20",
        "store_name": store.name,
        "priority": "HIGH",
        "remark": "上午10点前送达",
    }
    values.update(overrides)
    return values


def demand_count(session) -> int:
    return session.scalar(select(func.count()).select_from(DeliveryDemand))


def new_action(client, session, store, **overrides):
    service, registry = build_service(session)
    conversation = client.post("/api/v1/agent/conversations").json()
    arguments = ProposeCreateDeliveryDemandArgs.model_validate(
        demand_values(store, **overrides)
    )
    action = service.create(
        registry.get(TOOL),
        arguments,
        AgentToolContext(current_user=current_admin(session), conversation_id=conversation["id"]),
    )
    session.commit()
    return service, conversation, action


# ---------------------------------------------------------------- registration


def test_tool_is_registered_with_real_function_calling_schema():
    definition = AgentToolRegistry().get(TOOL)
    assert definition.read_only is False
    assert definition.requires_confirmation is True
    assert definition.required_permission is Permission.OPERATIONS_WRITE
    schema = definition.to_openai_tool()["function"]
    assert schema["name"] == TOOL
    required = set(schema["parameters"]["required"])
    assert {"date", "period", "quantity"} <= required
    assert "store_name" in schema["parameters"]["properties"]


def test_tool_is_invisible_when_write_switch_is_off(monkeypatch):
    monkeypatch.setattr(get_settings(), "agent_write_tools_enabled", False)
    registry = AgentToolRegistry()
    assert TOOL not in [item.name for item in registry.list_definitions()]
    with pytest.raises(AgentToolNotFoundError):
        registry.get(TOOL)


def test_create_intent_reaches_its_own_tool_catalogue():
    for text in (CREATE_QUERY, "新增一条明天的配送需求", "录入一条配送需求"):
        intent, _, allowed = route_intent(text)
        assert intent is Intent.CREATE_DEMAND
        assert TOOL in allowed
    names = [
        item.name
        for item in AgentToolRegistry().list_definitions()
        if item.name in route_intent(CREATE_QUERY)[2]
    ]
    assert TOOL in names


def test_plain_demand_query_stays_read_only():
    intent, _, allowed = route_intent("查看今天的配送需求")
    assert intent is Intent.DEMANDS
    assert TOOL not in allowed


def test_plan_cannot_use_create_tool_under_another_intent():
    plan = TaskPlan.model_validate(
        {"steps": [{"id": "s1", "tool": TOOL, "arguments": {}}]}
    )
    with pytest.raises(AgentModelResponseError):
        validate_plan(
            plan, AgentToolRegistry(), current_admin_stub(), {"list_delivery_demands"}, 5
        )


def current_admin_stub():
    return mock.Mock(is_active=True, role=UserRole.ADMIN)


# ------------------------------------------------------------ argument schema


@pytest.mark.parametrize("missing", ["date", "period", "quantity", "store_name"])
def test_missing_required_input_is_rejected(store, missing):
    values = demand_values(store)
    values.pop(missing)
    with pytest.raises(ValidationError):
        ProposeCreateDeliveryDemandArgs.model_validate(values)


def test_store_reference_must_be_exactly_one(store):
    both = demand_values(store, store_id=store.id)
    with pytest.raises(ValidationError):
        ProposeCreateDeliveryDemandArgs.model_validate(both)
    values = demand_values(store)
    values.pop("store_name")
    with pytest.raises(ValidationError):
        ProposeCreateDeliveryDemandArgs.model_validate(values)


@pytest.mark.parametrize(
    "overrides",
    [
        {"quantity": "0"},
        {"quantity": "-5"},
        {"date": "明天"},
        {"period": "EVENING"},
        {"priority": "TOP"},
        {"cargo_category_id": 3},
        {"requires_temperature_control": True},
        {"min_temperature": "2"},
    ],
)
def test_invalid_or_retired_fields_are_rejected(store, overrides):
    with pytest.raises(ValidationError):
        ProposeCreateDeliveryDemandArgs.model_validate(demand_values(store, **overrides))


# ----------------------------------------------------------- store resolution


def test_store_name_is_resolved_by_the_backend(session, store):
    assert resolve_store(session, None, "长沙梅溪湖门店").id == store.id
    assert resolve_store(session, store.id, None).id == store.id


def test_unknown_store_is_refused(session, store):
    with pytest.raises(BusinessError):
        resolve_store(session, None, "不存在的地方")


def test_ambiguous_store_requires_clarification(session, store):
    session.add(Store(code="ST-T-002", name="梅溪湖东店"))
    session.commit()
    with pytest.raises(BusinessError) as captured:
        resolve_store(session, None, "梅溪湖")
    assert "多个门店" in captured.value.message


def test_inactive_store_is_refused(session, store):
    store.is_active = False
    session.commit()
    arguments = ProposeCreateDeliveryDemandArgs.model_validate(
        demand_values(store, store_name=None, store_id=store.id)
    ).model_dump(mode="json")
    with pytest.raises(BusinessError) as captured:
        build_preview(session, arguments)
    assert "停用" in captured.value.message


# ------------------------------------------------------------------ preview


def test_preview_shows_resolved_store_and_honest_remark_notice(session, store):
    arguments = ProposeCreateDeliveryDemandArgs.model_validate(
        demand_values(store)
    ).model_dump(mode="json")
    summary, display, risk_level, risk_message = build_preview(session, arguments)
    assert store.name in summary
    assert display["门店"].startswith(store.name)
    assert display["备注/特殊要求"] == "上午10点前送达"
    assert display["业务提示"] == REMARK_NOTICE
    assert len(display["approval_fingerprint"]) == 64
    assert risk_level == "MEDIUM"
    assert "人工" in risk_message


def test_duplicate_business_key_is_refused_before_approval(client, session, store):
    session.add(
        DeliveryDemand(
            date=DEMAND_DATE,
            store_id=store.id,
            period=DeliveryPeriod.MORNING,
            quantity=Decimal("5"),
            priority=DeliveryPriority.NORMAL,
            status=DeliveryDemandStatus.PENDING,
        )
    )
    session.commit()
    with pytest.raises(AgentPendingActionError) as captured:
        new_action(client, session, store)
    assert "已有配送需求" in captured.value.message
    assert session.scalar(select(func.count()).select_from(AgentPendingAction)) == 0


# -------------------------------------------------------------- HITL creation


def test_pending_action_only_previews_and_writes_nothing(client, session, store):
    _, _, action = new_action(client, session, store)
    assert action.status is AgentPendingActionStatus.PENDING
    assert action.tool_name == TOOL
    assert demand_count(session) == 0


def test_confirmation_creates_real_demand_with_audit(client, session, store):
    service, conversation, action = new_action(client, session, store)
    assert demand_count(session) == 0
    _, result = asyncio.run(service.confirm(conversation["id"], action.id, current_admin(session)))
    data = result.data
    assert data["status"] == "created"
    assert data["remark_handled_manually"] is True
    demand = session.get(DeliveryDemand, data["delivery_demand_id"])
    assert demand is not None
    assert (demand.date, demand.store_id, demand.period) == (
        DEMAND_DATE,
        store.id,
        DeliveryPeriod.MORNING,
    )
    assert demand.quantity == Decimal("20")
    assert demand.priority is DeliveryPriority.HIGH
    assert demand.status is DeliveryDemandStatus.PENDING
    audit = session.scalar(
        select(AuditLog).where(
            AuditLog.action == "DELIVERY_DEMAND_CREATED", AuditLog.object_id == demand.id
        )
    )
    assert audit is not None
    assert audit.changes["source"] == "agent"
    assert audit.changes["tool_name"] == TOOL
    assert audit.changes["pending_action_id"] == action.id
    assert audit.changes["remark"] == "上午10点前送达"
    assert audit.changes["after"]["store_id"] == store.id
    session.refresh(action)
    assert action.status is AgentPendingActionStatus.EXECUTED


def test_http_confirmation_creates_demand(client, session, store):
    _, conversation, action = new_action(client, session, store)
    response = client.post(
        f"/api/v1/agent/conversations/{conversation['id']}/pending-actions/{action.id}/confirm"
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["action"]["status"] == "EXECUTED"
    demand = session.get(DeliveryDemand, body["result"]["delivery_demand_id"])
    assert demand is not None and demand.store_id == store.id
    assert demand_count(session) == 1


def test_rejected_approval_creates_nothing(client, session, store):
    service, conversation, action = new_action(client, session, store)
    service.cancel(conversation["id"], action.id, current_admin(session))
    session.refresh(action)
    assert action.status is AgentPendingActionStatus.CANCELLED
    assert demand_count(session) == 0
    with pytest.raises(AgentPendingActionError):
        asyncio.run(service.confirm(conversation["id"], action.id, current_admin(session)))
    assert demand_count(session) == 0


def test_repeated_confirmation_does_not_duplicate(client, session, store):
    service, conversation, action = new_action(client, session, store)
    asyncio.run(service.confirm(conversation["id"], action.id, current_admin(session)))
    with pytest.raises(AgentPendingActionError) as captured:
        asyncio.run(service.confirm(conversation["id"], action.id, current_admin(session)))
    assert captured.value.code == "AGENT_ACTION_ALREADY_EXECUTED"
    assert demand_count(session) == 1


def test_expired_approval_never_creates(client, session, store):
    service, conversation, action = new_action(client, session, store)
    action.expires_at = datetime.now(UTC) - timedelta(seconds=1)
    session.commit()
    with pytest.raises(AgentPendingActionError) as captured:
        asyncio.run(service.confirm(conversation["id"], action.id, current_admin(session)))
    assert captured.value.code == "AGENT_ACTION_EXPIRED"
    assert demand_count(session) == 0


def test_client_cannot_rewrite_approved_arguments(client, session, store):
    service, conversation, action = new_action(client, session, store)
    action.arguments = {**action.arguments, "quantity": "999"}
    session.commit()
    with pytest.raises(AgentPendingActionError) as captured:
        asyncio.run(service.confirm(conversation["id"], action.id, current_admin(session)))
    assert captured.value.code == "AGENT_ACTION_SNAPSHOT_CHANGED"
    assert demand_count(session) == 0


def test_changed_store_invalidates_approval(client, session, store):
    service, conversation, action = new_action(client, session, store)
    store.is_active = False
    session.commit()
    with pytest.raises(AgentPendingActionError) as captured:
        asyncio.run(service.confirm(conversation["id"], action.id, current_admin(session)))
    assert captured.value.code == "AGENT_ACTION_SNAPSHOT_CHANGED"
    assert demand_count(session) == 0


def test_permission_is_required_to_create(client, session, store):
    viewer = AuthService(session).create_user("viewer-agent", "ViewerPass123!", UserRole.VIEWER)
    session.commit()
    service, registry = build_service(session)
    conversation = client.post("/api/v1/agent/conversations").json()
    with pytest.raises(PermissionDeniedError):
        service.create(
            registry.get(TOOL),
            ProposeCreateDeliveryDemandArgs.model_validate(demand_values(store)),
            AgentToolContext(current_user=viewer, conversation_id=conversation["id"]),
        )
    assert demand_count(session) == 0


def test_executor_refuses_without_persisted_confirmation(client, session, store):
    new_action(client, session, store)
    arguments = ProposeCreateDeliveryDemandArgs.model_validate(demand_values(store))
    tool = ProposeCreateDeliveryDemandTool(DeliveryDemandService(session))
    with pytest.raises(PermissionDeniedError):
        asyncio.run(
            tool.execute(
                arguments,
                AgentToolContext(current_user=current_admin(session), conversation_id=1),
            )
        )
    assert demand_count(session) == 0


def test_executor_refuses_a_forged_approved_action(client, session, store):
    service, conversation, action = new_action(client, session, store)
    arguments = ProposeCreateDeliveryDemandArgs.model_validate(demand_values(store))
    tool = ProposeCreateDeliveryDemandTool(DeliveryDemandService(session))
    # A different conversation must not be able to spend this approval.
    with pytest.raises(PermissionDeniedError):
        asyncio.run(
            tool.execute(
                arguments,
                AgentToolContext(
                    current_user=current_admin(session),
                    conversation_id=conversation["id"] + 100,
                    pending_action_id=action.id,
                ),
            )
        )
    assert demand_count(session) == 0


def test_executor_refuses_when_switch_is_off(client, session, store, monkeypatch):
    service, conversation, action = new_action(client, session, store)
    monkeypatch.setattr(get_settings(), "agent_write_tools_enabled", False)
    with pytest.raises(PermissionDeniedError):
        asyncio.run(service.confirm(conversation["id"], action.id, current_admin(session)))
    assert demand_count(session) == 0


def test_failed_transaction_leaves_no_partial_write(client, session, store):
    service, conversation, action = new_action(client, session, store)
    with mock.patch.object(AuditLogService, "add", side_effect=RuntimeError("audit down")):
        with pytest.raises(Exception):
            asyncio.run(service.confirm(conversation["id"], action.id, current_admin(session)))
    session.expire_all()
    assert demand_count(session) == 0
    assert session.get(AgentPendingAction, action.id).status is AgentPendingActionStatus.FAILED
