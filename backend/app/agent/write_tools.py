from typing import Any

from app.agent.demand_proposal import (
    TOOL_NAME as CREATE_DEMAND_TOOL_NAME,
    build_create_data,
    resolve_store,
)
from app.agent.schemas.tool import (
    CancelDispatchPlanArgs,
    CreateDeliveryDemandBatchArgs,
    GenerateDispatchDraftArgs,
    PublishDispatchPlanArgs,
    MoveDeliveryDemandArgs,
    ProposeCreateDeliveryDemandArgs,
)
from app.agent.tool_execution import (
    AgentToolContext,
    AgentToolExecutor,
    AgentToolExecutorRegistry,
)
from app.agent.tool_registry import AgentToolRegistry
from app.core.config import get_settings
from app.domain.enums import AgentPendingActionStatus, DispatchPlanStatus
from app.domain.exceptions import ConflictError, PermissionDeniedError
from app.domain.permissions import Permission, has_permission
from app.models.agent_pending_action import AgentPendingAction
from app.models.user import User
from app.schemas.dispatch_plan import DispatchDemandMoveRequest
from app.services.delivery_demand_service import DeliveryDemandService
from app.services.dispatch_plan_service import DispatchPlanService


def _authorize_write(service, context, name, arguments, permission=Permission.DISPATCH_WRITE):
    if not get_settings().agent_write_tools_enabled:
        raise PermissionDeniedError("Agent当前为只读模式，写操作未启用")
    actor = service.session.get(User, context.current_user.id, populate_existing=True)
    if actor is None or not actor.is_active or not has_permission(actor.role, permission):
        raise PermissionDeniedError()
    action = (service.session.get(AgentPendingAction, context.pending_action_id)
              if context.pending_action_id is not None else None)
    if (action is None or action.status != AgentPendingActionStatus.CONFIRMED
            or action.user_id != actor.id or action.conversation_id != context.conversation_id
            or action.tool_name != name or action.arguments != arguments.model_dump(mode="json")):
        raise PermissionDeniedError("Agent写操作必须经过所属用户的人工确认")
    return actor


def _audit_context(context: AgentToolContext, tool_name: str) -> dict[str, object]:
    return {
        "source": "agent",
        "tool_name": tool_name,
        "pending_action_id": context.pending_action_id,
        "result": "success",
        **({"execution_id": context.execution_id} if context.execution_id else {}),
    }


class MoveDeliveryDemandTool(AgentToolExecutor[MoveDeliveryDemandArgs]):
    name = "move_delivery_demand"
    arguments_type = MoveDeliveryDemandArgs
    preserve_business_errors = True

    def __init__(self, service: DispatchPlanService) -> None:
        self.service = service

    def _execute(self, arguments: MoveDeliveryDemandArgs, context: AgentToolContext) -> dict[str, Any]:
        _authorize_write(self.service, context, self.name, arguments)
        plan = self.service.move_demand(
            arguments.plan_id,
            DispatchDemandMoveRequest(
                delivery_demand_id=arguments.delivery_demand_id,
                source_order_id=arguments.source_order_id,
                target_order_id=arguments.target_order_id,
            ),
            context.current_user,
            commit=False,
            audit_context=_audit_context(context, self.name),
        )
        return {"status": "executed", "plan_id": plan.id, "version": plan.version}


class CancelDispatchPlanTool(AgentToolExecutor[CancelDispatchPlanArgs]):
    name = "cancel_dispatch_plan"
    arguments_type = CancelDispatchPlanArgs
    preserve_business_errors = True

    def __init__(self, service: DispatchPlanService) -> None:
        self.service = service

    def _execute(self, arguments: CancelDispatchPlanArgs, context: AgentToolContext) -> dict[str, Any]:
        _authorize_write(self.service, context, self.name, arguments)
        current = self.service.get(arguments.plan_id)
        if current.status == DispatchPlanStatus.CANCELLED:
            raise ConflictError("派车方案已经取消，待确认操作已失效")
        plan = self.service.cancel(
            arguments.plan_id,
            context.current_user,
            commit=False,
            audit_context=_audit_context(context, self.name),
        )
        return {"status": "executed", "plan_id": plan.id, "plan_status": plan.status.value}


