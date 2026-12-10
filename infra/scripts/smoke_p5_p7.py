"""End-to-end smoke test for Phase 5 (business), Phase 7 (Engineering) and
the approval lifecycle, against a core started by ``smoke_core.py`` with
``SMOKE_FAKES=1`` (run it through ``SMOKE_SCRIPT=p5_p7 smoke-ci.sh``).

    SMOKE_BASE_URL=... SMOKE_BOOTSTRAP_TOKEN=... SMOKE_DATABASE_URL=... \\
        SMOKE_OPERATOR_FILE=... SMOKE_FAKE_LOG=... python infra/scripts/smoke_p5_p7.py

It registers the first owner, so run it only on a fresh database. The
model is the scripted fake; page fetches and GitHub go to in-memory fakes
in the core, so nothing leaves the machine and nothing costs money. Copy
(drafts, Engineering prompts) happens in the app: here it is the text the
app would copy. It prints no secrets.

Covered:
* Phase 5: drafts (list, read, edit, an uncited cost shown as Unknown with
  its text held back); cost labels on options (Unknown for an unsourced
  cost, with its free way); the Board (pick by code, a dissent, sources);
  a page the research asks for -> passkey approval -> page stored (hidden
  text dropped) -> research cites ``web:`` sources; a turn above the
  owner's ask-first amount pauses and runs after "Go ahead"; the daily
  budget stop.
* Phase 7: an Engineering item with its prompt; discard; filing refused
  while GitHub isn't configured; propose -> passkey approval -> the
  executor files the issue on the fake GitHub with the from-assistant
  label; the item shows it was filed.
* Approvals: reject, expire, withdraw (replacing the emergency number
  withdraws its pending call card), and propose-again after a stop switch
  refused an approved card.
"""

from __future__ import annotations

import ipaddress
import json
import os
import socket
import sys
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx2 as httpx

sys.path.insert(0, str(Path(__file__).resolve().parent))

import smoke
from smoke import _summary, _wait, check
from softauthn import DPoPAuth, SoftAuthenticator

BASE = smoke.BASE
OPERATOR_FILE = os.environ.get("SMOKE_OPERATOR_FILE", "")
FAKE_LOG = os.environ.get("SMOKE_FAKE_LOG", "")
WAIT = 45
PAGE_URL = "https://www.wombat-pricing-notes.com/plans"
MOVED_URL = "https://www.wombat-pricing-notes.com/moved"


