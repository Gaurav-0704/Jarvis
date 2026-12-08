"""CHECK constraints get the names the models give them (#503).

Migrations 0001 to 0047 passed the full ``ck_<table>_<name>`` to
``op.create_check_constraint`` (or ``sa.CheckConstraint``) without ``op.f``,
so the naming convention added its ``ck_<table>_`` prefix a second time, for
example ``ck_approvals_ck_approvals_status_valid``. One name, past Postgres's
63-character limit, was also truncated with a hash
(``ck_engineering_items_ck_engineering_items_owner_only_ha_2145``).

This renames each one to the name in ``Base.metadata``, so a later migration
can drop or change a check by the name the model gives it. Only names change:
every check's expression stays the same. ``test_check_names`` compares the
database with the models, so a new doubled name fails CI.

The list is fixed (taken from a database migrated from base to 0048), not
found at run time, so the downgrade restores exactly the old names and the
older migrations' downgrades, which drop the doubled names, still work. A
database that lacks one of these names fails the upgrade instead of being
half renamed (the migration runs in one transaction).

Each rename takes a brief ACCESS EXCLUSIVE lock on its table, held until the
migration commits. A lock timeout makes it fail fast (and safe to rerun)
rather than queue behind a long transaction and stall requests meanwhile.

New migrations: pass a check's full name through ``op.f(...)`` (as 0048
does) when creating or dropping it. The old pattern,
``op.drop_constraint("ck_jobs_kind_valid", ...)`` without ``op.f``, now
names a constraint that no longer exists.

Revision ID: 0049
Revises: 0048
Create Date: 2026-12-08
"""

from __future__ import annotations

import re
from collections.abc import Sequence

from alembic import op

