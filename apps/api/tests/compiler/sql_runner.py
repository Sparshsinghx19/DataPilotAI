"""Runs generated PostgreSQL artifacts against a live server inside a throwaway schema."""

from __future__ import annotations

import csv
import io
import json
import re
import uuid
from typing import Any

import asyncpg  # type: ignore[import-untyped]

from app.core.config import Settings


def _dsn(settings: Settings) -> str:
    password = settings.postgres_password.get_secret_value() if settings.postgres_password else ""
    return (
        f"postgresql://{settings.postgres_user}:{password}@{settings.postgres_host}:"
        f"{settings.postgres_port}/{settings.postgres_db}"
    )


def strip_psql(script: str) -> str:
    """Remove psql meta-commands (\\set, \\copy) that a driver cannot execute."""
    return "\n".join(line for line in script.splitlines() if not line.startswith("\\"))


async def run_sql(
    settings: Settings,
    pipeline_sql: str,
    load_sql: str,
    csv_text: str,
    *,
    setup: str = "",
) -> dict[str, Any]:
    """Create a scratch schema, load the CSV like load_input.sql would, run pipeline.sql, and
    return output rows, rejected rows and a failure message (or None)."""
    schema = f"dp_test_{uuid.uuid4().hex[:12]}"
    conn = await asyncpg.connect(_dsn(settings))
    notices: list[str] = []
    conn.add_log_listener(lambda _c, message: notices.append(str(message.message)))
    try:
        await conn.execute(f'CREATE SCHEMA "{schema}"; SET search_path = "{schema}"')
        if setup:
            await conn.execute(setup)
        await conn.execute(strip_psql(load_sql))
        reader = csv.reader(io.StringIO(csv_text))
        header = next(reader)
        records = [
            tuple(None if v == "" else v for v in (row or [""] * len(header))) for row in reader
        ]
        # COPY semantics: unquoted empty -> NULL; rows inserted in file order (identity order).
        await conn.copy_records_to_table(
            "dp_input", records=records, columns=header, schema_name=schema
        )
        failure = None
        try:
            await conn.execute(strip_psql(pipeline_sql))
        except asyncpg.PostgresError as exc:
            failure = str(exc)
            await conn.execute("ROLLBACK")
        out = []
        rej = []
        tables = {
            r["table_name"]
            for r in await conn.fetch(
                "SELECT table_name FROM information_schema.tables WHERE table_schema = $1", schema
            )
        }
        if "dp_output" in tables:
            out = [dict(r) for r in await conn.fetch("SELECT * FROM dp_output")]
        if "dp_rejected" in tables:
            rej = [
                {**dict(r), "record": json.loads(r["record"])}
                for r in await conn.fetch("SELECT * FROM dp_rejected ORDER BY input_row")
            ]
        if "dp_rejected" in tables:
            for r in rej:
                r["original_record"] = json.loads(r["original_record"])
        summary = next(
            (json.loads(n.split(" ", 1)[1]) for n in notices if n.startswith("datapilot_summary ")),
            None,
        )
        return {
            "output": out,
            "rejected": rej,
            "failure": failure,
            "schema": schema,
            "summary": summary,
        }
    finally:
        await conn.execute(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE')
        await conn.close()


def valid_identifier(name: str) -> bool:
    return bool(re.fullmatch(r"[A-Za-z_][A-Za-z0-9_ ]*", name))