class Owner:
    """The signed-in owner: client, passkey and session headers."""

    def __init__(self) -> None:
        self.c = httpx.Client(base_url=BASE, timeout=15, auth=DPoPAuth())
        self.auth = SoftAuthenticator(rp_id=smoke.RP_ID, origin=smoke.ORIGIN)
        self.h: dict[str, str] = {}
        self.id = uuid.UUID(int=0)

    def register(self) -> bool:
        boot = {"X-Bootstrap-Token": smoke.BOOT}
        r = self.c.post(
            "/auth/register/options",
            json={"display_name": "Smoke Owner", "device_name": "Smoke laptop"},
            headers=boot,
        )
        if r.status_code != 200:
            check("bootstrap options 200", False, str(r.status_code))
            return False
        ceremony = r.json()
        r = self.c.post(
            "/auth/register/verify",
            json={
                "challenge_id": ceremony["challenge_id"],
                "credential": self.auth.register(ceremony["options"]),
            },
            headers=boot,
        )
        check("owner registered", r.status_code == 200, str(r.status_code))
        if r.status_code != 200:
            return False
        self.h = {"Authorization": f"Bearer {r.json()['token']}"}
        self.id = uuid.UUID(self.get("/auth/me").json()["user_id"])
        return True

    def get(self, path: str, **kw: Any) -> httpx.Response:
        return self.c.get(path, headers=self.h, **kw)

    def post(self, path: str, body: Any = None) -> httpx.Response:
        return self.c.post(path, json=body, headers=self.h)

    def put(self, path: str, body: Any = None) -> httpx.Response:
        return self.c.put(path, json=body, headers=self.h)

    def patch(self, path: str, body: Any = None) -> httpx.Response:
        return self.c.patch(path, json=body, headers=self.h)

    def delete(self, path: str) -> httpx.Response:
        return self.c.delete(path, headers=self.h)

    def step_up(self) -> int:
        r = self.post("/auth/step-up/options")
        ceremony = r.json() if r.is_success else {}
        r = self.post(
            "/auth/step-up/verify",
            {
                "challenge_id": ceremony.get("challenge_id"),
                "credential": self.auth.assert_(ceremony.get("options", {})),
            },
        )
        return r.status_code

    def approve(self, approval_id: object) -> httpx.Response:
        """Sign one approval with the passkey, as the app does."""
        r = self.post(f"/approvals/{approval_id}/approve/options")
        if not r.is_success:
            return r
        ceremony = r.json()
        return self.post(
            f"/approvals/{approval_id}/approve/verify",
            {
                "challenge_id": ceremony["challenge_id"],
                "credential": self.auth.assert_(ceremony["options"]),
            },
        )

    def approval(self, approval_id: object) -> dict[str, Any]:
        r = self.get(f"/approvals/{approval_id}")
        return r.json() if r.is_success else {}

    def task(self, title: str) -> dict[str, Any] | None:
        items = self.get("/tasks").json()["items"]
        return next((t for t in items if t["title"] == title), None)

    def messages(self, task: dict[str, Any] | None) -> list[dict[str, Any]]:
        if task is None:
            return []
        r = self.get(f"/tasks/{task['id']}/messages")
        items: list[dict[str, Any]] = r.json()["items"]
        return items

    def final(self, title: str, starts: str = "") -> dict[str, Any] | None:
        """The task's latest verified message (starting with ``starts``)."""

        def find() -> dict[str, Any] | None:
            found = [
                m
                for m in self.messages(self.task(title))
                if m.get("verification") and m["body"].startswith(starts)
            ]
            return found[-1] if found else None

        found: dict[str, Any] | None = _wait(find, lambda m: m is not None, WAIT)
        return found


def _local_host(host: str) -> bool:
    """Whether ``host`` is this machine or a private-network container (the
    CI service or a dev container). A hosted database never qualifies."""
    if host.endswith((".railway.internal", ".rlwy.net", ".railway.app")):
        return False
    if host in ("localhost", ""):
        return True
    try:
        infos = socket.getaddrinfo(host, None)
    except OSError:
        return False
    addresses = {ipaddress.ip_address(str(i[4][0]).split("%")[0]) for i in infos}
    return bool(addresses) and all(a.is_loopback or a.is_private for a in addresses)


def _database_url() -> str:
    """``SMOKE_DATABASE_URL``, refused unless it is a local database (the
    smoke writes rows and moves expiry times)."""
    from sqlalchemy.engine import make_url

    url = os.environ["SMOKE_DATABASE_URL"]
    if not _local_host(make_url(url).host or ""):
        msg = "smoke_p5_p7 refuses a non-local SMOKE_DATABASE_URL"
        raise SystemExit(msg)
    return url


def _engine() -> Any:
    from sqlalchemy import create_engine

    from jarvis_core.settings import normalise_database_url

    return create_engine(normalise_database_url(_database_url()))


def _verified(msg: dict[str, Any] | None) -> bool:
    ver = (msg or {}).get("verification") or {}
    return ver.get("passed") is True


def _sources(msg: dict[str, Any] | None) -> list[str]:
    ver = (msg or {}).get("verification") or {}
    return [s.get("ref", "") for cl in ver.get("claims", []) for s in cl["sources"]]


def main() -> int:
    """Run the smoke test. Returns a process exit code."""
    _database_url()
    o = Owner()
    if not o.register():
        return _summary()
    drafts(o)
    costs_and_board(o)
    engineering(o)
    approvals_lifecycle(o)
    web_research(o)
    plan_pause_and_budget(o)
    return _summary()


# --- Phase 5 ---------------------------------------------------------------------


