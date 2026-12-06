"""Filing Engineering items as GitHub issues (Phase 7 slice 2, #213, #214,
ADR 0040). GitHub is a fake below the real ``github_write`` egress checks.
Every refusal has the happy path as its control."""

from __future__ import annotations

import json
import logging
import uuid
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

import httpx2
import pytest
from fastapi import FastAPI
from pydantic import SecretStr
from signing_client import SigningTestClient as TestClient
from softauthn import BOOTSTRAP_TOKEN, SoftAuthenticator
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from jarvis_core import engineering_filing, execute_job
from jarvis_core.app import create_app
from jarvis_core.db.models import (
    Approval,
    AuditLogEntry,
    EngineeringItem,
    User,
    UserSettings,
)
from jarvis_core.jobs import Claimed
from jarvis_core.settings import Settings
from jarvis_executor import execute
from jarvis_executor.github_write import GitHubWriter, marker
from jarvis_guardian import egress

REPO = "owner-name/jarvis"


def _token() -> str:
    """A fake fine-grained token shape, built at runtime (gitleaks)."""
    return "github_pat_" + "Ab3" * 8 + "_" + "Zx9" * 19


TOKEN = _token()


@dataclass
class FakeGitHub:
    """Issues in one repository, and every request seen."""

    issues: list[dict[str, Any]] = field(default_factory=list)
    seen: list[httpx2.Request] = field(default_factory=list)
    fail_post: int | None = None
    # GitHub created the issue but the answer never arrived (review of #305).
    lose_answer: bool = False
    # GitHub dropped a label it didn't know (review of #305).
    drop_labels: bool = False

    def handle(self, request: httpx2.Request) -> httpx2.Response:
        self.seen.append(request)
        if request.method == "GET":
            # Honours the lookup's label filter, as GitHub does.
            wanted = request.url.params.get("labels")
            shown = [
                i
                for i in reversed(self.issues)
                if wanted is None or wanted in [x["name"] for x in i["labels"]]
            ]
            return httpx2.Response(200, json=shown)
        if self.fail_post is not None:
            return httpx2.Response(self.fail_post, json={"message": "secret detail"})
        body = json.loads(request.content)
        labels = [] if self.drop_labels else [{"name": n} for n in body["labels"]]
        issue = {"number": len(self.issues) + 1, **body, "labels": labels}
        self.issues.append(issue)
        if self.lose_answer:
            raise httpx2.ReadTimeout("no answer", request=request)
        return httpx2.Response(201, json=issue)

    def writer(self) -> GitHubWriter:
        return GitHubWriter(
            lambda: egress.client(
                egress.Purpose.GITHUB_WRITE, transport=httpx2.MockTransport(self.handle)
            )
        )

    def posts(self) -> list[httpx2.Request]:
        return [r for r in self.seen if r.method == "POST"]


@dataclass
class Owner:
    client: TestClient
    app: FastAPI
    auth: dict[str, str]
    owner: uuid.UUID
    passkey: SoftAuthenticator

    @property
    def factory(self) -> sessionmaker[Session]:
        factory: sessionmaker[Session] = self.app.state.session_factory
        return factory

    @property
    def settings(self) -> Settings:
        settings: Settings = self.app.state.settings
        return settings


@pytest.fixture
def owner(app_settings: Settings, clean_accounts: None) -> Iterator[Owner]:
    app = create_app(app_settings)
    with TestClient(app) as client:
        passkey = SoftAuthenticator()
        headers = {"X-Bootstrap-Token": BOOTSTRAP_TOKEN}
        ceremony = client.post(
            "/auth/register/options",
            json={"display_name": "Owner", "device_name": "Laptop"},
            headers=headers,
        ).json()
        body = client.post(
            "/auth/register/verify",
            json={
                "challenge_id": ceremony["challenge_id"],
                "credential": passkey.register(ceremony["options"]),
            },
            headers=headers,
        ).json()
        uid = uuid.UUID(body["user_id"])
        with app.state.session_factory() as db, db.begin():
            row = db.scalar(select(UserSettings).where(UserSettings.owner_id == uid))
            if row is None:
                db.add(UserSettings(owner_id=uid, kill_switch=False))
            else:
                row.kill_switch = False
        # The instance operator is this owner (owner decision D1).
        app.state.settings = app_settings.model_copy(
            update={
                "engineering_repo": REPO,
                "github_token": SecretStr(TOKEN),
                "engineering_operator_id": uid,
            }
        )
        yield Owner(
            client, app, {"Authorization": f"Bearer {body['token']}"}, uid, passkey
        )
    app.state.engine.dispose()