class ProposeCreateDeliveryDemandTool(AgentToolExecutor[ProposeCreateDeliveryDemandArgs]):
    """Execute an approved delivery-demand creation through the existing service."""

    name = CREATE_DEMAND_TOOL_NAME
    arguments_type = ProposeCreateDeliveryDemandArgs
    preserve_business_errors = True

    def __init__(self, service: DeliveryDemandService) -> None:
        self.service = service

    def _execute(
        self, arguments: ProposeCreateDeliveryDemandArgs, context: AgentToolContext
    ) -> dict[str, Any]:
        _authorize_write(
            self.service, context, self.name, arguments, Permission.OPERATIONS_WRITE
        )
        return self.create_one(arguments, context, self.name)

    def create_one(self, arguments, context, tool_name, **metadata):
        # The store is resolved again here from the approved arguments, so a
        # client can never swap the shop that was shown in the approval card.
        store = resolve_store(
            self.service.session, arguments.store_id, arguments.store_name, lock=True
        )
        remark = (arguments.remark or "").strip()
        demand = self.service.create(
            build_create_data(arguments, store),
            context.current_user,
            commit=False,
            audit_context={
                **_audit_context(context, tool_name),
                **metadata,
                "store_name": store.name,
                "remark": remark or None,
            },
        )
        return {
            "status": "created",
            "delivery_demand_id": demand.id,
            "store_id": demand.store_id,
            "store_name": store.name,
            "date": demand.date.isoformat(),
            "period": demand.period.value,
            "quantity": str(demand.quantity),
            "priority": demand.priority.value,
            "demand_status": demand.status.value,
            "remark": remark or None,
            "remark_handled_manually": bool(remark),
        }



class CreateDeliveryDemandBatchTool(AgentToolExecutor[CreateDeliveryDemandBatchArgs]):
    name = "create_delivery_demands"
    arguments_type = CreateDeliveryDemandBatchArgs
    preserve_business_errors = True

    def __init__(self, service: DeliveryDemandService) -> None:
        self.service = service

    def _execute(self, arguments, context):
        _authorize_write(self.service, context, self.name, arguments, Permission.OPERATIONS_WRITE)
        creator = ProposeCreateDeliveryDemandTool(self.service)
        rows = [
            creator.create_one(item, context, self.name, batch_index=index)
            for index, item in enumerate(arguments.demands)
        ]
        return {"status": "created", "delivery_demand_ids": [row["delivery_demand_id"] for row in rows]}


class GenerateDispatchDraftTool(AgentToolExecutor[GenerateDispatchDraftArgs]):
    name = "generate_dispatch_draft"
    arguments_type = GenerateDispatchDraftArgs
    preserve_business_errors = True

    def __init__(self, service: DispatchPlanService) -> None:
        self.service = service

    def _execute(self, arguments, context):
        from app.agent.dispatch_approval import prepare_draft
        from app.services.agent_dispatch_acceptance_service import AgentDispatchAcceptanceService
        from app.services.agent_dispatch_receipt import issue_validated_candidate_receipt

        actor = _authorize_write(self.service, context, self.name, arguments, Permission.AGENT_DRAFT_ACCEPT)
        session = self.service.session
        settings = get_settings()
        candidate, preview = prepare_draft(session, arguments.date, actor)
        action = session.get(AgentPendingAction, context.pending_action_id)
        if preview != action.display_data:
            raise ConflictError("候选已变化，请重新申请确认")
        reference = f"chat-approval-{action.id}"
        receipt = issue_validated_candidate_receipt(candidate, context.execution_id or reference, actor, settings)
        saved = AgentDispatchAcceptanceService(session.get_bind(), settings).accept(
            candidate, receipt, reference, True, actor.id, transaction=session,
            audit_context=_audit_context(context, self.name),
        )
        return {"status": saved["status"], "plan_id": saved["plan_id"], "version": saved["version"]}


class PublishDispatchPlanTool(AgentToolExecutor[PublishDispatchPlanArgs]):
    name = "publish_dispatch_plan"
    arguments_type = PublishDispatchPlanArgs
    preserve_business_errors = True

    def __init__(self, service: DispatchPlanService) -> None:
        self.service = service

    def _execute(self, arguments, context):
        from app.agent.dispatch_approval import prepare_publication
        from app.services.agent_publish_service import AgentPublishService

        actor = _authorize_write(self.service, context, self.name, arguments, Permission.AGENT_PLAN_PUBLISH)
        session = self.service.session
        action = session.get(AgentPendingAction, context.pending_action_id)
        preview, display = prepare_publication(session, arguments.plan_id, actor, include_receipt=True)
        if display != action.display_data:
            raise ConflictError("发布审批内容已变化，请重新申请确认")
        plan = AgentPublishService(session.get_bind(), get_settings()).confirm(
            arguments.plan_id, preview["confirmation_receipt"], f"chat-approval-{action.id}",
            True, actor.id, transaction=session, audit_context=_audit_context(context, self.name),
        )
        return {"status": plan.status.value, "plan_id": plan.id, "version": plan.version}

def build_write_tool_executors(service: DispatchPlanService) -> list[AgentToolExecutor[Any]]:
    return [
        MoveDeliveryDemandTool(service),
        CancelDispatchPlanTool(service),
        ProposeCreateDeliveryDemandTool(DeliveryDemandService(service.session)),
        CreateDeliveryDemandBatchTool(DeliveryDemandService(service.session)),
        GenerateDispatchDraftTool(service),
        PublishDispatchPlanTool(service),
    ]


def build_write_tool_executor_registry(
    service: DispatchPlanService, definition_registry: AgentToolRegistry
) -> AgentToolExecutorRegistry:
    return AgentToolExecutorRegistry(build_write_tool_executors(service), definition_registry)