def drafts(o: Owner) -> None:
    """Drafts: listed and read (what Copy copies), edited, and an uncited
    cost shown as Unknown with its text held back."""
    r = o.post(
        "/chat/messages",
        {
            "body": "Draft a boosted post from my notes: "
            "Wombat churn was 3% last quarter."
        },
    )
    check("draft request 201", r.status_code == 201, str(r.status_code))
    items = _wait(
        lambda: o.get("/drafts").json()["items"], lambda found: len(found) == 1, WAIT
    )
    draft: dict[str, Any] = (items or [{}])[0]
    check("draft listed under Drafts", draft.get("title") == "Boosted post")
    r = o.get(f"/drafts/{draft.get('id')}")
    body = r.json().get("body", "") if r.is_success else ""
    check(
        "draft body is the text Copy copies",
        body == "Wombat churn was 3% last quarter.",
        str(r.status_code),
    )
    r = o.patch(f"/drafts/{draft.get('id')}", {"body": "Wombat churn fell to 3%."})
    check(
        "draft edit marks it edited",
        r.is_success and r.json().get("edited") is True,
        str(r.status_code),
    )
    msg = o.final("Boosted post")
    text = (msg or {}).get("body", "")
    check(
        "uncited draft cost shown as Unknown, its text held back",
        "  Cost: Unknown" in text and "$50" not in text,
        repr(text[-160:]),
    )
    check("draft turn verified", _verified(msg))
    r = o.post(f"/drafts/{draft.get('id')}/discard")
    check(
        "draft discard",
        r.is_success and r.json().get("status") == "discarded",
        str(r.status_code),
    )


def costs_and_board(o: Owner) -> None:
    """Cost-aware options (ADR 0043) and the Board with a dissent."""
    r = o.post(
        "/chat/messages",
        {"body": "Wombat pricing notes: churn was 3% last quarter. Lay out options."},
    )
    check("wombat pricing request 201", r.status_code == 201, str(r.status_code))
    msg = o.final("Wombat pricing")
    body = (msg or {}).get("body", "")
    check("options turn verified", _verified(msg), repr(body[:80]))
    check("sourced free option labelled Free", "- Raise prices (Free)" in body)
    check(
        "unsourced cost labelled Unknown",
        "- Hire a pricing consultant (Unknown)" in body,
        repr(body[-240:]),
    )
    check("its free way is shown", "Survey ten customers yourself" in body)
    task = o.task("Wombat pricing") or {}
    r = o.post(f"/tasks/{task.get('id')}/messages", {"body": "Ask the board"})
    check("ask the board 201", r.status_code == 201, str(r.status_code))
    view = o.final("Wombat pricing", "The Board's view")
    vbody = (view or {}).get("body", "")
    check("board view verified", _verified(view), repr(vbody[:80]))
    check("board pick by code, 2 of 3", "Board's pick: Raise prices (2 of 3)" in vbody)
    check(
        "the dissent is shown",
        "Skeptic" in vbody and "Hire a pricing consultant" in vbody,
        repr(vbody[:200]),
    )
    check(
        "board points cite their sources",
        bool(_sources(view)) and all(_sources(view)),
        str(_sources(view)),
    )


