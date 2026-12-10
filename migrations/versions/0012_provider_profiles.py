"""provider profiles replacing provider_config inheritance and named secrets

Revision ID: 0012
Revises: 0011
Create Date: 2026-12-10

"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0012"
down_revision = "0011"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "provider_profiles",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "account_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("accounts.id"), nullable=False
        ),
        sa.Column("name", sa.String, nullable=False),
        sa.Column("is_default", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column("stt_provider", sa.String, nullable=True),
        sa.Column("stt_model", sa.String, nullable=True),
        sa.Column("stt_api_key_ciphertext", sa.Text, nullable=True),
        sa.Column("stt_base_url", sa.String, nullable=True),
        sa.Column("tts_provider", sa.String, nullable=True),
        sa.Column("tts_voice_id", sa.String, nullable=True),
        sa.Column("tts_api_key_ciphertext", sa.Text, nullable=True),
        sa.Column("tts_base_url", sa.String, nullable=True),
        sa.Column("llm_call_provider", sa.String, nullable=True),
        sa.Column("llm_call_model", sa.String, nullable=True),
        sa.Column("llm_call_api_key_ciphertext", sa.Text, nullable=True),
        sa.Column("llm_call_base_url", sa.String, nullable=True),
        sa.Column("llm_summary_provider", sa.String, nullable=True),
        sa.Column("llm_summary_model", sa.String, nullable=True),
        sa.Column("llm_summary_api_key_ciphertext", sa.Text, nullable=True),
        sa.Column("llm_summary_base_url", sa.String, nullable=True),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.UniqueConstraint("account_id", "name"),
    )
    op.create_index("ix_provider_profiles_account_id", "provider_profiles", ["account_id"])

    op.add_column("jobs", sa.Column("provider_profile_id", postgresql.UUID(as_uuid=True), nullable=True))
    op.create_foreign_key(
        "fk_jobs_provider_profile_id", "jobs", "provider_profiles", ["provider_profile_id"], ["id"]
    )
    op.create_index("ix_jobs_provider_profile_id", "jobs", ["provider_profile_id"])

    op.drop_column("accounts", "provider_config")
    op.drop_column("organizations", "provider_config")
    op.drop_column("jobs", "provider_config")

    op.drop_index("ix_secrets_account_id", table_name="secrets")
    op.drop_table("secrets")


def downgrade() -> None:
    op.create_table(
        "secrets",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "account_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("accounts.id"), nullable=False
        ),
        sa.Column("name", sa.String, nullable=False),
        sa.Column("ciphertext", sa.Text, nullable=False),
        sa.Column("last4", sa.String, nullable=False),
        sa.Column("key_version", sa.SmallInteger, nullable=False, server_default="1"),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.UniqueConstraint("account_id", "name"),
    )
    op.create_index("ix_secrets_account_id", "secrets", ["account_id"])

    op.add_column("jobs", sa.Column("provider_config", sa.JSON(), nullable=True))
    op.add_column("organizations", sa.Column("provider_config", sa.JSON(), nullable=True))
    op.add_column("accounts", sa.Column("provider_config", sa.JSON(), nullable=True))

    op.drop_index("ix_jobs_provider_profile_id", table_name="jobs")
    op.drop_constraint("fk_jobs_provider_profile_id", "jobs", type_="foreignkey")
    op.drop_column("jobs", "provider_profile_id")

    op.drop_index("ix_provider_profiles_account_id", table_name="provider_profiles")
    op.drop_table("provider_profiles")
