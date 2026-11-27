"""Database models registration (imported by Alembic's env.py for autogenerate/metadata)."""

from app.db.base import Base
from app.models.dataset import Dataset
from app.models.knowledge import (
    DocumentChunk,
    KnowledgeConversation,
    KnowledgeDocument,
    KnowledgeMessage,
)

__all__ = [
    "Base",
    "Dataset",
    "DocumentChunk",
    "KnowledgeConversation",
    "KnowledgeDocument",
    "KnowledgeMessage",
]
