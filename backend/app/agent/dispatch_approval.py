"""Build reproducible review data for the chat HITL actions."""
from datetime import date
import hashlib

from app.agent.business_task_tools import build_dispatch_candidate
from app.core.config import get_settings
from app.domain.exceptions import BusinessError, ConflictError, PermissionDeniedError
from app.domain.permissions import Permission, has_permission
from app.repositories.dispatch_plan_repository import DispatchPlanRepository
from app.services.agent_dispatch_receipt import candidate_digest
from app.services.agent_publish_preview_service import AgentPublishPreviewService
from app.services.dispatch_context_service import DispatchContextService
from app.services.dispatch_plan_service import DispatchPlanService


def prepare_draft(session, day: date, actor):
    if not has_permission(actor.role, Permission.AGENT_DRAFT_ACCEPT):
        raise PermissionDeniedError()
    settings = get_settings()
    if not settings.agent_draft_accept_enabled:
        raise PermissionDeniedError("Agent 草稿保存功能未启用")
    snapshot = DispatchContextService(session).load(day)
    if len(snapshot.demands) > 1000 or len(snapshot.vehicles) > 200:
        raise BusinessError("业务数据超过助手派车上限，请使用调度工作台", 422, "AGENT_PREVIEW_LIMIT")
    candidate, validation = build_dispatch_candidate(session, day, snapshot)
    if not validation.is_valid:
        codes = "、".join(sorted({item.code for item in validation.violations}))
        raise ConflictError(f"候选未通过业务校验：{codes}")
    if not candidate.trips:
        reasons = "；".join(dict.fromkeys(row.explanation for row in candidate.unassigned))
        raise ConflictError(f"没有可执行的派车任务。{reasons or '请检查配送需求和出勤'}")
    candidate = candidate.model_copy(update={"candidate_id": snapshot.snapshot_version})
    vehicles = {item.id: item.code for item in snapshot.vehicles}
    routes = {item.id: item.name for item in snapshot.routes}
    stores = {item.id: item.name for item in snapshot.stores}
    display = {
        "配送日期": day.isoformat(),
        "全日调度范围": [
            f"需求 #{item.id} · {stores[item.store_id]}" for item in snapshot.demands if item.schedulable
        ],
        "已分配需求": sum(len(row.demand_ids) for row in candidate.trips),
        "车辆数": len({row.vehicle_id for row in candidate.trips}),
        "司机数": len({row.driver_id for row in candidate.trips}),
        "车辆与路线": [
            f"{vehicles[row.vehicle_id]} / 司机 #{row.driver_id} / {routes[row.route_id]} / "
            f"{row.period.value} 第 {row.trip_no} 趟 / 需求 " + "、".join(map(str, row.demand_ids))
            for row in candidate.trips
        ],
        "未分配需求": [f"#{row.demand_id} {row.explanation}" for row in candidate.unassigned],
        "approval_fingerprint": candidate_digest(candidate),
    }
    return candidate, display


def prepare_publication(session, plan_id, actor, *, include_receipt=False):
    preview = AgentPublishPreviewService(session).preview(
        plan_id, actor, include_receipt=include_receipt,
    )
    if not preview["can_confirm_publish"]:
        issues = "；".join(str(item["message"]) for item in preview["validation_issues"])
        raise ConflictError(issues or "方案快照已变化，或当前角色无发布权限")
    plan = DispatchPlanService(session).get(plan_id)
    if plan.unassigned_demands:
        raise ConflictError("方案仍有未分配需求，请处理后重新生成")
    previous = DispatchPlanRepository(session).get_published_by_date(
        plan.delivery_date, exclude_plan_id=plan_id,
    )
    # Chat never silently replaces a driver's published work.
    if previous is not None:
        raise ConflictError("当天已有正式方案，请前往调度工作台核对替换影响")
    display = {
        "方案编号": plan.id,
        "配送日期": plan.delivery_date.isoformat(),
        "版本": plan.version,
        "司机任务数": len(plan.orders),
        "已分配需求": sum(len(order.details) for order in plan.orders),
        "车辆司机及任务": [
            f"任务 #{order.id} · {order.vehicle.plate_number} · "
            f"{order.driver_name or order.driver_username or '司机未分配'} · {order.route.name} · "
            + "、".join(f"需求 #{stop.delivery_demand_id} {stop.store_name}" for stop in order.details)
            for order in plan.orders
        ],
        "approval_fingerprint": hashlib.sha256(
            f"{preview['plan_sha256']}:{preview['current_snapshot_version']}".encode()
        ).hexdigest(),
    }
    return preview, display
