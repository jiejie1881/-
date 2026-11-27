from __future__ import annotations

from copy import deepcopy
from datetime import date as Date
from decimal import Decimal
from typing import Any, get_args

from pydantic import BaseModel, ConfigDict, Field, ValidationInfo, field_validator, model_validator

from app.domain.enums import DeliveryPeriod, DeliveryPriority
from app.domain.permissions import Permission
from app.schemas.common import PaginationParams


def _strict_integer_field(value: Any, info: ValidationInfo, model: type[BaseModel]) -> Any:
    annotation = model.model_fields[info.field_name].annotation
    if (annotation is int or int in get_args(annotation)) and value is not None and type(value) is not int:
        raise ValueError('整数参数必须为JSON整数，不接受布尔值、数字字符串或小数')
    return value


class StrictToolArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")

    @field_validator('*', mode='before')
    @classmethod
    def require_integer_types(cls, value: Any, info: ValidationInfo) -> Any:
        return _strict_integer_field(value, info, cls)


class PaginatedToolArgs(PaginationParams):
    model_config = ConfigDict(extra="forbid")

    @field_validator('*', mode='before')
    @classmethod
    def require_integer_types(cls, value: Any, info: ValidationInfo) -> Any:
        return _strict_integer_field(value, info, cls)


class ListDeliveryDemandsArgs(PaginatedToolArgs):
    date: Date = Field(description="需要查询配送需求的日期，格式为YYYY-MM-DD")
    period: DeliveryPeriod | None = Field(
        default=None,
        description="可选配送时段，只能是MORNING或AFTERNOON",
    )
    store_id: int | None = Field(
        default=None,
        gt=0,
        description="可选门店ID，必须是正整数",
    )


class GetVehicleAttendanceArgs(StrictToolArgs):
    date: Date = Field(description="需要查询车辆出勤的日期，格式为YYYY-MM-DD")
    vehicle_id: int | None = Field(
        default=None,
        gt=0,
        description="可选车辆ID，必须是正整数",
    )


class ListDispatchPlansArgs(PaginatedToolArgs):
    delivery_date: Date = Field(
        description="需要查询派车方案的配送日期，格式为YYYY-MM-DD"
    )


class PlanIdToolArgs(StrictToolArgs):
    plan_id: int = Field(gt=0, description="派车方案ID，必须是正整数")


class GetDispatchPlanDetailArgs(PlanIdToolArgs):
    pass


class GetUnassignedDemandsArgs(PlanIdToolArgs):
    pass


class ValidateDispatchPlanArgs(PlanIdToolArgs):
    pass


class MoveDeliveryDemandArgs(PlanIdToolArgs):
    delivery_demand_id: int = Field(gt=0, description="待移动配送需求ID")
    source_order_id: int = Field(gt=0, description="当前配送任务ID")
    target_order_id: int = Field(gt=0, description="目标配送任务ID")


class CancelDispatchPlanArgs(PlanIdToolArgs):
    pass


class ProposeCreateDeliveryDemandArgs(StrictToolArgs):
    """Only the business fields the delivery-demand DTO really supports."""

    origin: str | None = Field(default=None, max_length=100, description="原话中明确给出的发货仓库名称")
    date: Date = Field(
        description="配送需求日期，格式YYYY-MM-DD；用户未说明日期时必须追问，不得猜测"
    )
    period: DeliveryPeriod = Field(description="配送时段：MORNING=上午，AFTERNOON=下午")
    quantity: Decimal = Field(
        gt=0,
        max_digits=12,
        decimal_places=2,
        description=(
            "配送数量，单位为千克(kg)，必须在0到10位整数2位小数范围内；"
            "用户以箱、托、件等其它单位描述时必须追问换算后的千克数量，不得自行换算"
        ),
    )
    store_id: int | None = Field(
        default=None,
        gt=0,
        description="已知门店ID（正整数）；与store_name二选一，不得编造",
    )
    store_name: str | None = Field(
        default=None,
        min_length=1,
        max_length=100,
        description="用户原话中的门店名称，例如“梅溪湖中央店”；与store_id二选一，由后端精确匹配，不得编造",
    )
    priority: DeliveryPriority = Field(
        default=DeliveryPriority.NORMAL,
        description="优先级：NORMAL=普通，HIGH=高，URGENT=紧急",
    )
    remark: str | None = Field(
        default=None,
        max_length=200,
        description=(
            "用户提出的其它要求原文，例如“上午10点前送达”。系统未对该类要求建模，"
            "只会原样记录并提示人工安排，不得声称已自动保障；没有此类要求时省略"
        ),
    )

    @model_validator(mode="after")
    def require_single_store_reference(self) -> "ProposeCreateDeliveryDemandArgs":
        if (self.store_id is None) == (self.store_name is None):
            raise ValueError("store_id与store_name必须且只能提供一个")
        return self


