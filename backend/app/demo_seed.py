"""Seed an explicitly isolated Agent demo database using the business services."""
import json
import os
import re
import sys
import time
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.engine import make_url

from app.core.business_clock import business_today
from app.core.config import get_settings
from app.domain.enums import DeliveryPeriod, UserRole
from app.infrastructure.database.session import SessionLocal
from app.models.route import Route, RouteTerrainConfig
from app.models.store import Store, StoreRoute
from app.models.terrain import Terrain
from app.models.user import User
from app.models.vehicle import Vehicle, VehicleType, VehicleTypeTerrainPermission
from app.repositories.delivery_demand_repository import DeliveryDemandRepository
from app.schemas.delivery_demand import DeliveryDemandCreate
from app.schemas.driver_scheduling import DriverCreateInput, FixedAttendanceInput, ScheduleInput
from app.schemas.route import RouteCreate, RouteTerrainCreate
from app.schemas.store import StoreCreate
from app.schemas.terrain import TerrainCreate
from app.schemas.vehicle import VehicleCreate, VehicleTypeCreate
from app.schemas.vehicle_attendance import VehicleAttendanceCreate
from app.services.auth_service import AuthService
from app.services.delivery_demand_service import DeliveryDemandService
from app.services.driver_scheduling_service import DriverSchedulingService
from app.services.route_service import RouteService, RouteTerrainService
from app.services.store_service import StoreRouteService, StoreService
from app.services.terrain_service import TerrainService
from app.services.vehicle_attendance_service import VehicleAttendanceService
from app.services.vehicle_service import VehicleService, VehicleTypeService, VehicleTypeTerrainPermissionService


ADMIN = "agent-demo-admin"
DRIVERS = ("agent-demo-driver-1", "agent-demo-driver-2", "agent-demo-driver-3")
STORES = (
    ("湘潭演示门店", "湘潭市岳塘区（演示点）", "27.831070", "112.944876"),
    ("株洲演示门店", "株洲市天元区（演示点）", "27.827409", "113.132847"),
    ("岳阳演示门店", "岳阳市岳阳楼区（演示点）", "29.356545", "113.128249"),
)