def _item(
    o: Owner, *, owner_id: uuid.UUID | None = None, owner_only: bool = False
) -> uuid.UUID:
    with o.factory() as db, db.begin():
        row = EngineeringItem(
            owner_id=owner_id or o.owner,
            kind="feature",
            title="Show the week on the calendar screen",
            issue_body="## Feature\n\n## Problem\nThe calendar shows one day.",
            prompt=None
            if owner_only
            else "Read CLAUDE.md first. PROMPT-TEXT-NEVER-FILED",
            owner_only=owner_only,
            labels=["feature"],
            status="draft",
        )
        db.add(row)
        db.flush()
        return row.id


def _file(o: Owner, item_id: uuid.UUID) -> Any:
    return o.client.post(f"/engineering/{item_id}/file", headers=o.auth)


def _approve(o: Owner, approval_id: uuid.UUID) -> None:
    r = o.client.post(f"/approvals/{approval_id}/approve/options", headers=o.auth)
    assert r.status_code == 200, r.text
    body = r.json()
    r = o.client.post(
        f"/approvals/{approval_id}/approve/verify",
        json={
            "challenge_id": body["challenge_id"],
            "credential": o.passkey.assert_(body["options"]),
        },
        headers=o.auth,
    )
    assert r.status_code == 200, r.text


def _approved(o: Owner, item_id: uuid.UUID) -> uuid.UUID:
    r = _file(o, item_id)
    assert r.status_code == 200, r.text
    approval_id = uuid.UUID(r.json()["approval_id"])
    _approve(o, approval_id)
    return approval_id


def _run(o: Owner, gh: FakeGitHub, approval_id: uuid.UUID) -> str:
    return execute(o.factory, o.settings, approval_id, github=gh.writer())


def _approval(o: Owner, approval_id: uuid.UUID) -> Approval:
    with o.factory() as db:
        row = db.get(Approval, approval_id)
        assert row is not None
        return row


# --- the happy path ---------------------------------------------------------------


