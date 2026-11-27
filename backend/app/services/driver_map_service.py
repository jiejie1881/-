import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from http.client import HTTPSConnection, HTTPException
from math import ceil, isfinite
from urllib.parse import urlencode

from app.core.config import get_settings
from app.domain.exceptions import BusinessError, NotFoundError
from app.schemas.driver import (
    DriverLocationInput,
    DriverRoadLegResponse,
    DriverTaskDetailResponse,
    DriverTaskStopResponse,
)


def _request(path: str, key: str, **params) -> dict:
    connection = HTTPSConnection("apis.map.qq.com", timeout=4)
    try:
        connection.request("GET", path + "?" + urlencode({**params, "key": key}))
        with connection.getresponse() as response:
            if response.status != 200:
                raise ValueError("Unexpected map HTTP status")
            payload = json.loads(response.read(1_000_000))
        if payload["status"] != 0 or not isinstance(payload["result"], dict):
            raise ValueError("Unexpected map service response")
        return payload["result"]
    except (OSError, HTTPException, ValueError, KeyError, TypeError):
        raise BusinessError("腾讯道路服务暂不可用", 503, "MAP_PROVIDER_UNAVAILABLE") from None
    finally:
        connection.close()


def _point(latitude, longitude) -> DriverLocationInput:
    return DriverLocationInput(
        latitude=round(Decimal(str(latitude)), 6),
        longitude=round(Decimal(str(longitude)), 6),
    )


def _stop_point(stop: DriverTaskStopResponse, key: str) -> tuple[DriverLocationInput, bool]:
    if stop.latitude is not None and stop.longitude is not None:
        return _point(stop.latitude, stop.longitude), False
    if not stop.address or not stop.address.strip():
        raise BusinessError("门店缺少坐标和可解析地址", 422, "MAP_STOP_MISSING")
    result = _request("/ws/geocoder/v1/", key, address=stop.address.strip())
    location = result.get("location")
    if not isinstance(location, dict) or not {"lat", "lng"} <= location.keys():
        raise BusinessError("门店地址未返回可用坐标", 503, "MAP_PROVIDER_RESPONSE_INVALID")
    return _point(location["lat"], location["lng"]), True


def road_leg(
    task: DriverTaskDetailResponse,
    stop_id: int,
    position: DriverLocationInput | None,
) -> DriverRoadLegResponse:
    index = next((i for i, stop in enumerate(task.stops) if stop.id == stop_id), None)
    if index is None:
        raise NotFoundError("配送站点不存在")
    configured_key = get_settings().dispatch_map_tencent_key
    key = configured_key.get_secret_value().strip() if configured_key else ""
    if not key:
        raise BusinessError("道路服务未配置", 503, "MAP_NOT_CONFIGURED")

    departure = datetime.now(UTC)
    try:
        if position is not None:
            origin = position
        elif index:
            origin, _ = _stop_point(task.stops[index - 1], key)
        elif task.origin is not None:
            origin = _point(task.origin.latitude, task.origin.longitude)
        else:
            raise BusinessError("配送起点暂无坐标", 422, "MAP_ORIGIN_MISSING")
        destination, geocoded = _stop_point(task.stops[index], key)
        result = _request(
            "/ws/direction/v1/driving/", key,
            **{"from": f"{origin.latitude:.6f},{origin.longitude:.6f}"},
            to=f"{destination.latitude:.6f},{destination.longitude:.6f}",
            policy="LEAST_TIME,REAL_TRAFFIC",
        )
        route = result["routes"][0]
        distance = float(route["distance"])
        duration = float(route["duration"]) * 60
        coordinates = route["polyline"]
        if not (isfinite(distance) and isfinite(duration) and distance >= 0 and duration >= 0):
            raise ValueError("Invalid distance or duration")
        if not isinstance(coordinates, list) or len(coordinates) < 4 or len(coordinates) % 2:
            raise ValueError("Invalid polyline")
        points = [_point(*coordinates[:2])]
        for offset in range(2, len(coordinates), 2):
            previous = points[-1]
            latitude = previous.latitude + Decimal(str(coordinates[offset])).scaleb(-6)
            longitude = previous.longitude + Decimal(str(coordinates[offset + 1])).scaleb(-6)
            points.append(_point(latitude, longitude))
        if len(points) > 3000:
            stride = ceil((len(points) - 1) / 2999)
            points = [*points[:-1:stride], points[-1]]
        return DriverRoadLegResponse(
            provider="TENCENT",
            destination=destination,
            destination_source="TENCENT_GEOCODE" if geocoded else task.coordinate_source,
            points=points,
            distance_meters=round(distance),
            duration_seconds=ceil(duration),
            estimated_arrival_at=departure + timedelta(seconds=ceil(duration)) if position is not None else None,
        )
    except (ArithmeticError, ValueError, KeyError, TypeError, IndexError):
        raise BusinessError("腾讯道路服务返回的数据无法解析", 503, "MAP_PROVIDER_RESPONSE_INVALID") from None
