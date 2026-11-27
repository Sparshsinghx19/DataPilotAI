"""Tests for the database session lifecycle dependency."""

import asyncio
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import Request
from fastapi.testclient import TestClient

from app.api.deps import DbSessionDep, get_db_session
from tests.conftest import make_settings


def test_get_db_session_commits_on_clean_exit() -> None:
    async def _test() -> None:
        mock_session = AsyncMock()
        mock_factory = MagicMock()
        mock_factory.return_value.__aenter__.return_value = mock_session
        mock_factory.return_value.__aexit__.return_value = None

        mock_request = MagicMock(spec=Request)
        mock_request.app.state.session_factory = mock_factory

        session_generator = get_db_session(mock_request)
        session = await anext(session_generator)
        assert session is mock_session

        with pytest.raises(StopAsyncIteration):
            await anext(session_generator)

        mock_session.commit.assert_awaited_once()
        mock_session.rollback.assert_not_awaited()

    asyncio.run(_test())


def test_get_db_session_rolls_back_on_exception() -> None:
    async def _test() -> None:
        mock_session = AsyncMock()
        mock_factory = MagicMock()
        mock_factory.return_value.__aenter__.return_value = mock_session
        mock_factory.return_value.__aexit__.return_value = None

        mock_request = MagicMock(spec=Request)
        mock_request.app.state.session_factory = mock_factory

        session_generator = get_db_session(mock_request)
        session = await anext(session_generator)
        assert session is mock_session

        with pytest.raises(RuntimeError, match="Simulated error"):
            await session_generator.athrow(RuntimeError("Simulated error"))

        mock_session.rollback.assert_awaited_once()
        mock_session.commit.assert_not_awaited()

    asyncio.run(_test())


def test_db_session_dependency_in_endpoint() -> None:
    from app.main import create_app

    mock_session = AsyncMock()

    app = create_app(make_settings())

    @app.get("/test/db")
    async def sample_db_route(session: DbSessionDep) -> dict[str, str]:
        return {"status": "connected"}

    app.dependency_overrides[get_db_session] = lambda: mock_session

    with TestClient(app) as client:
        response = client.get("/test/db")
        assert response.status_code == 200
        assert response.json() == {"status": "connected"}