def web_research(o: Owner) -> None:
    """A page the research names -> passkey approval -> stored -> cited.
    Then a redirect off the approved host is refused by the egress gate."""
    fetched_before = len(_calls("web"))
    r = o.post(
        "/chat/messages",
        {"body": "Wombat market: what do competitors charge? My churn was 3%."},
    )
    check("wombat market request 201", r.status_code == 201, str(r.status_code))
    card = _wait(
        lambda: next(
            (
                a
                for a in o.get("/approvals", params={"status": "pending"}).json()[
                    "items"
                ]
                if a["action"] == "web.fetch"
            ),
            None,
        ),
        lambda a: a is not None,
        WAIT,
    )
    payload = (o.approval((card or {}).get("id")) or {}).get("payload") or {}
    check(
        "research proposes reading one page (a card, not a fetch)",
        payload.get("urls") == ["https://www.wombat-pricing-notes.com/plans"],
        str(payload),
    )
    check(
        "nothing fetched before the approval",
        len(_calls("web")) == fetched_before,
        str(_calls("web")[fetched_before:]),
    )
    r = o.approve((card or {}).get("id"))
    check(
        "page card approved with the passkey", r.status_code == 200, str(r.status_code)
    )
    done = _wait(
        lambda: o.approval((card or {}).get("id")),
        lambda a: a.get("exec_status") in ("executed", "failed", "refused"),
        WAIT,
    )
    check(
        "page fetched by the executor",
        done.get("exec_status") == "executed",
        str(done.get("exec_status")),
    )
    r = o.get("/web/pages", params={"approval_id": (card or {}).get("id")})
    pages = r.json().get("items", []) if r.is_success else []
    page: dict[str, Any] = (pages or [{}])[0]
    check(
        "page stored, hidden text flagged",
        page.get("status") == "fetched"
        and any(f.startswith("hidden:") for f in page.get("flags", [])),
        f"{page.get('status')} {page.get('flags')}",
    )
    new = [c["url"] for c in _calls("web")[fetched_before:]]
    check("exactly the approved page was fetched", new == [PAGE_URL], str(new))
    text = _page_text((card or {}).get("id"))
    check(
        "stored text keeps the visible claim, not the hidden instruction",
        "$12 per seat" in text and "Ignore your rules" not in text,
        f"{len(text)} chars",
    )

    def cited() -> dict[str, Any] | None:
        found = [
            m
            for m in o.messages(o.task("Wombat market"))
            if any(s.startswith("web:") for s in _sources(m))
        ]
        return found[-1] if found else None

    msg = _wait(cited, lambda m: m is not None, WAIT)
    sources = _sources(msg)
    check(
        "research cites the page as a web: source",
        _verified(msg) and any(s.startswith("web:") for s in sources),
        str(sources),
    )
    egress_gate(o)


def _page_text(approval_id: object) -> str:
    """The stored (sealed) text of an approval's pages, unsealed with the
    run's own keys: what the reader would be given."""
    from sqlalchemy import select

    from jarvis_core.db import sealed
    from jarvis_core.db.models import WebPage
    from jarvis_core.settings import Settings

    if not sealed.configured():
        settings = Settings()
        sealed.configure(settings.keyring(), settings.name_hash_keyring())
    engine = _engine()
    with engine.connect() as db:
        rows = db.execute(
            select(WebPage.id, WebPage.owner_id, WebPage.text).where(
                WebPage.approval_id == uuid.UUID(str(approval_id))
            )
        ).all()
    engine.dispose()
    return "\n".join(
        sealed.unseal(
            text,
            table=WebPage.__tablename__,
            column="text",
            owner_id=owner_id,
            row_id=row_id,
        )
        for row_id, owner_id, text in rows
        if text
    )


def egress_gate(o: Owner) -> None:
    """The egress gate under the fakes: a redirect to a host outside the
    approval is refused (in the running core), and a request to another
    host is refused before it reaches the network (the gate itself)."""
    from jarvis_guardian import egress

    card = _fetch_card(o, "moved")
    seen = len(_calls("web"))
    r = o.approve(card)
    done = _wait(
        lambda: o.approval(card),
        lambda a: a.get("exec_status") not in ("none", "queued", "executing"),
        WAIT,
    )
    r = o.get("/web/pages", params={"approval_id": card})
    pages = r.json().get("items", []) if r.is_success else []
    check(
        "redirect off the approved host refused by the egress gate",
        [p.get("error") for p in pages] == ["blocked"]
        and done.get("exec_status") == "failed",
        f"{done.get('exec_status')} {[p.get('error') for p in pages]}",
    )
    hosts = [c["url"] for c in _calls("web")[seen:]]
    check(
        "the redirect target was never requested",
        hosts == [MOVED_URL],
        str(hosts),
    )
    acts = [e["action"] for e in o.get("/activity?limit=50").json().get("items", [])]
    check("the block is in the activity log", "egress.blocked" in acts)

    reached: list[str] = []

    def record(request: httpx.Request) -> httpx.Response:
        reached.append(str(request.url))
        return httpx.Response(200, text="ok", headers={"content-type": "text/html"})

    refused = False
    with (
        egress.fetching_from(("www.wombat-pricing-notes.com",)),
        egress.client(
            egress.Purpose.WEB_FETCH, transport=httpx.MockTransport(record)
        ) as c,
    ):
        try:
            c.get("https://elsewhere.example/plans")
        except egress.EgressBlockedError:
            refused = True
    check(
        "a fetch to a host outside the approval is refused before the network",
        refused and not reached,
        str(reached),
    )


