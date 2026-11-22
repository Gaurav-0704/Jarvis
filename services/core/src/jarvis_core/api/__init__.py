"""Owner-facing read and write APIs for the app shell (Phase 1, issue #28).

Every router here is mounted behind ``require_principal`` (rule 13) and
filters every query by the caller's ``owner_id`` (rule 10). Nothing here
sends anything outside the system (rule 1).
"""
