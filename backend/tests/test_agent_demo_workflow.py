import json
from datetime import date

from sqlalchemy import select
from pydantic import SecretStr

from app.agent.dispatch_approval import prepare_draft
from app.agent.model_types import AgentModelResponse, AgentTokenUsage
from app.agent.task_plan import Intent, route_intent
from app.api.agent_dependencies import get_agent_service
from app.api.dependencies import DbSession
from app.core.business_clock import business_today
from app.core.config import get_settings
from app.demo_seed import ADMIN, seed
from app.main import app
from app.models.audit_log import AuditLog
from app.models.delivery_demand import DeliveryDemand
from app.models.dispatch_plan import DispatchPlan
from app.models.store import Store
from app.models.user import User


def test_demo_draft_and_publish_route_to_approval_tools():
    intent, _, tools = route_intent("给刚才这批需求安排车辆，先给我看草稿。")
    assert intent is Intent.DISPATCH and "generate_dispatch_draft" in tools
    assert route_intent("确认发布刚才保存的派车方案 #2，请给我发布确认卡。") == (
        Intent.WRITE, [Intent.WRITE], {"publish_dispatch_plan"},
    )
    assert "publish_dispatch_plan" not in route_intent("查询方案 #2 是否已正式发布")[2]


def test_driver_map_api_serializes_six_decimal_coordinates(client, session, monkeypatch):
    from decimal import Decimal

    from tests.test_driver_api import _driver_headers, _setup_driver_tasks

    driver, _, order, _, _, _ = _setup_driver_tasks(session)
    store = order.details[0].delivery_demand.store
    store.latitude = Decimal("27.8274090")
    store.longitude = Decimal("113.1328470")
    session.commit()
    settings = get_settings()
    monkeypatch.setattr(settings, "dispatch_origin_latitude", Decimal("28.2044615"))
    monkeypatch.setattr(settings, "dispatch_origin_longitude", Decimal("112.8911692"))
    response = client.get(f"/api/driver/tasks/{order.id}", headers=_driver_headers(client, driver.username))
    assert response.status_code == 200
    body = response.json()
    assert (body["origin"]["latitude"], body["origin"]["longitude"]) == ("28.204462", "112.891169")
    assert (body["stops"][0]["latitude"], body["stops"][0]["longitude"]) == ("27.827409", "113.132847")


def test_demo_seed_repeat_and_real_dispatch_candidate(session, monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "agent_draft_accept_enabled", True)
    monkeypatch.setattr(settings, "agent_draft_accept_admin_enabled", True)
    day = business_today()
    data = seed(session, day, "IsolatedDemoTest2026!")
    assert seed(session, day, "IsolatedDemoTest2026!") == data
    actor = session.scalar(select(User).where(User.username == ADMIN))
    candidate, card = prepare_draft(session, date.fromisoformat(data["seed_date"]), actor)
    assert len(candidate.trips) == 3 and card["未分配需求"] == []
    assert len({trip.driver_id for trip in candidate.trips}) == 3
    assert session.scalars(select(DispatchPlan)).all() == []
    assert len(session.scalars(select(DeliveryDemand)).all()) == 3


def test_sse_batch_approval_persists_all_demands_and_audits(client, session, monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "agent_write_tools_enabled", True)
    monkeypatch.setattr(settings, "dispatch_origin_name", "长沙仓库")
    rows = [Store(code=f"DEMO-{index}", name=f"配送门店{index}") for index in range(3)]
    session.add_all(rows)
    session.commit()
    planned = {"steps": [{"id": "create", "tool": "create_delivery_demands", "arguments": {
        "demands": [{"origin": "长沙仓库", "store_id": store.id, "date": str(business_today()),
                     "period": "AFTERNOON", "quantity": 60 + index} for index, store in enumerate(rows)]
    }}]}

    class Planner:
        async def chat(self, messages, tools=None):
            if "JSON Schema" in messages[0].content:
                assert "create_delivery_demands" in {row["function"]["name"] for row in tools}
                if "指定门店" in messages[-1].content:
                    return AgentModelResponse(content=json.dumps({"clarification": "请补充门店和公斤数。"}))
                return AgentModelResponse(content="```json\n" + json.dumps(planned) + "\n```", token_usage=AgentTokenUsage(
                    input_tokens=120, output_tokens=30, total_tokens=150,
                ))
            return AgentModelResponse(content="请在卡片中确认三条需求。")

    def build(db: DbSession):
        service = get_agent_service(db)
        service.model_client = Planner()
        return service

    app.dependency_overrides[get_agent_service] = build
    conversation_id = client.post("/api/v1/agent/conversations").json()["id"]
    base = f"/api/v1/agent/conversations/{conversation_id}"
    clarify = client.post(base + "/stream", json={"message": "请从长沙仓库创建三条配送需求，送往指定门店。"})
    assert "请补充门店和公斤数" in clarify.text
    assert "event: approval_required" not in clarify.text
    assert session.scalars(select(DeliveryDemand)).all() == []
    stream = client.post(base + "/stream", json={"message": "配送门店0 60公斤，配送门店1 61公斤，配送门店2 62公斤。"})
    assert "event: approval_required" in stream.text
    assert session.scalars(select(DeliveryDemand)).all() == []
    [action] = client.get(base).json()["pending_actions"]
    action_url = base + f"/pending-actions/{action['id']}"
    reply = client.post(action_url + "/confirm")
    assert reply.status_code == 200, reply.text
    assert reply.json()["action"]["status"] == "EXECUTED"
    ids = reply.json()["result"]["delivery_demand_ids"]
    saved = session.scalars(select(DeliveryDemand).order_by(DeliveryDemand.id)).all()
    assert [row.id for row in saved] == ids
    audit = session.scalars(select(AuditLog).where(AuditLog.action == "DELIVERY_DEMAND_CREATED")).all()
    assert {row.object_id for row in audit if row.changes["pending_action_id"] == action["id"]} == set(ids)
    assert client.post(action_url + "/confirm").status_code == 409
    detail = client.get(base, params={"message_limit": 1}).json()
    assert len(detail["messages"]) == 1 and f"#{ids[0]}" in detail["messages"][0]["content"]
    older = client.get(base + "/messages/page", params={"before_id": detail["messages"][0]["id"]}).json()
    assert [item["role"] for item in older] == ["USER", "ASSISTANT", "USER", "ASSISTANT"]
    execution, clarification = client.get(base + "/executions").json()
    assert clarification["status"] == "CLARIFICATION"
    assert execution["status"] == "COMPLETED"
    planner_usage = next(call for call in execution["model_calls"] if call["phase"] == "planner-0")
    assert (planner_usage["input_tokens"], planner_usage["output_tokens"], planner_usage["total_tokens"]) == (120, 30, 150)
    assert any(call["total_tokens"] is None for call in clarification["model_calls"])
    assert any(event["tool"] == "create_delivery_demands" and event["result_summary"].get("created_count") == 3
               for event in execution["events"])