def test_an_item_is_filed_once_after_a_passkey_approval(
    owner: Owner, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    gh = FakeGitHub()
    item_id = _item(owner)
    approval_id = _approved(owner, item_id)
    card = owner.client.get(f"/approvals/{approval_id}", headers=owner.auth).json()
    assert card["action"] == "github.issue.create"
    assert card["payload"] == {
        "repo": REPO,
        "item_id": str(item_id),
        "title": "Show the week on the calendar screen",
        "body": "## Feature\n\n## Problem\nThe calendar shows one day.",
        "labels": ["feature", "from-assistant"],
    }
    assert gh.seen == []  # approving only queues it

    # Through the execute job, so the item is marked filed by code.
    monkeypatch.setattr(
        "jarvis_executor.github_write._default_factory", gh.writer()._factory
    )
    handler = execute_job.handlers(owner.settings)["execute"]
    job = Claimed(uuid.uuid4(), owner.owner, "execute", str(approval_id), 1, 3)
    assert handler(owner.factory, job) == "executed"

    (post,) = gh.posts()
    assert str(post.url) == f"https://api.github.com/repos/{REPO}/issues"
    assert post.headers["authorization"] == f"Bearer {TOKEN}"
    sent = json.loads(post.content)
    assert sent["labels"] == ["feature", "from-assistant"]
    assert sent["body"].endswith(marker(item_id))
    assert "PROMPT-TEXT-NEVER-FILED" not in post.content.decode()  # never filed

    row = _approval(owner, approval_id)
    assert (row.exec_status, row.exec_ref) == ("executed", "1")
    item = owner.client.get(f"/engineering/{item_id}", headers=owner.auth).json()
    assert item["status"] == "filed"
    assert item["issue_number"] == 1
    assert item["issue_url"] == f"https://github.com/{REPO}/issues/1"

    # A second run does nothing (exactly once).
    assert _run(owner, gh, approval_id) == "already:executed"
    assert len(gh.posts()) == 1

    # The token never leaves the request header (rule 8).
    with owner.factory() as db:
        details = [
            json.dumps(e.details)
            for e in db.scalars(
                select(AuditLogEntry).where(AuditLogEntry.owner_id == owner.owner)
            )
        ]
    assert TOKEN not in " ".join(details)
    assert TOKEN not in caplog.text
    status = owner.client.get("/engineering/github/status", headers=owner.auth)
    assert status.json() == {"configured": True, "repo": REPO, "can_file": True}
    assert TOKEN not in status.text


def test_an_owner_only_item_is_labelled_for_owner_review(owner: Owner) -> None:
    approval_id = _approved(owner, _item(owner, owner_only=True))
    payload = json.loads(_approval(owner, approval_id).payload or "")
    assert payload["labels"] == ["feature", "from-assistant", "owner-only-review"]


def test_a_retry_after_a_crash_adopts_the_filed_issue(owner: Owner) -> None:
    gh = FakeGitHub()
    item_id = _item(owner)
    approval_id = _approved(owner, item_id)
    # A run that filed the issue and then crashed before recording it.
    gh.issues.append(
        {
            "number": 7,
            "title": "x",
            "body": f"text\n\n{marker(item_id)}",
            "labels": [{"name": "from-assistant"}],
        }
    )
    assert _run(owner, gh, approval_id) == "executed"
    assert gh.posts() == []  # adopted, not filed twice
    assert _approval(owner, approval_id).exec_ref == "7"


def test_a_github_error_is_a_short_code(owner: Owner) -> None:
    gh = FakeGitHub(fail_post=422)
    approval_id = _approved(owner, _item(owner))
    assert _run(owner, gh, approval_id) == "failed:github_422"
    assert _approval(owner, approval_id).exec_error == "github_422"


# --- who may file, and when -------------------------------------------------------


def test_only_the_operator_files_and_only_when_configured(owner: Owner) -> None:
    item_id = _item(owner)
    base = owner.settings
    owner.app.state.settings = base.model_copy(
        update={"engineering_operator_id": uuid.uuid4()}
    )
    r = _file(owner, item_id)
    assert (r.status_code, r.json()["detail"]) == (403, "not_operator")
    status = owner.client.get("/engineering/github/status", headers=owner.auth).json()
    assert status["can_file"] is False
    owner.app.state.settings = base.model_copy(update={"github_token": None})
    r = _file(owner, item_id)
    assert (r.status_code, r.json()["detail"]) == (409, "github_not_configured")
    owner.app.state.settings = base
    assert _file(owner, item_id).status_code == 200  # control
    r = _file(owner, item_id)
    assert (r.status_code, r.json()["detail"]) == (409, "already_proposed")


def test_another_owners_item_and_a_discarded_item_cannot_be_filed(owner: Owner) -> None:
    other = uuid.uuid4()
    with owner.factory() as db, db.begin():
        db.add(User(id=other, owner_id=other, display_name="Other"))
    assert _file(owner, _item(owner, owner_id=other)).status_code == 404
    item_id = _item(owner)
    owner.client.post(f"/engineering/{item_id}/discard", headers=owner.auth)
    r = _file(owner, item_id)
    assert (r.status_code, r.json()["detail"]) == (409, "not_allowed_when_discarded")


# --- the executor's own checks ----------------------------------------------------


def test_a_repository_changed_after_approval_is_refused(owner: Owner) -> None:
    gh = FakeGitHub()
    approval_id = _approved(owner, _item(owner))
    owner.app.state.settings = owner.settings.model_copy(
        update={"engineering_repo": "someone-else/other"}
    )
    assert _run(owner, gh, approval_id) == "refused:repo_changed"
    assert gh.seen == []


def test_a_payload_edited_after_signing_is_refused(owner: Owner) -> None:
    gh = FakeGitHub()
    approval_id = _approved(owner, _item(owner))
    with owner.factory() as db, db.begin():
        row = db.get(Approval, approval_id)
        assert row is not None and row.payload is not None
        row.payload = row.payload.replace("from-assistant", "owner-only-review")
    assert _run(owner, gh, approval_id) == "refused:payload_changed"
    assert gh.seen == []


@pytest.mark.parametrize("flag", ["outbound_stopped", "kill_switch"])
def test_stop_all_and_the_kill_switch_stop_filing(owner: Owner, flag: str) -> None:
    gh = FakeGitHub()
    approval_id = _approved(owner, _item(owner))
    with owner.factory() as db, db.begin():
        row = db.scalar(
            select(UserSettings).where(UserSettings.owner_id == owner.owner)
        )
        assert row is not None
        setattr(row, flag, True)
    assert _run(owner, gh, approval_id) == f"refused:{flag}"
    assert gh.seen == []


def test_the_rate_limit_is_per_repository(owner: Owner) -> None:
    """Owner decision D2: the executor's per-recipient limit, 3 an hour."""
    gh = FakeGitHub()
    outcomes = [_run(owner, gh, _approved(owner, _item(owner))) for _ in range(4)]
    assert outcomes[:3] == ["executed"] * 3
    assert outcomes[3] == "refused:rate_recipient_hour"
    assert len(gh.posts()) == 3


def test_the_sweep_marks_a_filed_item(owner: Owner) -> None:
    gh = FakeGitHub()
    item_id = _item(owner)
    approval_id = _approved(owner, item_id)
    assert _run(owner, gh, approval_id) == "executed"  # no job hook ran
    with owner.factory() as db, db.begin():
        assert engineering_filing.sweep(db) == 1
    with owner.factory() as db, db.begin():
        assert engineering_filing.sweep(db) == 0
        item = db.get(EngineeringItem, item_id)
        assert item is not None and item.status == "filed"


# --- review of #305 -----------------------------------------------------------------


def test_a_lost_answer_then_a_new_card_adopts_the_issue(owner: Owner) -> None:
    """GitHub filed it but the answer timed out: the run fails, the owner
    proposes again, and the new card finds the item's marker: one issue."""
    gh = FakeGitHub(lose_answer=True)
    item_id = _item(owner)
    first = _approved(owner, item_id)
    assert _run(owner, gh, first) == "failed:unreachable"
    assert len(gh.issues) == 1  # GitHub did file it
    gh.lose_answer = False
    second = _approved(owner, item_id)  # allowed: the first card failed
    assert _run(owner, gh, second) == "executed"
    assert len(gh.posts()) == 1  # adopted, not filed again
    assert _approval(owner, second).exec_ref == "1"


def test_an_issue_without_the_label_is_a_loud_failure(owner: Owner) -> None:
    gh = FakeGitHub(drop_labels=True)
    approval_id = _approved(owner, _item(owner))
    assert _run(owner, gh, approval_id) == "failed:github_label_dropped"


def test_a_card_from_a_former_operator_is_refused(owner: Owner) -> None:
    gh = FakeGitHub()
    approval_id = _approved(owner, _item(owner))
    owner.app.state.settings = owner.settings.model_copy(
        update={"engineering_operator_id": uuid.uuid4()}
    )
    assert _run(owner, gh, approval_id) == "refused:not_operator"
    assert gh.seen == []


@pytest.mark.parametrize(
    "text",
    [
        "Ask @someone to review it.",
        "Ping @org/team about it.",
        "Same as other/repo#12.",
    ],
)
def test_mentions_and_cross_repository_refs_are_refused(
    owner: Owner, text: str
) -> None:
    with owner.factory() as db, db.begin():
        row = EngineeringItem(
            owner_id=owner.owner,
            kind="fix",
            title="Fix the date",
            issue_body=f"## Problem\n{text}",
            prompt=None,
            owner_only=True,
            labels=["fix"],
            status="draft",
        )
        db.add(row)
        db.flush()
        item_id = row.id
    r = _file(owner, item_id)
    assert (r.status_code, r.json()["detail"]) == (400, "invalid_payload")
    assert _file(owner, _item(owner)).status_code == 200  # control


def test_after_a_dropped_label_the_item_cannot_be_proposed_again(owner: Owner) -> None:
    """The issue exists without its label, so the lookup can't find it: a
    new card would file twice. Refused (review of #305)."""
    gh = FakeGitHub(drop_labels=True)
    item_id = _item(owner)
    approval_id = _approved(owner, item_id)
    assert _run(owner, gh, approval_id) == "failed:github_label_dropped"
    r = _file(owner, item_id)
    assert (r.status_code, r.json()["detail"]) == (409, "filed_without_label")
    assert len(gh.posts()) == 1
    # Control: a plain failure (GitHub refused) may be proposed again.
    other = _item(owner)
    failed = _approved(owner, other)
    assert _run(owner, FakeGitHub(fail_post=502), failed) == "failed:github_502"
    assert _file(owner, other).status_code == 200
