"""Tests for Alembic configuration, metadata registration, and migrations."""

from io import StringIO
from pathlib import Path

from alembic.config import Config
from alembic.script import ScriptDirectory

from alembic import command
from app.models import Base


def get_alembic_config() -> Config:
    api_dir = Path(__file__).resolve().parents[1]
    ini_path = api_dir / "alembic.ini"
    cfg = Config(str(ini_path))
    cfg.set_main_option("script_location", str(api_dir / "alembic"))
    return cfg


def test_alembic_config_points_to_valid_script_location() -> None:
    cfg = get_alembic_config()
    script_dir = ScriptDirectory.from_config(cfg)
    assert script_dir is not None
    assert Path(script_dir.dir).is_dir()


def test_alembic_metadata_contains_datasets_table() -> None:
    assert "datasets" in Base.metadata.tables
    table = Base.metadata.tables["datasets"]
    col_names = {col.name for col in table.columns}
    expected_cols = {
        "id",
        "name",
        "original_filename",
        "storage_key",
        "file_extension",
        "content_type",
        "file_size_bytes",
        "checksum_sha256",
        "row_count",
        "column_count",
        "schema_metadata",
        "quality_metadata",
        "created_at",
        "updated_at",
    }
    assert expected_cols.issubset(col_names)


def test_migration_revisions_discoverable_and_valid() -> None:
    cfg = get_alembic_config()
    script_dir = ScriptDirectory.from_config(cfg)
    head_rev = script_dir.get_current_head()
    assert head_rev == "0015"

    for rev, down in (
        ("0015", "0014"),
        ("0014", "0013"),
        ("0013", "0012"),
        ("0012", "0011"),
        ("0011", "0010"),
        ("0010", "0009"),
        ("0009", "0008"),
        ("0008", "0007"),
        ("0007", "0006"),
        ("0006", "0005"),
        ("0005", "0004"),
        ("0004", "0003"),
        ("0003", "0002"),
    ):
        script = script_dir.get_revision(rev)
        assert script is not None
        assert script.down_revision == down

    knowledge = script_dir.get_revision("0002")
    assert knowledge is not None
    assert knowledge.down_revision == "0001"

    revision = script_dir.get_revision("0001")
    assert revision is not None
    assert revision.down_revision is None
    assert hasattr(revision.module, "upgrade")
    assert hasattr(revision.module, "downgrade")
    assert callable(revision.module.upgrade)
    assert callable(revision.module.downgrade)


def test_alembic_offline_upgrade_and_downgrade_sql() -> None:
    upgrade_buffer = StringIO()
    cfg = get_alembic_config()
    cfg.stdout = upgrade_buffer

    command.upgrade(cfg, "head", sql=True)
    upgrade_out = upgrade_buffer.getvalue()
    assert "CREATE TABLE datasets" in upgrade_out
    assert "storage_key VARCHAR(512)" in upgrade_out
    assert "JSONB" in upgrade_out
    assert "ix_datasets_name" in upgrade_out
    for table in (
        "knowledge_documents",
        "document_chunks",
        "knowledge_conversations",
        "knowledge_messages",
    ):
        assert f"CREATE TABLE {table}" in upgrade_out
    assert "uq_knowledge_documents_checksum_sha256" in upgrade_out
    assert "ON DELETE CASCADE" in upgrade_out
    assert "ck_knowledge_documents_status_valid" in upgrade_out
    for table in ("users", "workspaces", "workspace_members", "auth_sessions", "email_tokens"):
        assert f"CREATE TABLE {table}" in upgrade_out
    assert "CREATE TABLE llm_usage_events" in upgrade_out
    assert "CREATE TABLE pipeline_versions" in upgrade_out
    assert "ck_pipeline_versions_schema_source_has_no_dataset" in upgrade_out
    assert "CREATE TABLE pipeline_validation_reports" in upgrade_out
    for table in (
        "pipeline_schedules",
        "pipeline_schedule_occurrences",
        "operational_alerts",
        "monitoring_rules",
        "service_heartbeats",
    ):
        assert f"CREATE TABLE {table}" in upgrade_out
    assert "uq_schedule_occurrences_due" in upgrade_out
    assert "uq_pipeline_executions_occurrence" in upgrade_out
    # Tenancy enforcement: per-workspace dedupe and same-workspace composite foreign keys.
    assert "uq_knowledge_documents_workspace_checksum" in upgrade_out
    assert "DROP CONSTRAINT uq_knowledge_documents_checksum_sha256" in upgrade_out
    assert "fk_document_chunks_workspace_document" in upgrade_out
    assert "fk_knowledge_messages_workspace_conversation" in upgrade_out
    assert "ALTER COLUMN workspace_id SET NOT NULL" in upgrade_out

    downgrade_buffer = StringIO()
    cfg.stdout = downgrade_buffer
    command.downgrade(cfg, "0012:base", sql=True)
    downgrade_out = downgrade_buffer.getvalue()
    assert "DROP TABLE datasets" in downgrade_out
    assert "DROP TABLE knowledge_messages" in downgrade_out
    assert "DROP TABLE knowledge_documents" in downgrade_out
    assert "DROP INDEX ix_datasets_name" in downgrade_out