def test_location_is_owned_recent_and_audited_without_coordinates(client, session):
    from datetime import UTC, datetime, timedelta

    from tests.test_driver_api import _driver_headers, _setup_driver_tasks

    driver_a, driver_b, order, _, _, _ = _setup_driver_tasks(session)
    owner = _driver_headers(client, driver_a.username)
    other = _driver_headers(client, driver_b.username)
    task_path = f"/api/driver/tasks/{order.id}"
    location_path = task_path + "/location"
    coordinates = {"latitude": "28.204461", "longitude": "112.891169"}
    assert client.put(location_path, json=coordinates, headers=other).status_code == 404
    assert client.put(location_path, json=coordinates, headers=owner).status_code == 409
    assert client.post(task_path + "/start", headers=owner).status_code == 200
    assert client.put(location_path, json={"latitude": "91", "longitude": "0"}, headers=owner).status_code == 422

    shared = client.put(location_path, json=coordinates, headers=owner)
    assert shared.status_code == 200, shared.text
    repeat = client.put(location_path, json=coordinates, headers=owner)
    assert repeat.json() == shared.json()
    plan_path = f"/api/v1/dispatch-plans/{order.plan_id}"
    fresh_orders = client.get(plan_path).json()["orders"]
    assert next(row for row in fresh_orders if row["id"] == order.id)["driver_location"] == shared.json()
    [entry] = session.scalars(select(AuditLog).where(AuditLog.action == "DRIVER_LOCATION_SHARED")).all()
    assert entry.object_id == order.id and entry.changes is None

    order.driver_location_at = datetime.now(UTC) - timedelta(minutes=6)
    session.commit()
    expired_orders = client.get(plan_path).json()["orders"]
    assert next(row for row in expired_orders if row["id"] == order.id)["driver_location"] is None


def test_road_leg_geocodes_owned_stop_and_returns_provider_distance(client, session, monkeypatch):
    from app.services import driver_map_service
    from tests.test_driver_api import _driver_headers, _setup_driver_tasks

    driver_a, driver_b, order, _, _, _ = _setup_driver_tasks(session)
    owner = _driver_headers(client, driver_a.username)
    other = _driver_headers(client, driver_b.username)
    stop = order.details[0]
    store = stop.delivery_demand.store
    store.latitude = store.longitude = None
    store.address = "湖南省测试门店街道"
    session.commit()
    path = f"/api/driver/tasks/{order.id}/stops/{stop.id}/road-leg"
    settings = get_settings()
    monkeypatch.setattr(settings, "dispatch_map_tencent_key", None)
    assert client.post(path, json={}, headers=other).status_code == 404
    assert client.post(path, json={}, headers=owner).json()["code"] == "MAP_NOT_CONFIGURED"
    monkeypatch.setattr(settings, "dispatch_map_tencent_key", SecretStr("synthetic-map-key"))
    calls = []

    def provider(endpoint, key, **params):
        assert key == "synthetic-map-key"
        calls.append((endpoint, params))
        if endpoint == "/ws/geocoder/v1/":
            return {"location": {"lat": 28.2, "lng": 112.8}}
        return {"routes": [{"distance": 4500, "duration": 7, "polyline": [28.1, 112.7, 100000, 100000]}]}

    monkeypatch.setattr(driver_map_service, "_request", provider)
    result = client.post(path, json={"position": {"latitude": "28.1", "longitude": "112.7"}}, headers=owner)
    assert result.status_code == 200, result.text
    body = result.json()
    assert body["destination_source"] == "TENCENT_GEOCODE"
    assert body["distance_meters"] == 4500 and body["duration_seconds"] == 420
    assert body["estimated_arrival_at"] and body["points"][-1] == body["destination"]
    assert calls[0][1] == {"address": store.address}
    assert calls[1][1]["from"] == "28.100000,112.700000"
    assert store.latitude is None and order.driver_location_at is None
    monkeypatch.setattr(driver_map_service, "_request", lambda *_args, **_kwargs: {})
    invalid = client.post(path, json={"position": {"latitude": 28.1, "longitude": 112.7}}, headers=owner)
    assert invalid.status_code == 503 and invalid.json()["code"] == "MAP_PROVIDER_RESPONSE_INVALID"
