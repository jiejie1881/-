from pathlib import Path

from alembic.script import ScriptDirectory
from alembic.util.exc import CommandError
from fastapi import Depends, FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from app.api.auth_dependencies import CurrentUser, require_admin
from app.api.dependencies import DbSession
from app.api.driver.router import router as driver_router
from app.api.exception_handlers import register_exception_handlers
from app.api.v1.endpoints.auth import router as auth_router
from app.api.v1.router import api_router
from app.core.config import get_settings
from app.core.observability import install_telemetry
from app.services.delivery_proof_service import DeliveryProofService

settings = get_settings()

app = FastAPI(title=settings.app_name,
              docs_url="/docs" if settings.api_docs_enabled else None,
              redoc_url="/redoc" if settings.api_docs_enabled else None,
              openapi_url="/openapi.json" if settings.api_docs_enabled else None)
register_exception_handlers(app)
install_telemetry(app)
app.include_router(auth_router, prefix=settings.api_v1_prefix)
app.include_router(api_router, prefix=settings.api_v1_prefix)
app.include_router(driver_router)
@app.get("/uploads/delivery-proofs/{filename}", include_in_schema=False)
def legacy_proof_image(filename: str, db: DbSession, actor: CurrentUser):
    # Preserve stored URLs, but never expose receipt files through public StaticFiles.
    path, content_type = DeliveryProofService(db).image(actor, filename=filename)
    return FileResponse(path, media_type=content_type, headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})


@app.get("/health", tags=["system"])
def health_check() -> dict[str, str]:
    return {"status": "ok"}

@app.get('/health/ready',tags=['system'])
def readiness(db: DbSession):
    try:
        db.execute(text('SELECT 1'))
    except SQLAlchemyError:
        db.rollback()
        return JSONResponse(status_code=503,content={'status':'not_ready','database':'unavailable'})
    if settings.app_environment == 'production':
        try:
            expected = set(ScriptDirectory(str(Path(__file__).resolve().parents[1] / 'alembic')).get_heads())
            actual = set(db.execute(text('SELECT version_num FROM alembic_version')).scalars())
        except (SQLAlchemyError, CommandError, OSError):
            db.rollback()
            return JSONResponse(status_code=503, content={'status':'not_ready','database':'available','schema':'unavailable'})
        if actual != expected:
            return JSONResponse(status_code=503, content={'status':'not_ready', 'database':'available', 'schema':'mismatch'})
    return {'status':'ready','database':'available'}


def _agent_probe() -> dict[str, str]:
    """One minimal paid call that distinguishes the failure classes on demand.

    Never returns or logs the configured API key; the upstream response body is
    reduced to an error class and a short sanitized detail.
    """
    import asyncio
    from uuid import uuid4

    from app.agent.exceptions import (
        AgentModelConfigurationError,
        AgentModelConnectionError,
        AgentModelResponseError,
        AgentModelTimeoutError,
    )
    from app.agent.langchain_client import LangChainModelClient
    from app.agent.model_types import AgentMessageRole, AgentModelMessage

    tool = {
        "type": "function",
        "function": {
            "name": "ping",
            "description": "health probe",
            "parameters": {"type": "object", "properties": {"ok": {"type": "boolean"}}, "required": ["ok"]},
        },
    }
    client = LangChainModelClient(settings=settings, max_output_tokens=32,
                                  operation_id=f"health-probe:{uuid4().hex}")
    message = AgentModelMessage(role=AgentMessageRole.USER, content="请调用 ping 工具，ok=true")
    try:
        asyncio.run(client.chat([message], [tool]))
    except AgentModelConfigurationError as exc:
        text = str(exc)
        if "预算" in text:
            return {"error_code": "BUDGET_DENIED", "detail": "模型预算保护拒绝，未发生模型调用"}
        return {"error_code": "CONFIG_MISSING", "detail": text[:200]}
    except AgentModelConnectionError:
        return {"error_code": "SERVICE_UNAVAILABLE", "detail": "无法连接模型服务"}
    except AgentModelTimeoutError:
        return {"error_code": "SERVICE_UNAVAILABLE", "detail": "模型服务调用超时"}
    except AgentModelResponseError as exc:
        text = str(exc)
        if "认证失败" in text or "AGENT_API_KEY" in text:
            return {"error_code": "AUTH_FAILED", "detail": text[:200]}
        if "不存在或不可用" in text or "AGENT_MODEL" in text:
            return {"error_code": "MODEL_NOT_FOUND", "detail": text[:200]}
        if "接口不存在" in text:
            return {"error_code": "SERVICE_UNAVAILABLE", "detail": text[:200]}
        if "无效工具参数" in text:
            return {"error_code": "TOOL_CALLING_UNSUPPORTED", "detail": text[:200]}
        return {"error_code": "SERVICE_UNAVAILABLE", "detail": text[:200]}
    return {"error_code": "READY", "detail": "模型调用与工具调用成功"}


@app.get('/health/agent', tags=['system'])
def agent_readiness(probe: bool = False):
    """Configuration readiness never implies a successful paid model call."""
    import importlib.util

    from app.agent.model_client import OpenAICompatibleModelClient

    provider = (settings.agent_provider or '').strip()
    dependencies = {name: importlib.util.find_spec(name) is not None
                    for name in ('langchain', 'langgraph', 'chromadb')}
    if not provider or not settings.agent_model or not settings.agent_api_key:
        config_code = 'CONFIG_MISSING'
    elif provider not in OpenAICompatibleModelClient.SUPPORTED_PROVIDERS:
        config_code = 'PROVIDER_MISMATCH'
    else:
        config_code = 'READY'
    dependency_code = 'DEPENDENCY_MISSING' if not all(dependencies.values()) else 'READY'
    error_code = config_code if config_code != 'READY' else dependency_code
    payload = {
        'status': 'configured' if error_code == 'READY' else 'not_ready',
        'error_code': error_code,
        'model_configured': config_code == 'READY',
        'model_call': 'NOT_RUN',
        'dependencies': dependencies,
        'graph_execution': 'NOT_RUN',
        'mcp_connection': 'NOT_RUN',
        'rag_retrieval': 'NOT_RUN',
        'memory_enabled': settings.agent_memory_enabled,
        'langsmith_enabled': settings.langsmith_tracing,
    }
    if probe and error_code == 'READY':
        outcome = _agent_probe()
        payload['probe'] = outcome
        payload['model_call'] = 'PASS' if outcome['error_code'] == 'READY' else outcome['error_code']
        if outcome['error_code'] != 'READY':
            payload['status'] = 'not_ready'
            payload['error_code'] = outcome['error_code']
    return JSONResponse(status_code=200 if payload['status'] == 'configured' else 503, content=payload)


@app.get('/api/v1/system/metrics', dependencies=[Depends(require_admin)], include_in_schema=False)
def http_metrics(request: Request):
    return request.app.state.http_metrics.snapshot()