revision: str = "0049"
down_revision: str | None = "0048"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# (table, name in the database before 0049, name in Base.metadata)
RENAMES: tuple[tuple[str, str, str], ...] = (
    (
        "approvals",
        "ck_approvals_ck_approvals_exec_status_valid",
        "ck_approvals_exec_status_valid",
    ),
    (
        "approvals",
        "ck_approvals_ck_approvals_mode_valid",
        "ck_approvals_mode_valid",
    ),
    (
        "approvals",
        "ck_approvals_ck_approvals_risk_valid",
        "ck_approvals_risk_valid",
    ),
    (
        "approvals",
        "ck_approvals_ck_approvals_status_valid",
        "ck_approvals_status_valid",
    ),
    (
        "business_results",
        "ck_business_results_ck_business_results_kind_valid",
        "ck_business_results_kind_valid",
    ),
    (
        "calendar_events",
        "ck_calendar_events_ck_calendar_events_ends_after_start",
        "ck_calendar_events_ends_after_start",
    ),
    (
        "calendar_events",
        "ck_calendar_events_ck_calendar_events_status_valid",
        "ck_calendar_events_status_valid",
    ),
    (
        "checklist_items",
        "ck_checklist_items_ck_checklist_items_section_valid",
        "ck_checklist_items_section_valid",
    ),
    (
        "commitments",
        "ck_commitments_ck_commitments_direction_valid",
        "ck_commitments_direction_valid",
    ),
    (
        "commitments",
        "ck_commitments_ck_commitments_status_valid",
        "ck_commitments_status_valid",
    ),
    (
        "content_drafts",
        "ck_content_drafts_ck_content_drafts_kind_valid",
        "ck_content_drafts_kind_valid",
    ),
    (
        "content_drafts",
        "ck_content_drafts_ck_content_drafts_status_valid",
        "ck_content_drafts_status_valid",
    ),
    (
        "deletion_receipts",
        "ck_deletion_receipts_ck_deletion_receipts_revocation_valid",
        "ck_deletion_receipts_revocation_valid",
    ),
    (
        "deletion_receipts",
        "ck_deletion_receipts_ck_deletion_receipts_service_valid",
        "ck_deletion_receipts_service_valid",
    ),
    (
        "email_items",
        "ck_email_items_ck_email_items_currency_valid",
        "ck_email_items_currency_valid",
    ),
    (
        "email_items",
        "ck_email_items_ck_email_items_kind_valid",
        "ck_email_items_kind_valid",
    ),
    (
        "email_items",
        "ck_email_items_ck_email_items_status_valid",
        "ck_email_items_status_valid",
    ),
    (
        "email_messages",
        "ck_email_messages_ck_email_messages_read_valid",
        "ck_email_messages_read_valid",
    ),
    (
        "emergency_calls",
        "ck_emergency_calls_ck_emergency_calls_status_valid",
        "ck_emergency_calls_status_valid",
    ),
    (
        "engineering_items",
        "ck_engineering_items_ck_engineering_items_kind_valid",
        "ck_engineering_items_kind_valid",
    ),
    (
        "engineering_items",
        "ck_engineering_items_ck_engineering_items_owner_only_ha_2145",
        "ck_engineering_items_owner_only_has_no_prompt",
    ),
    (
        "engineering_items",
        "ck_engineering_items_ck_engineering_items_status_valid",
        "ck_engineering_items_status_valid",
    ),
    (
        "federation_invites",
        "ck_federation_invites_ck_federation_invites_status_valid",
        "ck_federation_invites_status_valid",
    ),
    (
        "federation_peers",
        "ck_federation_peers_ck_federation_peers_level_valid",
        "ck_federation_peers_level_valid",
    ),
    (
        "federation_peers",
        "ck_federation_peers_ck_federation_peers_role_valid",
        "ck_federation_peers_role_valid",
    ),
    (
        "federation_peers",
        "ck_federation_peers_ck_federation_peers_status_valid",
        "ck_federation_peers_status_valid",
    ),
    (
        "google_connections",
        "ck_google_connections_ck_google_connections_status_valid",
        "ck_google_connections_status_valid",
    ),
    (
        "held_items",
        "ck_held_items_ck_held_items_reason_valid",
        "ck_held_items_reason_valid",
    ),
    (
        "held_items",
        "ck_held_items_ck_held_items_status_valid",
        "ck_held_items_status_valid",
    ),
    (
        "jobs",
        "ck_jobs_ck_jobs_kind_valid",
        "ck_jobs_kind_valid",
    ),
    (
        "jobs",
        "ck_jobs_ck_jobs_status_valid",
        "ck_jobs_status_valid",
    ),
    (
        "llm_budget_alerts",
        "ck_llm_budget_alerts_ck_llm_budget_alerts_level",
        "ck_llm_budget_alerts_level",
    ),
    (
        "llm_budget_alerts",
        "ck_llm_budget_alerts_ck_llm_budget_alerts_period",
        "ck_llm_budget_alerts_period",
    ),
    (
        "llm_usage",
        "ck_llm_usage_ck_llm_usage_cost_non_negative",
        "ck_llm_usage_cost_non_negative",
    ),
    (
        "llm_usage",
        "ck_llm_usage_ck_llm_usage_reserved_non_negative",
        "ck_llm_usage_reserved_non_negative",
    ),
    (
        "llm_usage",
        "ck_llm_usage_ck_llm_usage_status",
        "ck_llm_usage_status",
    ),
    (
        "messages",
        "ck_messages_ck_messages_role_valid",
        "ck_messages_role_valid",
    ),
    (
        "native_handoffs",
        "ck_native_handoffs_ck_native_handoffs_kind_valid",
        "ck_native_handoffs_kind_valid",
    ),
    (
        "native_handoffs",
        "ck_native_handoffs_ck_native_handoffs_status_valid",
        "ck_native_handoffs_status_valid",
    ),
    (
        "peer_messages",
        "ck_peer_messages_ck_peer_messages_read_status_valid",
        "ck_peer_messages_read_status_valid",
    ),
    (
        "peer_messages",
        "ck_peer_messages_ck_peer_messages_reading_iff_read",
        "ck_peer_messages_reading_iff_read",
    ),
    (
        "people",
        "ck_people_ck_people_status_valid",
        "ck_people_status_valid",
    ),
    (
        "person_facts",
        "ck_person_facts_ck_person_facts_date_has_day",
        "ck_person_facts_date_has_day",
    ),
    (
        "person_facts",
        "ck_person_facts_ck_person_facts_day_range",
        "ck_person_facts_day_range",
    ),
    (
        "person_facts",
        "ck_person_facts_ck_person_facts_kind_valid",
        "ck_person_facts_kind_valid",
    ),
    (
        "person_facts",
        "ck_person_facts_ck_person_facts_month_range",
        "ck_person_facts_month_range",
    ),
    (
        "person_facts",
        "ck_person_facts_ck_person_facts_status_valid",
        "ck_person_facts_status_valid",
    ),
    (
        "plan_confirmations",
        "ck_plan_confirmations_ck_plan_confirmations_board_valid",
        "ck_plan_confirmations_board_valid",
    ),
    (
        "plan_confirmations",
        "ck_plan_confirmations_ck_plan_confirmations_estimate_valid",
        "ck_plan_confirmations_estimate_valid",
    ),
    (
        "plan_confirmations",
        "ck_plan_confirmations_ck_plan_confirmations_status_valid",
        "ck_plan_confirmations_status_valid",
    ),
    (
        "settings",
        "ck_settings_ck_settings_confirm_above_usd_valid",
        "ck_settings_confirm_above_usd_valid",
    ),
    (
        "settings",
        "ck_settings_ck_settings_email_daily_limit_valid",
        "ck_settings_email_daily_limit_valid",
    ),
    (
        "task_runs",
        "ck_task_runs_ck_task_runs_outcome_valid",
        "ck_task_runs_outcome_valid",
    ),
    (
        "task_runs",
        "ck_task_runs_ck_task_runs_status_valid",
        "ck_task_runs_status_valid",
    ),
    (
        "tasks",
        "ck_tasks_ck_tasks_ceo_valid",
        "ck_tasks_ceo_valid",
    ),
    (
        "tasks",
        "ck_tasks_ck_tasks_status_valid",
        "ck_tasks_status_valid",
    ),
    (
        "users",
        "ck_users_ck_users_owner_is_self",
        "ck_users_owner_is_self",
    ),
    (
        "verifications",
        "ck_verifications_ck_verifications_confidence_valid",
        "ck_verifications_confidence_valid",
    ),
    (
        "verifications",
        "ck_verifications_ck_verifications_stakes_valid",
        "ck_verifications_stakes_valid",
    ),
    (
        "verifier_eval_runs",
        "ck_verifier_eval_runs_ck_verifier_eval_runs_status_valid",
        "ck_verifier_eval_runs_status_valid",
    ),
    (
        "web_pages",
        "ck_web_pages_ck_web_pages_content_type_valid",
        "ck_web_pages_content_type_valid",
    ),
    (
        "web_pages",
        "ck_web_pages_ck_web_pages_position_range",
        "ck_web_pages_position_range",
    ),
    (
        "web_pages",
        "ck_web_pages_ck_web_pages_read_status_valid",
        "ck_web_pages_read_status_valid",
    ),
    (
        "web_pages",
        "ck_web_pages_ck_web_pages_reading_iff_read",
        "ck_web_pages_reading_iff_read",
    ),
    (
        "web_pages",
        "ck_web_pages_ck_web_pages_status_valid",
        "ck_web_pages_status_valid",
    ),
    (
        "web_pages",
        "ck_web_pages_ck_web_pages_text_iff_fetched",
        "ck_web_pages_text_iff_fetched",
    ),
)

_IDENT = re.compile(r"[a-z][a-z0-9_]{0,62}")
if not all(_IDENT.fullmatch(name) for row in RENAMES for name in row):
    raise ValueError("RENAMES holds a name that is not a plain identifier")


def _rename(table: str, old: str, new: str) -> None:
    op.execute(f'ALTER TABLE "{table}" RENAME CONSTRAINT "{old}" TO "{new}"')


_LOCK_TIMEOUT = "SET LOCAL lock_timeout = '5s'"


def upgrade() -> None:
    op.execute(_LOCK_TIMEOUT)
    for table, old, new in RENAMES:
        _rename(table, old, new)


def downgrade() -> None:
    op.execute(_LOCK_TIMEOUT)
    for table, old, new in reversed(RENAMES):
        _rename(table, new, old)
