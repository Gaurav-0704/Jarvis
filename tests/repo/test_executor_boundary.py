"""The executor's boundaries (ADR 0022 D1, D6), checked over the source.

* only ``jarvis_core/execute_job.py`` imports ``jarvis_executor`` (agents,
  routes and departments can't run an action);
* only the executor's writer builds a ``google_write`` egress client, and
  only its page fetcher a ``web_fetch`` one, inside ``fetching_from`` (ADR 0028);
* no Gmail send path exists anywhere in the executor or the write
  allowlist, and calendar events are never given attendees.
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
EXECUTOR = ROOT / "services/executor/src/jarvis_executor"
EXECUTE_JOB = ROOT / "services/core/src/jarvis_core/execute_job.py"
WRITER = EXECUTOR / "google_write.py"
EGRESS = ROOT / "packages/guardian/src/jarvis_guardian/egress.py"
IMPORTS_EXECUTOR = re.compile(r"^\s*(?:from|import)\s+jarvis_executor\b", re.M)
WRITE_PURPOSE = re.compile(r"Purpose\.GOOGLE_WRITE\b")
FETCHER = EXECUTOR / "web_fetch.py"
FETCH_PURPOSE = re.compile(r"Purpose\.WEB_FETCH\b")
FETCHING_FROM = re.compile(r"\bfetching_from\(")


def _sources() -> list[Path]:
    return [
        p
        for d in ("packages", "services", "evals")
        for p in (ROOT / d).rglob("*.py")
        if "tests" not in p.parts and ".venv" not in p.parts
    ]


def test_only_the_execute_job_imports_the_executor() -> None:
    """Shipped code only: evals are tests and may exercise the executor."""
    importers = {
        p.relative_to(ROOT).as_posix()
        for p in _sources()
        if not p.is_relative_to(EXECUTOR)
        and not p.is_relative_to(ROOT / "evals")
        and IMPORTS_EXECUTOR.search(p.read_text(encoding="utf-8"))
    }
    assert importers == {EXECUTE_JOB.relative_to(ROOT).as_posix()}


def test_only_the_executor_builds_write_clients() -> None:
    users = {
        p.relative_to(ROOT).as_posix()
        for p in _sources()
        if WRITE_PURPOSE.search(p.read_text(encoding="utf-8"))
    }
    assert users == {
        WRITER.relative_to(ROOT).as_posix(),
        EGRESS.relative_to(ROOT).as_posix(),
    }


def test_only_the_executor_files_github_issues_and_reads_the_token() -> None:
    """ADR 0040: the ``github_write`` purpose and the per-run repository pin
    are used by the GitHub writer alone, and only the executor reads the
    token's value."""
    for pattern, owner in (
        (re.compile(r"Purpose\.GITHUB_WRITE\b"), EXECUTOR / "github_write.py"),
        (re.compile(r"\bwriting_to_repo\("), EXECUTOR / "github_write.py"),
        (re.compile(r"github_token\.get_secret_value\("), EXECUTOR / "run.py"),
    ):
        users = {
            p.relative_to(ROOT).as_posix()
            for p in _sources()
            if not p.is_relative_to(ROOT / "evals")
            and pattern.search(p.read_text(encoding="utf-8"))
        }
        expected = {owner.relative_to(ROOT).as_posix()}
        if pattern.pattern != r"github_token\.get_secret_value\(":
            expected.add(EGRESS.relative_to(ROOT).as_posix())
        assert users == expected, pattern.pattern


def test_only_the_executor_fetches_web_pages() -> None:
    """The ``web_fetch`` purpose is used by the page fetcher alone, and the
    per-approval host set is set nowhere else."""
    for pattern in (FETCH_PURPOSE, FETCHING_FROM):
        users = {
            p.relative_to(ROOT).as_posix()
            for p in _sources()
            if not p.is_relative_to(ROOT / "evals")  # evals are tests
            and pattern.search(p.read_text(encoding="utf-8"))
        }
        assert users == {
            FETCHER.relative_to(ROOT).as_posix(),
            EGRESS.relative_to(ROOT).as_posix(),
        }, pattern.pattern


FEDERATION_SENDER = EXECUTOR / "federation_send.py"
FEDERATION_PURPOSE = re.compile(r"Purpose\.FEDERATION\b")
SENDING_TO = re.compile(r"\bsending_to\(")


def test_only_the_executor_sends_to_other_assistants() -> None:
    """Phase 10 (ADR 0034, rule 1): the ``federation`` purpose and the
    per-approval peer host are used by the executor's sender alone."""
    for pattern in (FEDERATION_PURPOSE, SENDING_TO):
        users = {
            p.relative_to(ROOT).as_posix()
            for p in _sources()
            if not p.is_relative_to(ROOT / "evals")  # evals are tests
            and pattern.search(p.read_text(encoding="utf-8"))
        }
        assert users == {
            FEDERATION_SENDER.relative_to(ROOT).as_posix(),
            EGRESS.relative_to(ROOT).as_posix(),
        }, pattern.pattern


def test_no_send_path_and_no_attendees() -> None:
    writer = WRITER.read_text(encoding="utf-8")
    assert not re.search(r"/(?:drafts|messages)/send|\bsend\(", writer)
    assert not re.search(r"[\"']attendees[\"']", writer)  # never a field
    assert '"sendUpdates": "none"' in writer
    rules = EGRESS.read_text(encoding="utf-8")
    block = rules[rules.index("ALLOWED_REQUESTS") : rules.index("def request_allowed")]
    assert "send" not in block.replace("sendUpdates", "")


def test_the_scans_see_what_they_check() -> None:
    """Positive controls for the patterns and file lists."""
    assert IMPORTS_EXECUTOR.search("from jarvis_executor import execute")
    assert WRITE_PURPOSE.search("egress.client(egress.Purpose.GOOGLE_WRITE)")
    assert FETCH_PURPOSE.search("egress.client(egress.Purpose.WEB_FETCH)")
    assert FETCHING_FROM.search("with egress.fetching_from(hosts):")
    assert IMPORTS_EXECUTOR.search(EXECUTE_JOB.read_text(encoding="utf-8"))
    assert re.search(r"[\"']attendees[\"']", 'body = {"attendees": []}')
    assert WRITER in _sources() and len(_sources()) > 50


TELEPHONY = EXECUTOR / "telephony.py"
TELEPHONY_PURPOSE = re.compile(r"Purpose\.TELEPHONY\b")


def test_only_the_executor_builds_telephony_clients() -> None:
    """Phase 8 (ADR 0038): only the executor's telephony adapter can reach
    the telephony provider."""
    users = {
        p.relative_to(ROOT).as_posix()
        for p in _sources()
        if not p.is_relative_to(ROOT / "evals")  # evals are tests
        and TELEPHONY_PURPOSE.search(p.read_text(encoding="utf-8"))
    }
    assert users == {
        TELEPHONY.relative_to(ROOT).as_posix(),
        EGRESS.relative_to(ROOT).as_posix(),
    }
    assert TELEPHONY_PURPOSE.search("egress.client(egress.Purpose.TELEPHONY)")
