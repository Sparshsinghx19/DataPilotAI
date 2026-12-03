"""Aggregate router for API v1. Register each feature module's router here."""

from fastapi import APIRouter

from app.api.v1.routes import (
    alerts,
    auth,
    datasets,
    documents,
    executions,
    health,
    knowledge,
    operations,
    pipelines,
    schedules,
    workspace,
)

api_router = APIRouter()
api_router.include_router(health.router)
api_router.include_router(auth.router)
api_router.include_router(datasets.router)
api_router.include_router(documents.router)
api_router.include_router(knowledge.router)
api_router.include_router(workspace.router)
api_router.include_router(pipelines.router)
api_router.include_router(executions.router)
api_router.include_router(operations.router)
api_router.include_router(schedules.router)
api_router.include_router(alerts.router)