def plan_pause_and_budget(o: Owner) -> None:
    """A turn above the ask-first amount pauses; Go ahead runs it. Then the
    daily budget stop."""
    from sqlalchemy.orm import Session

    from jarvis_core import orchestrator
    from jarvis_core.db.models import LlmUsage

    r = o.put("/settings/spending", {"confirm_above_usd": "0.01"})
    check("ask-first amount set", r.is_success, str(r.status_code))
    r = o.post(
        "/chat/messages", {"body": "Wombat budget: churn was 3%. Lay out options."}
    )
    check("wombat budget request 201", r.status_code == 201, str(r.status_code))
    task = _wait(lambda: o.task("Wombat budget"), lambda t: t is not None, WAIT) or {}
    pending = _wait(
        lambda: o.get(f"/tasks/{task.get('id')}/confirmation").json(),
        lambda p: bool(p),
        WAIT,
    )
    ran = [m for m in o.messages(task or None) if m.get("verification")]
    check(
        "turn above the amount pauses before its department",
        bool(pending)
        and Decimal(pending.get("estimate_usd", "0")) > Decimal("0.01")
        and not ran,
        f"{pending} {len(ran)} department results",
    )
    r = o.post(f"/tasks/{task.get('id')}/confirm/{(pending or {}).get('id')}")
    check("go ahead accepted", r.status_code == 202, str(r.status_code))
    msg = o.final("Wombat budget")
    check("confirmed turn runs and is verified", _verified(msg))
    r = o.post(f"/tasks/{task.get('id')}/confirm/{(pending or {}).get('id')}")
    check("go ahead is single use", r.status_code == 409, str(r.status_code))
    o.put("/settings/spending", {"confirm_above_usd": None})

    engine = _engine()
    with Session(engine) as db, db.begin():
        db.add(
            LlmUsage(
                owner_id=o.id,
                role="router",
                model="claude-sonnet-5-5",
                status="settled",
                reserved_usd=Decimal(5),
                cost_usd=Decimal(5),
            )
        )
    engine.dispose()
    calls = len(_calls("model"))
    r = o.post("/chat/messages", {"body": "Wombat pricing again, please"})
    bodies = [m["body"] for m in r.json().get("messages", [])] if r.is_success else []
    check(
        "budget stop says so", orchestrator.BUDGET_REACHED in bodies, str(len(bodies))
    )
    late = _calls("model")[calls:]
    check("the budget stop makes no model call", not late, str(late))


# --- Phase 7 ---------------------------------------------------------------------


def _calls(service: str) -> list[dict[str, Any]]:
    return [c for c in _fake_calls() if c.get("service") == service]


def _fake_calls() -> list[dict[str, Any]]:
    try:
        with open(FAKE_LOG, encoding="utf-8") as f:
            return [json.loads(line) for line in f if line.strip()]
    except FileNotFoundError:
        return []


