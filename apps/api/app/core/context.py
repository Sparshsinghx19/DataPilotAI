"""Request principals passed from the API layer into services (framework-agnostic)."""

from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID

WRITER_ROLES = frozenset({"owner", "admin", "member"})


@dataclass(frozen=True)
class Principal:
    user_id: UUID
    session_id: UUID


@dataclass(frozen=True)
class WorkspaceContext:
    """The authorised (user, workspace, role) triple. Every tenant service requires one."""

    workspace_id: UUID
    user_id: UUID
    role: str

    @property
    def can_write(self) -> bool:
        return self.role in WRITER_ROLES
