"""Database models registration (imported by Alembic's env.py for autogenerate/metadata)."""

from app.db.base import Base
from app.models.artifact import PipelineArtifact
from app.models.dataset import Dataset
from app.models.identity import AuthSession, EmailToken, User, Workspace, WorkspaceMember
from app.models.knowledge import (
    DocumentChunk,
    KnowledgeConversation,
    KnowledgeDocument,
    KnowledgeMessage,
)
from app.models.pipeline import Pipeline, PipelineVersion
from app.models.usage import LLMUsageEvent

__all__ = [
    "AuthSession",
    "Base",
    "Dataset",
    "DocumentChunk",
    "EmailToken",
    "KnowledgeConversation",
    "KnowledgeDocument",
    "KnowledgeMessage",
    "LLMUsageEvent",
    "Pipeline",
    "PipelineArtifact",
    "PipelineVersion",
    "User",
    "Workspace",
    "WorkspaceMember",
]
