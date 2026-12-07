"""Identity fixtures shared by API tests: a seeded default user/workspace and login helpers."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker

from app.core.security import hash_password
from app.models.identity import User, Workspace, WorkspaceMember

DEFAULT_EMAIL = "owner@example.com"
DEFAULT_PASSWORD = "correct-horse-battery-staple"
DEFAULT_USER_ID = UUID("11111111-1111-4111-8111-111111111111")
DEFAULT_WORKSPACE_ID = UUID("22222222-2222-4222-8222-222222222222")
SECOND_PASSWORD = "another-long-passphrase-42"

_HASH_CACHE: dict[str, str] = {}


def _hash(password: str) -> str:
    if password not in _HASH_CACHE:
        _HASH_CACHE[password] = hash_password(password)
    return _HASH_CACHE[password]


async def seed_identity(
    engine: AsyncEngine,
    *,
    email: str = DEFAULT_EMAIL,
    password: str = DEFAULT_PASSWORD,
    user_id: UUID = DEFAULT_USER_ID,
    workspace_id: UUID = DEFAULT_WORKSPACE_ID,
    role: str = "owner",
) -> None:
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    async with sessions() as session:
        session.add(
            User(
                id=user_id,
                email=email,
                password_hash=_hash(password),
                email_verified_at=datetime.now(UTC),  # seeded accounts are confirmed
            )
        )
        session.add(
            Workspace(
                id=workspace_id,
                name="Test workspace",
                slug=f"t-{workspace_id.hex[:12]}",
                is_personal=True,
            )
        )
        await session.flush()
        session.add(WorkspaceMember(workspace_id=workspace_id, user_id=user_id, role=role))
        await session.commit()


def login(client: TestClient, email: str = DEFAULT_EMAIL, password: str = DEFAULT_PASSWORD) -> Any:
    response = client.post(
        "/api/v1/auth/login",
        json={"email": email, "password": password},
        headers={"X-DataPilot-Client": "web"},
    )
    assert response.status_code == 200, response.text
    return response.json()


def register(client: TestClient, email: str, password: str = SECOND_PASSWORD) -> Any:
    response = client.post(
        "/api/v1/auth/register",
        json={"email": email, "password": password},
        headers={"X-DataPilot-Client": "web"},
    )
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["verification_required"] is False
    return body["session"]