class SearchKnowledgeBaseArgs(StrictToolArgs):
    knowledge_base_id: int | None = Field(default=None, gt=0, description="可选知识库ID；服务端按当前用户校验权限")
    query: str = Field(
        min_length=1,
        max_length=500,
        description="需要查询的物流业务规则、运输规范或操作说明",
    )
    top_k: int | None = Field(
        default=None,
        ge=1,
        le=10,
        description="可选的最相关知识片段数；未传时使用服务端配置",
    )
    document_type: str | None = Field(
        default=None,
        min_length=1,
        max_length=50,
        description="可选文档类型过滤，例如 cold_chain 或 dispatch_rule",
    )


class AgentToolDefinition(BaseModel):
    """Description and generated parameters for one model-visible function."""

    model_config = ConfigDict(frozen=True, arbitrary_types_allowed=True)

    name: str = Field(pattern=r"^[a-z][a-z0-9_]*$")
    description: str = Field(min_length=1)
    arguments_schema: type[BaseModel] = Field(exclude=True, repr=False)
    read_only: bool = True
    requires_confirmation: bool = False
    required_permission: Permission = Permission.AGENT_READ

    @property
    def parameters(self) -> dict[str, Any]:
        schema = deepcopy(self.arguments_schema.model_json_schema())
        definitions = schema.pop("$defs", {})
        return self._inline_local_references(schema, definitions)

    def to_openai_tool(self) -> dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }

    @classmethod
    def _inline_local_references(
        cls, value: Any, definitions: dict[str, Any]
    ) -> Any:
        if isinstance(value, list):
            return [
                cls._inline_local_references(item, definitions) for item in value
            ]
        if not isinstance(value, dict):
            return value
        reference = value.get("$ref")
        if isinstance(reference, str) and reference.startswith("#/$defs/"):
            definition_name = reference.removeprefix("#/$defs/")
            target = definitions.get(definition_name)
            if target is not None:
                merged = deepcopy(target)
                merged.update({key: item for key, item in value.items() if key != "$ref"})
                return cls._inline_local_references(merged, definitions)
        return {
            key: cls._inline_local_references(item, definitions)
            for key, item in value.items()
        }


class CreateDeliveryDemandBatchArgs(StrictToolArgs):
    demands: list[ProposeCreateDeliveryDemandArgs] = Field(min_length=2, max_length=20)


class GenerateDispatchDraftArgs(StrictToolArgs):
    date: Date = Field(description="单个配送日期。系统按日编制方案，请勿合并跨日期需求")


class PublishDispatchPlanArgs(StrictToolArgs):
    plan_id: int = Field(gt=0, description="工具返回或用户提供的真实方案编号")


CREATE_DEMAND_BATCH_DEFINITION = AgentToolDefinition(
    name="create_delivery_demands",
    description="一次审批创建2至20条配送需求，全部成功才提交。缺少任何一条的门店、日期、时段或公斤数，先向用户确认。",
    arguments_schema=CreateDeliveryDemandBatchArgs,
    read_only=False, requires_confirmation=True, required_permission=Permission.OPERATIONS_WRITE,
)

GENERATE_DISPATCH_DRAFT_DEFINITION = AgentToolDefinition(
    name="generate_dispatch_draft",
    description="对指定日期使用现有贪心派车规则生成候选，展示实际车辆、司机、路线及未分配原因，确认后将该候选保存为派车草稿。",
    arguments_schema=GenerateDispatchDraftArgs,
    read_only=False, requires_confirmation=True, required_permission=Permission.AGENT_DRAFT_ACCEPT,
)

PUBLISH_DISPATCH_PLAN_DEFINITION = AgentToolDefinition(
    name="publish_dispatch_plan",
    description="为指定 Agent 草稿申请发布审批。用户必须点击确认。确认前后都会检查方案及业务快照。",
    arguments_schema=PublishDispatchPlanArgs,
    read_only=False, requires_confirmation=True, required_permission=Permission.AGENT_PLAN_PUBLISH,
)


LIST_DELIVERY_DEMANDS_DEFINITION = AgentToolDefinition(
    name="list_delivery_demands",
    description=(
        "查询指定日期的门店配送需求，可按配送时段和门店筛选。"
        "当用户询问某天有哪些配送需求、上午或下午需求、某门店当天需求时使用；"
        "不能创建、修改或取消需求。"
    ),
    arguments_schema=ListDeliveryDemandsArgs,
)