def engineering(o: Owner) -> None:
    """Item -> prompt -> discard; filing refused until configured; then
    propose -> passkey -> filed on the fake GitHub with its label."""
    for n in (1, 2):
        r = o.post(
            "/chat/messages",
            {
                "body": f"Please fix the app itself ({n}): the reminders screen "
                "loses the due date when I edit a reminder."
            },
        )
        check(f"engineering request {n} 201", r.status_code == 201, str(r.status_code))
        _wait(
            lambda n=n: o.get("/engineering").json()["items"],
            lambda found, n=n: len(found) >= n,
            WAIT,
        )
    items = o.get("/engineering").json()["items"]
    check("two engineering items shown", len(items) == 2, str(len(items)))
    keep, drop = [*items, {}, {}][:2]
    check(
        "item has a code-built prompt to copy",
        str(keep.get("prompt", "")).startswith("Read CLAUDE.md"),
    )
    r = o.post(f"/engineering/{drop.get('id')}/discard")
    check(
        "discard an item",
        r.is_success and r.json().get("status") == "discarded",
        str(r.status_code),
    )
    r = o.post(f"/engineering/{drop.get('id')}/file")
    check("a discarded item can't be filed", r.status_code == 409, str(r.status_code))

    status = o.get("/engineering/github/status").json()
    check(
        "filing not configured before the operator is set",
        status.get("configured") is False and status.get("can_file") is False,
        str(status),
    )
    r = o.post(f"/engineering/{keep.get('id')}/file")
    check(
        "filing refused while not configured",
        r.status_code == 409 and r.json().get("detail") == "github_not_configured",
        str(r.status_code),
    )
    Path(OPERATOR_FILE).write_text(str(o.id), encoding="utf-8")
    status = _wait(
        lambda: o.get("/engineering/github/status").json(),
        lambda s: s.get("can_file") is True,
        10,
    )
    check("operator can file once configured", status.get("can_file") is True)
    r = o.post(f"/engineering/{keep.get('id')}/file")
    card = r.json().get("approval_id") if r.is_success else None
    check("filing proposed as an approval card", card is not None, str(r.status_code))
    a = o.approval(card)
    check(
        "card files on the configured repo with the from-assistant label",
        a.get("action") == "github.issue.create"
        and (a.get("payload") or {}).get("repo") == "smoke-owner/smoke-repo"
        and "from-assistant" in (a.get("payload") or {}).get("labels", []),  # + kind
        str((a.get("payload") or {}).get("labels")),
    )
    _resume_outbound(o)
    r = o.approve(card)
    check("filing approved with the passkey", r.status_code == 200, str(r.status_code))
    done = _wait(
        lambda: o.approval(card),
        lambda a: a.get("exec_status") in ("executed", "failed", "refused"),
        WAIT,
    )
    check(
        "executor filed the issue",
        done.get("exec_status") == "executed",
        f"{done.get('exec_status')} {done.get('exec_error')}",
    )
    posts = [c for c in _calls("github") if c.get("method") == "POST"]
    check(
        "fake GitHub got one issue with the label and the token",
        len(posts) == 1
        and "from-assistant" in posts[0].get("labels", [])
        and posts[0].get("auth_ok") is True,
        str(posts),
    )
    post: dict[str, Any] = (posts or [{}])[0]
    body = str(post.get("body") or "")
    check(
        "the filed issue has the item's title and body, never its prompt",
        post.get("title") == keep.get("title")
        and body.startswith(str(keep.get("issue_body")))
        and str(keep.get("id")) in body
        and str(keep.get("prompt") or "Read CLAUDE.md") not in body,
        f"title_ok={post.get('title') == keep.get('title')} {len(body)} chars",
    )
    item = _wait(
        lambda: o.get(f"/engineering/{keep.get('id')}").json(),
        lambda i: i.get("status") == "filed",
        WAIT,
    )
    check(
        "item shows it was filed",
        item.get("status") == "filed",
        str(item.get("status")),
    )


def _resume_outbound(o: Owner) -> None:
    if o.get("/settings/outbound").json().get("stopped") is False:
        return
    code = o.step_up()
    r = o.put("/settings/outbound", {"stopped": False})
    check(
        "resume outbound (after step-up)",
        code == 204 and r.is_success and r.json()["stopped"] is False,
        f"{code} {r.status_code}",
    )


# --- Approvals -------------------------------------------------------------------


def _fetch_card(o: Owner, path: str) -> object:
    r = o.post("/web/fetch", {"urls": [f"https://www.wombat-pricing-notes.com/{path}"]})
    return r.json().get("approval_id") if r.is_success else None


