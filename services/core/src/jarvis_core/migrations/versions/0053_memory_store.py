"""The memory store (Phase 13 slice 13.1a, ADR 0046, issue #632).

``memory_items`` (sealed, bi-temporal, superseded never edited),
``memory_entities``, ``memory_links`` (typed same-owner keys at both ends),
``memory_terms`` (a keyed keyword index), ``memory_settings`` (memory off by
default) and ``memory_events``. ``messages.pasted`` and
``tasks.off_the_record`` feed the write gate. ``UNIQUE (owner_id, id)`` on
commitments, decisions and people lets memory rows point at them only
within one owner (#401). Deletion receipts gain the ``memory`` service.

Revision ID: 0053
Revises: 0052
Create Date: 2026-12-15
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0053"
down_revision: str | None = "0052"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


def _one_of(*columns: str) -> str:
    terms = (f"(CASE WHEN {c} IS NULL THEN 0 ELSE 1 END)" for c in columns)
    return " + ".join(terms) + " = 1"


_SERVICES_OLD = _in("service", ("google",))
_SERVICES_NEW = _in("service", ("google", "memory"))
_REVOCATION_OLD = _in("revocation", ("revoked", "failed", "not_configured"))
_REVOCATION_NEW = _in(
    "revocation", ("revoked", "failed", "not_configured", "not_applicable")
)


def _receipt_checks(services: str, revocation: str) -> None:
    for name in ("service_valid", "revocation_valid"):
        op.drop_constraint(
            op.f(f"ck_deletion_receipts_{name}"), "deletion_receipts", type_="check"
        )
    op.create_check_constraint(
        op.f("ck_deletion_receipts_service_valid"), "deletion_receipts", services
    )
    op.create_check_constraint(
        op.f("ck_deletion_receipts_revocation_valid"), "deletion_receipts", revocation
    )


def upgrade() -> None:
    # Memory rows point at these by (owner_id, id) (#401).
    op.create_unique_constraint(
        "uq_commitments_owner_id_id", "commitments", ["owner_id", "id"]
    )
    op.create_unique_constraint(
        "uq_decisions_owner_id_id", "decisions", ["owner_id", "id"]
    )
    op.create_unique_constraint("uq_people_owner_id_id", "people", ["owner_id", "id"])
    op.create_table(
        "memory_items",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("owner_id", sa.UUID(), nullable=False),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("why", sa.Text(), nullable=True),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("trust", sa.String(length=16), nullable=False),
        sa.Column("importance", sa.Integer(), server_default="3", nullable=False),
        sa.Column(
            "sensitivity", sa.String(length=16), server_default="normal", nullable=False
        ),
        sa.Column(
            "topic", sa.String(length=16), server_default="general", nullable=False
        ),
        sa.Column("valid_from", sa.Date(), nullable=True),
        sa.Column("valid_to", sa.Date(), nullable=True),
        sa.Column(
            "recorded_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("retired_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("supersedes_id", sa.UUID(), nullable=True),
        sa.Column(
            "source_refs", postgresql.JSONB(astext_type=sa.Text()), nullable=False
        ),
        sa.Column("last_recalled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("recall_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            _in(
                "kind",
                (
                    "fact",
                    "preference",
                    "goal",
                    "idea",
                    "decision",
                    "thinking",
                    "routine",
                    "skill",
                    "constraint",
                    "profile_note",
                ),
            ),
            name=op.f("ck_memory_items_kind_valid"),
        ),
        sa.CheckConstraint(
            _in("sensitivity", ("normal", "personal", "sensitive")),
            name=op.f("ck_memory_items_sensitivity_valid"),
        ),
        sa.CheckConstraint(
            _in("status", ("active", "suggested", "superseded")),
            name=op.f("ck_memory_items_status_valid"),
        ),
        sa.CheckConstraint(
            _in("topic", ("general", "work", "health", "relationships", "finances")),
            name=op.f("ck_memory_items_topic_valid"),
        ),
        sa.CheckConstraint(
            _in("trust", ("owner_said", "owner_confirmed", "owner_edited", "derived")),
            name=op.f("ck_memory_items_trust_valid"),
        ),
        sa.CheckConstraint(
            "importance BETWEEN 1 AND 5", name=op.f("ck_memory_items_importance_valid")
        ),
        sa.CheckConstraint(
            "valid_to IS NULL OR valid_from IS NULL OR valid_to >= valid_from",
            name=op.f("ck_memory_items_valid_range"),
        ),
        sa.CheckConstraint(
            "trust NOT IN ('owner_said', 'owner_edited') OR ("
            "jsonb_typeof(source_refs) = 'array' "
            "AND jsonb_array_length(source_refs) > 0 "
            "AND NOT jsonb_path_exists(source_refs, "
            '\'$[*] ? (@.type() != "string" || !(@ like_regex '
            '"^(user|message|capture):[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-'
            "[0-9a-f]{4}-[0-9a-f]{12}$\"))'))",
            name=op.f("ck_memory_items_owner_trust_sources"),
        ),
        sa.CheckConstraint(
            "trust <> 'derived' OR status <> 'active'",
            name=op.f("ck_memory_items_derived_not_active"),
        ),
        sa.ForeignKeyConstraint(
            ["owner_id", "supersedes_id"],
            ["memory_items.owner_id", "memory_items.id"],
            name="fk_memory_items_supersedes_same_owner",
        ),
        sa.ForeignKeyConstraint(
            ["owner_id"],
            ["users.id"],
            name=op.f("fk_memory_items_owner_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_memory_items")),
        sa.UniqueConstraint("owner_id", "id", name="uq_memory_items_owner_id_id"),
    )
    op.create_index(
        op.f("ix_memory_items_owner_id"), "memory_items", ["owner_id"], unique=False
    )
    op.create_index(
        "ix_memory_items_owner_id_supersedes_id",
        "memory_items",
        ["owner_id", "supersedes_id"],
        unique=False,
    )
    op.create_index(
        "ix_memory_items_owner_status_kind",
        "memory_items",
        ["owner_id", "status", "kind"],
        unique=False,
    )
    op.create_table(
        "memory_settings",
        sa.Column("owner_id", sa.UUID(), nullable=False),
        sa.Column(
            "enabled", sa.Boolean(), server_default=sa.text("false"), nullable=False
        ),
        sa.Column(
            "auto_save", sa.Boolean(), server_default=sa.text("true"), nullable=False
        ),
        sa.Column(
            "topics_off",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "digest", sa.String(length=8), server_default="evening", nullable=False
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            _in("digest", ("evening", "off")),
            name=op.f("ck_memory_settings_digest_valid"),
        ),
        sa.ForeignKeyConstraint(
            ["owner_id"],
            ["users.id"],
            name=op.f("fk_memory_settings_owner_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("owner_id", name=op.f("pk_memory_settings")),
    )
    op.create_table(
        "memory_entities",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("owner_id", sa.UUID(), nullable=False),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("name_hash", sa.String(length=80), nullable=False),
        sa.Column("aliases", sa.Text(), nullable=True),
        sa.Column("person_id", sa.UUID(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            _in(
                "kind",
                (
                    "person",
                    "project",
                    "business",
                    "organisation",
                    "place",
                    "topic",
                    "idea",
                ),
            ),
            name=op.f("ck_memory_entities_kind_valid"),
        ),
        sa.ForeignKeyConstraint(
            ["owner_id", "person_id"],
            ["people.owner_id", "people.id"],
            name="fk_memory_entities_person_id_same_owner",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["owner_id"],
            ["users.id"],
            name=op.f("fk_memory_entities_owner_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_memory_entities")),
        sa.UniqueConstraint("owner_id", "id", name="uq_memory_entities_owner_id_id"),
        sa.UniqueConstraint(
            "owner_id", "kind", "name_hash", name="uq_memory_entities_owner_kind_name"
        ),
    )
    op.create_index(
        op.f("ix_memory_entities_owner_id"),
        "memory_entities",
        ["owner_id"],
        unique=False,
    )
    op.create_index(
        "ix_memory_entities_owner_id_person_id",
        "memory_entities",
        ["owner_id", "person_id"],
        unique=False,
    )
    op.create_table(
        "memory_events",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column("owner_id", sa.UUID(), nullable=False),
        sa.Column("item_id", sa.UUID(), nullable=False),
        sa.Column("event", sa.String(length=16), nullable=False),
        sa.Column("actor", sa.String(length=16), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            _in("actor", ("owner", "extractor", "consolidator")),
            name=op.f("ck_memory_events_actor_valid"),
        ),
        sa.CheckConstraint(
            _in("event", ("created", "superseded", "edited", "accepted", "recalled")),
            name=op.f("ck_memory_events_event_valid"),
        ),
        sa.ForeignKeyConstraint(
            ["owner_id", "item_id"],
            ["memory_items.owner_id", "memory_items.id"],
            name="fk_memory_events_item_id_same_owner",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["owner_id"],
            ["users.id"],
            name=op.f("fk_memory_events_owner_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_memory_events")),
    )
    op.create_index(
        op.f("ix_memory_events_owner_id"), "memory_events", ["owner_id"], unique=False
    )
    op.create_index(
        "ix_memory_events_owner_id_item_id",
        "memory_events",
        ["owner_id", "item_id"],
        unique=False,
    )
    op.create_table(
        "memory_terms",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column("owner_id", sa.UUID(), nullable=False),
        sa.Column("item_id", sa.UUID(), nullable=False),
        sa.Column("term_hash", sa.String(length=80), nullable=False),
        sa.ForeignKeyConstraint(
            ["owner_id", "item_id"],
            ["memory_items.owner_id", "memory_items.id"],
            name="fk_memory_terms_item_id_same_owner",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["owner_id"],
            ["users.id"],
            name=op.f("fk_memory_terms_owner_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_memory_terms")),
        sa.UniqueConstraint("item_id", "term_hash", name="uq_memory_terms_item_term"),
    )
    op.create_index(
        op.f("ix_memory_terms_owner_id"), "memory_terms", ["owner_id"], unique=False
    )
    op.create_index(
        "ix_memory_terms_owner_term",
        "memory_terms",
        ["owner_id", "term_hash"],
        unique=False,
    )
    op.create_table(
        "memory_links",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("owner_id", sa.UUID(), nullable=False),
        sa.Column("rel", sa.String(length=16), nullable=False),
        sa.Column("from_item_id", sa.UUID(), nullable=True),
        sa.Column("from_entity_id", sa.UUID(), nullable=True),
        sa.Column("to_item_id", sa.UUID(), nullable=True),
        sa.Column("to_entity_id", sa.UUID(), nullable=True),
        sa.Column("to_decision_id", sa.UUID(), nullable=True),
        sa.Column("to_commitment_id", sa.UUID(), nullable=True),
        sa.Column("valid_from", sa.Date(), nullable=True),
        sa.Column("valid_to", sa.Date(), nullable=True),
        sa.Column("source_ref", sa.String(length=80), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            _in(
                "rel",
                (
                    "about",
                    "involves",
                    "part_of",
                    "decided_in",
                    "because_of",
                    "supersedes",
                    "idea_for",
                    "blocks",
                    "related_to",
                ),
            ),
            name=op.f("ck_memory_links_rel_valid"),
        ),
        sa.CheckConstraint(
            _one_of("from_item_id", "from_entity_id"),
            name=op.f("ck_memory_links_one_from"),
        ),
        sa.CheckConstraint(
            _one_of("to_item_id", "to_entity_id", "to_decision_id", "to_commitment_id"),
            name=op.f("ck_memory_links_one_to"),
        ),
        sa.ForeignKeyConstraint(
            ["owner_id", "from_entity_id"],
            ["memory_entities.owner_id", "memory_entities.id"],
            name="fk_memory_links_from_entity_id_same_owner",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["owner_id", "from_item_id"],
            ["memory_items.owner_id", "memory_items.id"],
            name="fk_memory_links_from_item_id_same_owner",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["owner_id", "to_commitment_id"],
            ["commitments.owner_id", "commitments.id"],
            name="fk_memory_links_to_commitment_id_same_owner",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["owner_id", "to_decision_id"],
            ["decisions.owner_id", "decisions.id"],
            name="fk_memory_links_to_decision_id_same_owner",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["owner_id", "to_entity_id"],
            ["memory_entities.owner_id", "memory_entities.id"],
            name="fk_memory_links_to_entity_id_same_owner",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["owner_id", "to_item_id"],
            ["memory_items.owner_id", "memory_items.id"],
            name="fk_memory_links_to_item_id_same_owner",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["owner_id"],
            ["users.id"],
            name=op.f("fk_memory_links_owner_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_memory_links")),
    )
    op.create_index(
        op.f("ix_memory_links_owner_id"), "memory_links", ["owner_id"], unique=False
    )
    op.create_index(
        "ix_memory_links_owner_id_from_entity_id",
        "memory_links",
        ["owner_id", "from_entity_id"],
        unique=False,
    )
    op.create_index(
        "ix_memory_links_owner_id_from_item_id",
        "memory_links",
        ["owner_id", "from_item_id"],
        unique=False,
    )
    op.create_index(
        "ix_memory_links_owner_id_to_commitment_id",
        "memory_links",
        ["owner_id", "to_commitment_id"],
        unique=False,
    )
    op.create_index(
        "ix_memory_links_owner_id_to_decision_id",
        "memory_links",
        ["owner_id", "to_decision_id"],
        unique=False,
    )
    op.create_index(
        "ix_memory_links_owner_id_to_entity_id",
        "memory_links",
        ["owner_id", "to_entity_id"],
        unique=False,
    )
    op.create_index(
        "ix_memory_links_owner_id_to_item_id",
        "memory_links",
        ["owner_id", "to_item_id"],
        unique=False,
    )
    op.add_column(
        "messages",
        sa.Column(
            "pasted", sa.Boolean(), server_default=sa.text("false"), nullable=False
        ),
    )
    op.add_column(
        "tasks",
        sa.Column(
            "off_the_record",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
    )
    _receipt_checks(_SERVICES_NEW, _REVOCATION_NEW)


def downgrade() -> None:
    # Deletion receipts are the owner's proof that memories were forgotten:
    # a downgrade keeps them. While any memory receipt exists, the widened
    # receipt checks stay; otherwise the old ones come back.
    kept = op.get_bind().scalar(
        sa.text("SELECT count(*) FROM deletion_receipts WHERE service = 'memory'")
    )
    if not kept:
        _receipt_checks(_SERVICES_OLD, _REVOCATION_OLD)
    op.drop_column("tasks", "off_the_record")
    op.drop_column("messages", "pasted")
    for table in ("memory_links", "memory_terms", "memory_events", "memory_entities"):
        op.drop_table(table)
    op.drop_table("memory_settings")
    op.drop_table("memory_items")
    op.drop_constraint("uq_people_owner_id_id", "people", type_="unique")
    op.drop_constraint("uq_decisions_owner_id_id", "decisions", type_="unique")
    op.drop_constraint("uq_commitments_owner_id_id", "commitments", type_="unique")
