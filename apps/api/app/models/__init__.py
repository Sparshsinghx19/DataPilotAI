"""Database models registration (imported by Alembic's env.py for autogenerate/metadata)."""

from app.db.base import Base
from app.models.artifact import PipelineArtifact
from app.models.dataset import Dataset
from app.models.execution import (
    PipelineApproval,
    PipelineExecution,
    PipelineReviewResolution,
)
from app.models.identity import AuthSession, EmailToken, User, Workspace, WorkspaceMember
from app.models.knowledge import (
    DocumentChunk,
    KnowledgeConversation,
    KnowledgeDocument,
    KnowledgeMessage,
)
from app.models.pipeline import Pipeline, PipelineVersion
from app.models.usage import LLMUsageEvent
from app.models.validation import PipelineValidationReport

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
    "PipelineApproval",
    "PipelineArtifact",
    "PipelineExecution",
    "PipelineReviewResolution",
    "PipelineValidationReport",
    "PipelineVersion",
    "User",
    "Workspace",
    "WorkspaceMember",
]