GET_VEHICLE_ATTENDANCE_DEFINITION = AgentToolDefinition(
    name="get_vehicle_attendance",
    description=(
        "查询指定日期的车辆出勤情况，也可以限定一个车辆ID。"
        "当用户询问某天哪些车辆可出勤或某辆车当天是否出勤时使用；"
        "不能修改车辆出勤状态。"
    ),
    arguments_schema=GetVehicleAttendanceArgs,
)

LIST_DISPATCH_PLANS_DEFINITION = AgentToolDefinition(
    name="list_dispatch_plans",
    description=(
        "查询指定配送日期的派车方案版本列表。"
        "当用户询问某天有哪些V1、V2等方案及其状态时使用；"
        "不返回单个方案的完整任务明细。"
    ),
    arguments_schema=ListDispatchPlansArgs,
)

GET_DISPATCH_PLAN_DETAIL_DEFINITION = AgentToolDefinition(
    name="get_dispatch_plan_detail",
    description=(
        "根据方案ID查询车辆、司机、线路、需求及到店、签收、失败原因和回单审核状态。"
        "不能调整或发布方案。"
    ),
    arguments_schema=GetDispatchPlanDetailArgs,
)

GET_UNASSIGNED_DEMANDS_DEFINITION = AgentToolDefinition(
    name="get_unassigned_demands",
    description=(
        "根据方案ID查询该方案中的未分配配送需求及原因。"
        "当用户询问哪些需求未分配或未分配原因时使用；不能重新分配需求。"
    ),
    arguments_schema=GetUnassignedDemandsArgs,
)

VALIDATE_DISPATCH_PLAN_DEFINITION = AgentToolDefinition(
    name="validate_dispatch_plan",
    description=(
        "根据方案ID只读检查派车方案当前是否满足发布前业务规则，并返回全部发现的问题。"
        "该检查不会发布、修改或取消方案。"
    ),
    arguments_schema=ValidateDispatchPlanArgs,
)

MOVE_DELIVERY_DEMAND_DEFINITION = AgentToolDefinition(
    name="move_delivery_demand",
    description=(
        "申请把DRAFT派车方案中的一个配送需求从原任务移动到目标任务。"
        "必须提供方案、需求、原任务和目标任务的准确ID；只生成待确认操作，不会立即修改方案。"
    ),
    arguments_schema=MoveDeliveryDemandArgs,
    read_only=False,
    requires_confirmation=True,
    required_permission=Permission.DISPATCH_WRITE,
)

CANCEL_DISPATCH_PLAN_DEFINITION = AgentToolDefinition(
    name="cancel_dispatch_plan",
    description=(
        "申请取消指定派车方案。该操作风险较高，只生成待确认操作，不会立即取消方案。"
    ),
    arguments_schema=CancelDispatchPlanArgs,
    read_only=False,
    requires_confirmation=True,
    required_permission=Permission.DISPATCH_WRITE,
)

SEARCH_KNOWLEDGE_BASE_DEFINITION = AgentToolDefinition(
    name="search_knowledge_base",
    description=(
        "查询企业物流知识库，适用于派车规则、系统能力边界、配送操作规范、"
        "异常处理和系统操作说明。返回可核验的文档来源和章节。"
        "不得用于查询当日配送需求、车辆出勤、派车方案等实时数据。"
    ),
    arguments_schema=SearchKnowledgeBaseArgs,
)

PROPOSE_CREATE_DELIVERY_DEMAND_DEFINITION = AgentToolDefinition(
    name="propose_create_delivery_demand",
    description=(
        "申请为某个门店创建一条配送需求。该操作只生成待人工确认的操作，"
        "不会立即写入需求表，用户确认后由后端创建。"
        "date、period、quantity、门店(store_name或store_id)是必填业务信息："
        "用户没有明确说出其中任何一项时，必须先向用户追问，禁止猜测或编造门店、日期、时段和数量。"
        "数量单位固定为千克kg；用户用箱、托、件等单位描述时，必须追问换算后的千克数，禁止自行换算。"
        "用户提到的其它要求（例如上午10点前送达）只能原样写入remark，"
        "系统没有对这类要求建模，不得声称会自动保障，需提示用户人工安排。"
        "货物分类与温控匹配功能已停用，禁止传入或推断分类、常温、冷链、温度等字段。"
    ),
    arguments_schema=ProposeCreateDeliveryDemandArgs,
    read_only=False,
    requires_confirmation=True,
    required_permission=Permission.OPERATIONS_WRITE,
)
