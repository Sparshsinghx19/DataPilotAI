"""Operator commands. Run from ``apps/api``::

    uv run python -m app.cli grant-legacy --email owner@example.com [--role owner]
    uv run python -m app.cli reindex-all [--workspace <uuid>]

``grant-legacy`` is the explicit authorisation step for data created before multi-tenancy
(migration 0004 parks it in a member-less legacy workspace). ``reindex-all`` rebuilds vectors
so they carry ``workspace_id``; stop the API first (local ChromaDB allows one writer).
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from uuid import UUID

from sqlalchemy import select, update

from app.core.config import get_settings
from app.core.logging import configure_logging
from app.db.postgres import create_db_engine, create_session_factory
from app.models.identity import LEGACY_WORKSPACE_ID, User, Workspace, WorkspaceMember
from app.models.knowledge import KnowledgeConversation, KnowledgeDocument


async def grant_legacy(email: str, role: str) -> int:
    settings = get_settings()
    engine = create_db_engine(settings)
    sessions = create_session_factory(engine)
    try:
        async with sessions() as session:
            if await session.get(Workspace, LEGACY_WORKSPACE_ID) is None:
                print("No legacy workspace exists (the database had no pre-tenancy data).")
                return 1
            user = await session.scalar(select(User).where(User.email == email.strip().lower()))
            if user is None:
                print("No user with that email. Register the account first.")
                return 1
            member = await session.get(WorkspaceMember, (LEGACY_WORKSPACE_ID, user.id))
            if member is None:
                session.add(
                    WorkspaceMember(workspace_id=LEGACY_WORKSPACE_ID, user_id=user.id, role=role)
                )
            else:
                member.role = role
            claimed = 0
            if role == "owner":
                # Conversations are creator-private; pre-tenancy ones have no creator, so the
                # explicitly authorised owner takes them over (otherwise nobody could see them).
                result = await session.execute(
                    update(KnowledgeConversation)
                    .where(
                        KnowledgeConversation.workspace_id == LEGACY_WORKSPACE_ID,
                        KnowledgeConversation.created_by_user_id.is_(None),
                    )
                    .values(created_by_user_id=user.id)
                )
                claimed = int(getattr(result, "rowcount", 0) or 0)
            await session.commit()
            print(
                f"Granted {role} on the legacy workspace to user {user.id} "
                f"({claimed} unowned conversation(s) assigned)."
            )
            return 0
    finally:
        await engine.dispose()


async def reindex_all(workspace: UUID | None) -> int:
    from app.knowledge.runtime import build_knowledge_runtime

    settings = get_settings()
    engine = create_db_engine(settings)
    sessions = create_session_factory(engine)
    runtime = build_knowledge_runtime(
        settings, sessions, use_configured_llm=False, inline_ingestion=True
    )
    try:
        async with sessions() as session:
            query = select(KnowledgeDocument.id).where(
                KnowledgeDocument.status.in_(("indexed", "failed"))
            )
            if workspace is not None:
                query = query.where(KnowledgeDocument.workspace_id == workspace)
            ids = list(await session.scalars(query.order_by(KnowledgeDocument.created_at)))
            if ids:
                await session.execute(
                    update(KnowledgeDocument)
                    .where(KnowledgeDocument.id.in_(ids))
                    .values(status="uploaded", error_code=None, error_stage=None)
                )
                await session.commit()
        failed = 0
        for document_id in ids:
            await runtime.runner.submit(document_id)
            async with sessions() as session:
                status = await session.scalar(
                    select(KnowledgeDocument.status).where(KnowledgeDocument.id == document_id)
                )
            failed += status != "indexed"
            print(f"{document_id}: {status}")
        print(f"Re-indexed {len(ids) - failed}/{len(ids)} documents.")
        return 0 if failed == 0 else 2
    finally:
        await runtime.aclose()
        await engine.dispose()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.cli")
    commands = parser.add_subparsers(dest="command", required=True)
    grant = commands.add_parser("grant-legacy", help="Grant a user access to legacy data")
    grant.add_argument("--email", required=True)
    grant.add_argument("--role", default="owner", choices=["owner", "admin", "member", "viewer"])
    reindex = commands.add_parser("reindex-all", help="Rebuild workspace-scoped vectors")
    reindex.add_argument("--workspace", type=UUID, default=None)
    args = parser.parse_args(argv)

    configure_logging(get_settings())
    if args.command == "grant-legacy":
        return asyncio.run(grant_legacy(args.email, args.role))
    return asyncio.run(reindex_all(args.workspace))


if __name__ == "__main__":
    sys.exit(main())