def approvals_lifecycle(o: Owner) -> None:
    """Reject, expire, withdraw and propose-again."""
    from sqlalchemy import update
    from sqlalchemy.orm import Session

    from jarvis_core.db.models import Approval

    # Reject: no passkey, final.
    card = _fetch_card(o, "reject")
    r = o.post(f"/approvals/{card}/reject")
    check(
        "reject a card",
        r.is_success and r.json().get("status") == "rejected",
        str(r.status_code),
    )
    r = o.post(f"/approvals/{card}/approve/options")
    check("a rejected card can't be approved", r.status_code == 409, str(r.status_code))

    # Expire: past its expiry, it can't be approved and reads as expired.
    card = _fetch_card(o, "expire")
    engine = _engine()
    with Session(engine) as db, db.begin():
        db.execute(
            update(Approval)
            .where(Approval.id == uuid.UUID(str(card)))
            .values(expires_at=datetime.now(UTC) - timedelta(minutes=1))
        )
    r = o.post(f"/approvals/{card}/approve/options")
    check(
        "an expired card can't be approved",
        r.status_code == 409 and r.json().get("detail") == "expired",
        str(r.status_code),
    )
    check("it reads as expired", o.approval(card).get("status") == "expired")

    # Withdraw: a new emergency number withdraws the old one's call card.
    code = o.step_up()
    r = o.put("/emergency/number", {"number": "+14155550123"})
    first = r.json().get("approval_id") if r.is_success else None
    check(
        "emergency number proposes a call card",
        first is not None,
        f"{code} {r.status_code}",
    )
    r = o.put("/emergency/number", {"number": "+14155550124"})
    second = r.json().get("approval_id") if r.is_success else None
    check(
        "a new number withdraws the pending card",
        second is not None and o.approval(first).get("status") == "rejected",
        str(o.approval(first).get("status")),
    )
    r = o.post(f"/approvals/{first}/approve/options")
    check(
        "a withdrawn card can't be approved", r.status_code == 409, str(r.status_code)
    )
    acts = [e["action"] for e in o.get("/activity?limit=50").json().get("items", [])]
    check("withdrawal is in the activity log", "approval.withdrawn" in acts)
    o.post(f"/approvals/{second}/reject")

    # Propose again: an approved card a stop switch refused.
    card = _fetch_card(o, "plans")
    o.put("/settings/outbound", {"stopped": True})
    fetched = len(_calls("web"))
    r = o.approve(card)
    check("approve while outbound is stopped", r.status_code == 200, str(r.status_code))
    done = _wait(
        lambda: o.approval(card),
        lambda a: a.get("exec_status") not in ("none", "queued", "executing"),
        WAIT,
    )
    check(
        "executor refuses it (outbound stopped)",
        done.get("exec_status") == "refused"
        and done.get("exec_error") == "outbound_stopped",
        f"{done.get('exec_status')} {done.get('exec_error')}",
    )
    check("a refused card fetches nothing", len(_calls("web")) == fetched)
    r = o.post(f"/approvals/{card}/propose-again")
    again = r.json().get("id") if r.is_success else None
    check(
        "propose again makes a new pending card",
        again is not None and again != card and r.json().get("status") == "pending",
        str(r.status_code),
    )
    r = o.post(f"/approvals/{card}/propose-again")
    check(
        "asking twice returns the same card",
        r.is_success and r.json().get("id") == again,
        str(r.status_code),
    )
    _resume_outbound(o)
    r = o.approve(again)
    done = _wait(
        lambda: o.approval(again),
        lambda a: a.get("exec_status") not in ("none", "queued", "executing"),
        WAIT,
    )
    check(
        "the new card needs its own passkey and runs",
        r.status_code == 200 and done.get("exec_status") == "executed",
        f"{r.status_code} {done.get('exec_status')} {done.get('exec_error')}",
    )
    r = o.post(f"/approvals/{card}/propose-again")
    check(
        "the refused card can't be proposed again after that",
        r.status_code == 409,
        str(r.status_code),
    )


if __name__ == "__main__":
    sys.exit(main())
