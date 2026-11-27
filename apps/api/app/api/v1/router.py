"""Aggregate router for API v1. Register each feature module's router here."""

from fastapi import APIRouter

from app.api.v1.routes import datasets, documents, health, knowledge

api_router = APIRouter()
api_router.include_router(health.router)
api_router.include_router(datasets.router)
api_router.include_router(documents.router)
api_router.include_router(knowledge.router)