def seed(session, day, password):
    def find(model, **fields):
        return session.scalar(select(model).filter_by(**fields))

    accounts = set(session.scalars(select(User.username)))
    if accounts - {ADMIN, *DRIVERS}:
        raise ValueError("演示库包含未知账号，已停止初始化")
    for model in (Terrain, VehicleType, Vehicle, Route, Store):
        if any(not code.startswith("DEMO-AGENT-") for code in session.scalars(select(model.code))):
            raise ValueError("演示库包含非演示业务资料，已停止初始化")

    actor = find(User, username=ADMIN)
    if actor is None:
        actor = AuthService(session).create_user(ADMIN, password, UserRole.ADMIN)
    elif not actor.is_active or actor.role != UserRole.ADMIN:
        raise ValueError("演示管理员状态已变化")

    code = "DEMO-AGENT-ROAD"
    terrain = find(Terrain, code=code) or TerrainService(session).create(
        TerrainCreate(code=code, name="演示地形"),
    )
    code = "DEMO-AGENT-VAN"
    vehicle_type = find(VehicleType, code=code) or VehicleTypeService(session).create(
        VehicleTypeCreate(code=code, name="演示配送车", min_load=1, max_load=300),
    )
    if not find(VehicleTypeTerrainPermission, vehicle_type_id=vehicle_type.id, terrain_id=terrain.id):
        VehicleTypeTerrainPermissionService(session).add(vehicle_type.id, terrain.id)

    scheduling = DriverSchedulingService(session)
    store_ids = []
    for index, (username, (name, address, latitude, longitude)) in enumerate(zip(DRIVERS, STORES), 1):
        driver = find(User, username=username) or scheduling.create_driver(
            DriverCreateInput(username=username, display_name=f"演示司机 {index}", password=password), actor,
        )
        route_code = f"DEMO-AGENT-R{index}"
        route = find(Route, code=route_code) or RouteService(session).create(
            RouteCreate(code=route_code, name=f"{name}配送线"),
        )
        if not find(RouteTerrainConfig, route_id=route.id):
            RouteTerrainService(session).create(route.id, RouteTerrainCreate(
                terrain_id=terrain.id, effective_date=day - timedelta(days=1),
            ))
        store_code = f"DEMO-AGENT-S{index}"
        store = find(Store, code=store_code) or StoreService(session).create(StoreCreate(
            code=store_code, name=name, address=address, latitude=latitude, longitude=longitude,
        ))
        store_ids.append(store.id)
        if not find(StoreRoute, store_id=store.id, route_id=route.id):
            StoreRouteService(session).add(store.id, route.id)
        vehicle_code = f"DEMO-AGENT-V{index}"
        vehicle = find(Vehicle, code=vehicle_code) or VehicleService(session).create(VehicleCreate(
            code=vehicle_code, plate_number=f"湘AD090{index}", vehicle_type_id=vehicle_type.id,
            driver_user_id=driver.id, allowed_route_ids=[route.id],
        ), actor)

        for period in DeliveryPeriod:
            if not scheduling.repository.fixed_attendance(day, period.value, driver.id):
                scheduling.set_fixed_attendance(driver.id, FixedAttendanceInput(
                    effective_date=day, period=period, available=True,
                ), actor)
        for offset in range(3):
            service_day = day + timedelta(days=offset)
            attendance = VehicleAttendanceService(session)
            if not attendance.repository.get_by_date_vehicle(service_day, vehicle.id):
                attendance.create(VehicleAttendanceCreate(date=service_day, vehicle_id=vehicle.id, available=True))
            for period in DeliveryPeriod:
                if not scheduling.repository.for_vehicle(service_day, period.value, vehicle.id):
                    scheduling.assign(ScheduleInput(
                        date=service_day, period=period, vehicle_id=vehicle.id, driver_id=driver.id,
                    ), actor)

        # Keep today available for three live chat-created demands.
        seed_day = day + timedelta(days=2)
        if not DeliveryDemandRepository(session).get_by_business_key(seed_day, store.id, DeliveryPeriod.AFTERNOON):
            DeliveryDemandService(session).create(DeliveryDemandCreate(
                date=seed_day, store_id=store.id, period=DeliveryPeriod.AFTERNOON, quantity=90 + index * 10,
            ), actor)

    return {"delivery_date": day.isoformat(), "seed_date": seed_day.isoformat(), "store_ids": store_ids,
            "admin": ADMIN, "drivers": DRIVERS}


def main():
    settings = get_settings()
    url = make_url(settings.database_url)
    expected = os.getenv("AGENT_DEMO_DATABASE", "")
    password = os.getenv("AGENT_DEMO_PASSWORD", "")
    if (
        settings.app_environment != "development" or url.get_backend_name() != "mysql"
        or url.host != "mysql" or url.username != "demoapp"
        or url.database != expected or not re.fullmatch(r"logistics_agent_demo_[0-9a-f]{12}", expected)
        or not settings.dispatch_map_demo_coordinates or len(password) < 12
    ):
        raise SystemExit("初始化只接受启动脚本创建的独立 MySQL Demo")
    if sys.argv[1:] == ["--initialize-budget"]:
        from app.core.model_budget import budget_for

        budget = budget_for(settings)
        if budget.path.parent.as_posix() != "/app/agent_data":
            raise SystemExit("演示预算账本须位于专用卷中")
        try:
            budget.initialize_new(expires_at=time.time() + 7 * 86400)
        except FileExistsError:
            pass  # Re-running setup preserves used quota and original expiry.
    with SessionLocal() as session:
        print(json.dumps(seed(session, business_today(), password), ensure_ascii=False))


if __name__ == "__main__":
    main()
