"""The Personal CEO's turn on a task (#51): plan, department work, L3 review.

Runs after the chat reply is sent (see :mod:`jarvis_core.api.chat`), in its
own database session. Until the job queue (#55) it runs in the API process.
Each run is a ``task_runs`` row: at most one is running per task, and a
message that arrives mid-run gets one more pass from that run (or a note,
past the pass limit; a message is never dropped silently). The running
process refreshes the row's heartbeat every :data:`HEARTBEAT_SECONDS`; a
sweep at startup and every :data:`SWEEP_SECONDS` fails only runs whose
heartbeat is older than :data:`STALE_AFTER`, so overlapping instances
during a deploy don't fail each other's live runs.
Relative dates are read in the owner's time zone (a setting).

Order, for one task:

1. The CEO plans (gate check ``agent:personal_ceo`` / ``task.read``). It
   either answers itself (a question for the owner) or names a department.
   A department is activated only then: on demand, for this task.
2. The department works the brief (gate check with its own actor).
3. The CEO reviews the result (L3). ``accept`` shows it to the owner;
   ``revise`` sends it back once (:data:`MAX_REVISIONS`, in code);
   ``reject``, or a second ``revise``, ends with a plain note.

The kill switch is checked before every model call, so turning it on stops
a run at the next step. No transaction stays open during a model call.
Every step is audited by this code with ids, counts, verdicts and prompt
versions only; prompts, results and message text are never logged.

Results are suggestions. Nothing is saved as a commitment or reminder
until the owner accepts it (#52, #59).
"""

from __future__ import annotations

import logging
import re
import threading
import unicodedata
import uuid
from collections.abc import Callable, Collection, Coroutine, Mapping, Sequence
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from functools import partial
from typing import Any, NoReturn
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import anyio.from_thread
from jarvis_verify import Check, Claim, Level, Report, l0, l1, report, verify
from jarvis_verify.desk import stakes_for
from sqlalchemy import func, or_, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session, sessionmaker

from jarvis_agents import departments, life_admin, personal_ceo
from jarvis_agents.abilities import BY_NAME, claimed, fold, owner_gave
from jarvis_agents.departments import PERSONAL_CEO_ACTOR, Ceo, Department
from jarvis_agents.gateway import BudgetExceededError, Gateway, ProviderError
from jarvis_agents.life_admin import DepartmentResult, ItemKind
from jarvis_agents.output import AgentOutputError
from jarvis_agents.personal_ceo import CeoPlan, Verdict
from jarvis_agents.roles import Role
from jarvis_agents.thread import ThreadMessage
from jarvis_core import (
    audit,
    commitments,
    finance,
    gate,
    owner_data,
    people,
    plan_cost,
    scope_guard,
    verification,
)
from jarvis_core.audit import ref
from jarvis_core.db.models import (
    DEFAULT_TIME_ZONE,
    Capture,
    Message,
    Task,
    TaskRun,
    UserSettings,
)
from jarvis_core.orchestrator import (
    BUDGET_REACHED,
    MODEL_UNAVAILABLE,
    PAUSED_MID_RUN,
    Clock,
    assistant_name,
)
from jarvis_core.personal_marks import FACTS_USED
from jarvis_guardian.dlp import Ref
from jarvis_guardian.policy import Decision

logger = logging.getLogger(__name__)

MAX_REVISIONS = 1
VERIFIER_ACTOR = "agent:verifier"
# Suggestions the owner still accepts. Approval proposals (Phase 3) are HIGH.
STAKES = stakes_for(becomes_approval=False)
SUBJECT = "department_result"
MAX_PASSES = 3
SYSTEM_ACTOR = "system"
# Code's words for a CEO reply that claimed an ability the owner hasn't
# connected (#94, #327). Nothing was done: the CEO has no action tools.
CLAIM_REFUSED = "I can't {what}, so I haven't done that."
# What the Personal CEO's replies are checked for. Not calendar: Life Admin
# rightly says "your next appointment is on Friday" from dates the owner
# gave it, and the calendar result phrasings would refuse that.
PERSONAL_CHECKED = ("email", "email_send", "messages", "bookings", "web", "posts")
HEARTBEAT_SECONDS = 15.0
STALE_AFTER = timedelta(minutes=2)
SWEEP_SECONDS = 60.0
# A run is failed after this long even with a fresh heartbeat: a live but
# stuck process (a hung call, a loop) can't hold a task forever.
RUN_DEADLINE = timedelta(minutes=10)

NO_USABLE_RESULT = (
    "The Personal CEO couldn't get a usable answer for this task. "
    "Try adding detail and posting again."
)
NOT_ACCEPTED = (
    "The Personal CEO didn't accept the result, so nothing is shown. "
    "Try adding detail and posting again."
)
FAILED = "Something went wrong while working on this task. Try posting again."
INTERRUPTED = (
    "Work on this task stopped unexpectedly (most likely a restart), so it "
    "has no answer. Post again to retry."
)
UNANSWERED_LIMIT = (
    "More messages arrived while this task was being worked on. Work stops "
    f"after {MAX_PASSES} rounds to keep costs bounded, so your latest message "
    "wasn't picked up. Post again to continue."
)
UNANSWERED_STOPPED = (
    "Your latest message arrived while work on this task was stopping, so it "
    "wasn't picked up. Post again to continue."
)
OVERDUE = (
    "Work on this task took longer than the time limit and was stopped, so "
    "it has no answer. Try a narrower request, or post again."
)
POSSIBLE_DUPLICATE = " (possibly a duplicate of one you already have)"
ALREADY_SUGGESTED = " (already suggested)"
SUGGESTIONS_HEADER = "Suggestions (none count until you accept them):"
# Notes have no record to accept (#74); the line says so.
NOT_SAVED = " (not saved)"
QUESTIONS_HEADER = "Questions for you:"
HELD_BACK = "{n} suggestion{s} outside what you asked for were held back and not saved."
# The CEO's reply and the department's questions are free text the desk
# didn't check, so they're posted apart from the verified suggestions and
# say so (#64 review, finding 5). The badge sits only on the suggestions.
REPLY_NOT_VERIFIED = "(This reply isn't verified. Only suggestions are.)"


class _Abandon(Exception):  # noqa: N818 - control flow, not an error
    """This run was failed (deadline or sweep): stop without writing more."""


class _Stop(Exception):  # noqa: N818 - control flow, not an error
    """End the run early; ``note`` is the system message to leave, unless
    ``posted`` (the step already left its notes, in order)."""

    def __init__(self, note: str, *, posted: bool = False) -> None:
        super().__init__(note)
        self.note = note
        self.posted = posted


class _Paused(_Stop):
    """The turn stopped before its department to ask first (ADR 0043 D4):
    nothing has run, and a step after it in the same pass waits too."""


# A reply saying something was saved when nothing is until the owner accepts
# it (#622): "I've noted that ...", "Noted!", "It's saved", "I'll remember".
_SAVED_CLAIM = re.compile(
    r"\b(?:i|we)(?:'ve| have|'ll| will)?\s+(?:just\s+|now\s+|already\s+|also\s+)?"
    r"(?:noted|saved|stored|recorded|remembered|logged|filed|jotted|added|kept"
    r"|made\s+a\s+note|taken\s+(?:a\s+)?note|remember|keep\s+(?:that|this|it)\s+in"
    r"\s+mind|note|save|store|record|add)\b"
    r"|^\s*(?:got\s+it[,!.]?\s*|okay[,!.]?\s*|ok[,!.]?\s*)?(?:noted|saved|done)\b"
    r"|\b(?:it|that|this|these|they)(?:'s|'re| is| are| has been| have been)\s+"
    r"(?:now\s+)?(?:noted|saved|stored|recorded|on file|added)\b"
)
_SENTENCES = re.compile(r"[^.!?\n]+[.!?]*[ \t]*\n?|\n")
NOT_SAVED_YET = "Nothing is saved until you accept it below."


def without_save_claims(reply: str) -> str:
    """``reply`` without sentences that say something was saved or noted,
    since nothing is saved until the owner accepts it (#622). If that
    leaves nothing, code says so plainly."""
    kept = [s for s in _SENTENCES.findall(reply) if not _SAVED_CLAIM.search(fold(s))]
    text = "".join(kept).strip()
    if text == reply.strip():
        return reply
    return f"{text} {NOT_SAVED_YET}".strip() if text else NOT_SAVED_YET


def render_reply(reply: str, questions: Sequence[str]) -> str:
    """The CEO's reply and the department's questions, marked as not
    verified. Posted as its own message, without a verification."""
    lines = [reply]
    if questions:
        lines += ["", QUESTIONS_HEADER]
        lines += [f"- {q}" for q in questions]
    lines += ["", REPLY_NOT_VERIFIED]
    return "\n".join(lines)


def render_result(
    result: DepartmentResult,
    flags: Mapping[int, str] | None = None,
    held_back: int = 0,
) -> str | None:
    """The verified suggestions as the owner sees them, or None when there
    are none and nothing was held back. Built by code, after L3, so nothing
    can change between the CEO's review and the owner. Only this message
    carries the verification. ``flags`` adds a marker to an item by index
    (possible duplicates); ``held_back`` says how many items the scope guard
    held back."""
    flags = flags or {}
    lines: list[str] = []
    if result.items:
        lines += [SUGGESTIONS_HEADER]
        for index, item in enumerate(result.items):
            when = item.due_text
            if item.kind is ItemKind.DATE:
                due = f" (on {when})"
            else:
                due = f" (by {when})" if when else ""
            who = f" ({item.who})" if item.who else ""
            if item.direction is not None:
                arrow = "you to" if item.direction.value == "by_me" else "from"
                who = f" ({arrow} {item.who})"
            flag = flags.get(index, "")
            if item.kind is ItemKind.NOTE:
                flag += NOT_SAVED
            kind = item.kind.value.capitalize()
            lines.append(f"- {kind}: {item.text}{who}{due}{flag}")
    if held_back:
        if lines:
            lines.append("")
        lines.append(HELD_BACK.format(n=held_back, s="" if held_back == 1 else "s"))
    return "\n".join(lines) if lines else None


def _thread(db: Session, task: Task) -> list[ThreadMessage]:
    """The task's owner and assistant messages, oldest first, with the
    chat message the task started from at the front."""
    rows = list(
        db.scalars(
            select(Message)
            .where(
                Message.owner_id == task.owner_id,
                Message.task_id == task.id,
                Message.role.in_(("user", "assistant")),
            )
            .order_by(Message.created_at, Message.id)
        ).all()
    )
    if task.origin_message_id is not None and all(
        m.id != task.origin_message_id for m in rows
    ):
        origin = db.get(Message, task.origin_message_id)
        if origin is not None and origin.owner_id == task.owner_id:
            rows.insert(0, origin)
    # A capture's message is cited as the capture itself (#54).
    rows_by_message = db.execute(
        select(Capture.message_id, Capture.id).where(
            Capture.owner_id == task.owner_id,
            Capture.message_id.in_([m.id for m in rows]),
        )
    ).all()
    captured = {message_id: capture_id for message_id, capture_id in rows_by_message}
    return [
        ThreadMessage(
            source_id=Ref.of("capture", captured[m.id])
            if m.id in captured
            else Ref.of("message", m.id),
            role="user" if m.role == "user" else "assistant",
            text=m.body,
        )
        for m in rows
    ]


class _Run:
    """One CEO turn on one task."""

    def __init__(
        self,
        db: Session,
        gateway: Gateway[Any],
        task: Task,
        now: datetime,
        run_id: uuid.UUID | None = None,
    ) -> None:
        self.db = db
        self.gateway = gateway
        self.run_id = run_id
        self.owner_id = task.owner_id
        self.task_id = task.id
        self.target = Ref.of("task", task.id)
        self.clock = Clock(now)
        # The last system note this run left (#392): the one that ended it,
        # when a step stops after posting its own notes.
        self.last_note: uuid.UUID | None = None

    def checked(
        self,
        actor: str,
        text: str,
        check: Collection[str],
        can: Collection[str] = (),
        *,
        given: Collection[str] = (),
        owner_we: bool = False,
        strict: Collection[str] = (),
    ) -> str:
        """A CEO's own words, checked by code before they are shown (#327):
        a claim to have used, or be about to use, one of the abilities in
        ``check`` is replaced by code's words, and the refusal is audited (in
        this transaction, with what it is shown with).

        What the owner has connected doesn't matter here: it says what the
        system holds, not what this model saw. ``can`` names what it did see
        through a reviewed path (Personal Finance: email facts it was given).
        ``given``, ``owner_we`` and ``strict`` are passed to
        :func:`claimed`: what the owner pasted in, whether "we" is the
        owner's business, and which abilities count only on a result."""
        hits = claimed(
            text,
            [n for n in check if n not in can],
            given=given,
            owner_we=owner_we,
            strict=strict,
        )
        if not hits:
            return text
        audit.append(
            self.db,
            owner_id=self.owner_id,
            actor=SYSTEM_ACTOR,
            action="agent.claim_refused",
            target=self.target,
            details={"by": actor, "claim_refused": hits},
        )
        parts = [BY_NAME[n].what for n in hits]
        what = (
            parts[0] if len(parts) == 1 else ", ".join(parts[:-1]) + " or " + parts[-1]
        )
        return CLAIM_REFUSED.format(what=what)

    def checked_all(
        self, actor: str, texts: Sequence[str], check: Collection[str], **kw: Any
    ) -> list[str]:
        """:meth:`checked` on each of a department's questions (#339): they
        are model text shown to the owner too."""
        return [self.checked(actor, t, check, **kw) for t in texts]

    def add(self, role: str, body: str) -> Message:
        row = Message(
            owner_id=self.owner_id,
            task_id=self.task_id,
            role=role,
            body=body,
            created_at=self.clock.next(),
        )
        self.db.add(row)
        self.db.flush()
        if role == "system":
            self.last_note = row.id
        return row

    def alive(self) -> None:
        """Raise :class:`_Abandon` if this run was failed, or fail it now if
        it's past :data:`RUN_DEADLINE`. Checked before and after every model
        call, so a run past its deadline writes nothing more."""
        if self.run_id is None:
            return
        row = self.db.scalar(
            select(TaskRun).where(TaskRun.id == self.run_id).with_for_update()
        )
        if row is None or row.status != "running":
            self.db.rollback()
            raise _Abandon
        overdue = self.db.scalar(select(row.started_at < func.now() - RUN_DEADLINE))
        if overdue:
            _mark_failed(self.db, row, self.clock.next(), reason="deadline")
            self.db.commit()
            raise _Abandon
        self.db.commit()

    def time_left(self) -> timedelta | None:
        """How long this run has before its deadline (None: no run row, as
        in direct calls from tests)."""
        if self.run_id is None:
            return None
        started = self.db.scalar(
            select(TaskRun.started_at).where(TaskRun.id == self.run_id)
        )
        if started is None:
            return timedelta(0)
        now: datetime = self.db.execute(select(func.now())).scalar_one()
        left: timedelta = started + RUN_DEADLINE - now
        return left

    def record(self, actor: str, action: str, details: dict[str, Any]) -> None:
        audit.append(
            self.db,
            owner_id=self.owner_id,
            actor=actor,
            action=action,
            target=self.target,
            details=details,
        )
        self.db.commit()

    def gate_open(self, actor: str) -> None:
        """The gate check every model call makes, on its own: a step that
        holds budget or records a start checks it first (#340)."""
        self.alive()
        verdict = gate.check(
            self.db,
            owner_id=self.owner_id,
            actor=actor,
            action="task.read",
            target=self.target,
        )
        if verdict.decision is not Decision.ALLOW:
            raise _Stop(PAUSED_MID_RUN)
        self.db.commit()

    def call[T](self, actor: str, fn: Callable[[], Coroutine[Any, Any, T]]) -> T:
        """Gate check for ``actor``, then one model call with no open
        transaction. Failures become a :class:`_Stop` with a plain note."""
        self.gate_open(actor)
        try:
            result = anyio.from_thread.run(fn)
        except BudgetExceededError:
            raise _Stop(BUDGET_REACHED) from None
        except ProviderError:
            raise _Stop(MODEL_UNAVAILABLE) from None
        except AgentOutputError as exc:
            logger.warning(
                "agent output refused", extra={"actor": actor, "reason": str(exc)}
            )
            # Kept even though the run stops: the refusal is part of the record.
            self.record(actor, "agent.output_refused", {"reason": str(exc)[:80]})
            self.db.commit()
            raise _Stop(NO_USABLE_RESULT) from None
        self.alive()  # the deadline may have passed during the call
        return result


def inbox_first(result: DepartmentResult) -> DepartmentResult:
    """Put an item's ``email_item:`` source first, so the stored suggestion's
    ``source_ref`` says it came from the inbox (disconnect finds it)."""
    items = tuple(
        replace(
            i,
            sources=tuple(
                sorted(i.sources, key=lambda s: not s.startswith("email_item:"))
            ),
        )
        for i in result.items
    )
    return replace(result, items=items)


# What each Personal CEO department may suggest (slice 5). Personal Finance
# only reminds the owner (no promises or people facts from inbox data);
# Career may also record a promise; Life Admin keeps every kind.
ALLOWED_KINDS: dict[Department, frozenset[ItemKind]] = {
    Department.PERSONAL_FINANCE: frozenset(
        {ItemKind.REMINDER, ItemKind.CHECKLIST, ItemKind.NOTE}
    ),
    Department.CAREER: frozenset(
        {ItemKind.REMINDER, ItemKind.CHECKLIST, ItemKind.NOTE, ItemKind.COMMITMENT}
    ),
}


def _work(run: _Run, task: Task, today: date, time_zone: str) -> None:
    name = assistant_name(run.db, run.owner_id)
    scope = task.scope or task.title
    fence = scope_guard.Scope.of(task)  # fixed when the task started (#58)
    # Read before the thread: a message landing in between is in the thread
    # but not "seen", so its pause is refused (safe), never the reverse.
    seen = plan_cost.last_owner_message(run.db, task)
    thread = _thread(run.db, task)
    if not any(m.role == "user" for m in thread):
        return  # nothing from the owner to work on
    given = owner_gave(m.text for m in thread if m.role == "user")

    # A confirmed plan (ADR 0043 D4) runs as planned, within its amount;
    # a new turn replaces a pause still waiting on this task.
    resumed = take_resumed(run)
    if resumed is not None:
        plan = CeoPlan(department=resumed.department, brief=resumed.brief, reply="")
        within_confirmed(
            run,
            resumed,
            partial(
                _rounds, run, plan, today, time_zone, name, scope, fence, thread, given
            ),
        )
        return

    new_turn(run)
    plan = run.call(
        PERSONAL_CEO_ACTOR,
        partial(
            personal_ceo.plan_task,
            run.gateway,
            owner_id=run.owner_id,
            assistant_name=name,
            scope=scope,
            thread=thread,
        ),
    )
    estimate = (
        None
        if plan.department is None
        else plan_cost.turn_estimate_usd(
            run.gateway,
            ceo=Ceo.PERSONAL,
            department=plan.department,
            scope=scope,
            brief=plan.brief,
            thread=thread,
            rounds=MAX_REVISIONS + 1,
            extra="".join(
                f"{i} {t}"
                for i, t in _facts_for(
                    run, plan.department, today, time_zone, scope, thread
                ).lines
            ),
        )
    )
    # Written before any facts are read: nothing from email was seen. The
    # budget line is code's, never the model's (ADR 0043 D1).
    reply = run.checked(PERSONAL_CEO_ACTOR, plan.reply, PERSONAL_CHECKED, given=given)
    # The CEO's own words are marked as not verified, as Business does
    # (#621); the budget line stays last, where the client reads it.
    run.add(
        "assistant",
        f"{reply}\n\n{REPLY_NOT_VERIFIED}\n{budget_line(run, estimate)}",
    )
    run.record(
        PERSONAL_CEO_ACTOR,
        "agent.plan",
        {
            "department": plan.department.value if plan.department else "none",
            "cost": plan.cost.value,
            "prompt": plan.prompt_ref,
            "model_request_id": ref(plan.request_id),
        },
    )
    if plan.department is None or estimate is None:
        return
    ask_first(run, plan.department, plan.brief, estimate, seen)
    _rounds(run, plan, today, time_zone, name, scope, fence, thread, given)


def _facts_for(
    run: _Run,
    department: Department,
    today: date,
    time_zone: str,
    scope: str,
    thread: Sequence[ThreadMessage],
) -> owner_data.OwnerFacts:
    """Personal Finance sees code-rendered bill and order lines from the
    inbox reader (never email text). Life Admin sees what the app already
    holds about the people and plans asked about (#619, #618), written by
    code from the owner's records. Career sees the thread only."""
    if department is Department.PERSONAL_FINANCE:
        lines = finance.email_facts(run.db, run.owner_id, today)
        return owner_data.OwnerFacts(tuple(lines), from_email=bool(lines))
    if department is Department.LIFE_ADMIN:
        mine = [m.text for m in thread if m.role == "user"]
        words = "\n".join([scope, *mine])
        return owner_data.owner_facts(
            run.db,
            run.owner_id,
            today=today,
            zone=_zone(time_zone),
            words=words,
            task_id=run.task_id,
            # Names from the current message first, then the thread newest
            # first, then the scope (#640 review).
            names_from=[*reversed(mine), scope],
        )
    return owner_data.OwnerFacts((), from_email=False)


def _zone(name: str) -> ZoneInfo:
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        return ZoneInfo("UTC")


def answers_only_from_records(
    result: DepartmentResult, records: Collection[str]
) -> bool:
    """Whether every note in ``result`` cites only the owner's settled
    records (accepted or confirmed, from the facts block), never the thread
    or a record still waiting to be accepted. Such notes answer a question
    about what the app holds (#619) and aren't saved."""
    notes = [i for i in result.items if i.kind is ItemKind.NOTE]
    return bool(notes) and all(
        i.sources and set(i.sources) <= set(records) for i in notes
    )


# A note answering from the owner's records says what those records say
# (#640 review): the guard checks what a note says, not only what it cites,
# so pasted thread text can't ride on a settled line.
NOTE_MAX_CHARS = 240
RECORD_NOTE_REASONS = frozenset({"record_not_accepted", "note_not_in_records"})
# Exact tokens: links (any "word.word"), email addresses, numbers. Spelt-out
# dots ("evil dot xyz", "evil (dot) shop", "evil[.]com", "evil . com") are
# made real dots first.
_SPELT_DOT = re.compile(
    r"\s*(?:[\(\[\{]\s*(?:dot|\.)\s*[\)\]\}]|\s\.\s)\s*|\s+dot\s+", re.IGNORECASE
)
_LINK = re.compile(r"https?://\S+|[\w.+-]+@[\w-]+(?:\.[\w-]+)+|\b\w+(?:\.\w{2,})+\b")
_NUMBER = re.compile(r"\d+")
# Hidden characters: every format (Cf) character, plus the other Unicode
# default-ignorable code points (combining grapheme joiner, Hangul fillers,
# variation selectors, Mongolian ones, tags).
_IGNORABLE = re.compile(
    "[\u034f\u115f\u1160\u17b4\u17b5\u180b-\u180f\u3164\ufe00-\ufe0f\uffa0"
    "\U0001bca0-\U0001bca3\U000e0000-\U000e0fff]"
)
# Common words that may start a sentence; any other capitalised word there
# is checked like a name.
_STARTERS = frozenset(
    [
        "a",
        "an",
        "and",
        "as",
        "at",
        "be",
        "but",
        "buy",
        "by",
        "call",
        "check",
        "do",
        "does",
        "for",
        "from",
        "get",
        "he",
        "her",
        "his",
        "how",
        "i",
        "if",
        "in",
        "is",
        "it",
        "its",
        "keep",
        "let",
        "make",
        "my",
        "no",
        "not",
        "note",
        "of",
        "on",
        "or",
        "our",
        "pay",
        "please",
        "plan",
        "remember",
        "remind",
        "send",
        "she",
        "so",
        "some",
        "that",
        "the",
        "their",
        "them",
        "then",
        "there",
        "these",
        "they",
        "this",
        "to",
        "today",
        "tomorrow",
        "try",
        "we",
        "what",
        "when",
        "where",
        "which",
        "who",
        "will",
        "with",
        "you",
        "your",
        "yes",
        "ask",
        "book",
        "bring",
        "meet",
        "pick",
        "find",
        "follow",
        "reply",
        "wish",
    ]
)
_WORD = re.compile(r"[^\W\d_][\w'-]*")
_PLAIN = frozenset(
    [
        "about",
        "after",
        "also",
        "been",
        "before",
        "being",
        "could",
        "does",
        "from",
        "have",
        "here",
        "into",
        "just",
        "like",
        "more",
        "most",
        "must",
        "only",
        "over",
        "said",
        "says",
        "should",
        "some",
        "such",
        "than",
        "that",
        "their",
        "them",
        "then",
        "there",
        "these",
        "they",
        "this",
        "those",
        "very",
        "were",
        "what",
        "when",
        "where",
        "which",
        "while",
        "will",
        "with",
        "would",
        "your",
        "yours",
        "you're",
        "you've",
        "person",
        "people",
        "record",
        "records",
        "list",
        "listed",
        "saved",
        "shows",
        "someone",
        "something",
        "open",
        "task",
        "tasks",
    ]
)


def _visible(text: str) -> str:
    """Text without format (Cf) characters: zero-width, bidi, tags."""
    return "".join(c for c in text if unicodedata.category(c) != "Cf")


def _bare(word: str) -> str:
    """A word folded, without a possessive ending (straight or curly)."""
    return fold(word).removesuffix("'s").removesuffix("\u2019s").strip("'\u2019-")


def note_grounded(text: str, cited: Sequence[str]) -> bool:
    """Whether a note says only what its cited record lines say: short;
    every link, email address, whole number, capitalised name and
    non-Latin-script word in it appears in them; and most of its other
    words do too. Read after Unicode normalising and stripping hidden
    characters, so lookalikes and zero-width tricks don't slip past."""
    norm = unicodedata.normalize("NFKC", _IGNORABLE.sub("", _visible(text)))
    if len(norm) > NOTE_MAX_CHARS:
        return False
    hay = fold(" ".join(cited))
    tokens = {t.strip(".,;:()[]") for t in hay.split()}
    hay_words = {_bare(w) for w in _WORD.findall(hay)}
    folded = fold(norm)
    linked = _SPELT_DOT.sub(".", norm)
    if any(fold(t).strip(".,;:()[]") not in tokens for t in _LINK.findall(linked)):
        return False
    hay_numbers = set(_NUMBER.findall(hay))
    if any(n not in hay_numbers for n in _NUMBER.findall(folded)):
        return False
    for sentence in re.split(r"[.!?:;]\s+|\n", norm):
        found = _WORD.findall(sentence)
        names = [
            w
            for n, w in enumerate(found)
            if w[0].isupper() and (n > 0 or _bare(w) not in _STARTERS)
        ]
        if any(_bare(w) not in hay_words for w in names):
            return False
    all_words = [_bare(w) for w in _WORD.findall(norm)]
    if any(
        w not in hay for w in all_words if any(c.isalpha() and c > "\u024f" for c in w)
    ):
        return False  # a non-Latin-script word the records don't hold
    words = [w for w in all_words if len(w) > 3 and w not in _PLAIN]
    return not words or sum(w in hay for w in words) * 2 >= len(words)


def record_notes_held(
    result: DepartmentResult,
    records: Collection[str],
    settled: Collection[str],
    lines: Mapping[str, str],
) -> list[scope_guard.Blocked]:
    """Life Admin notes that cite the owner's records but may not answer
    from them, whatever the task's kinds: a record not yet accepted (a
    suggested promise, a proposed event), or text the cited lines don't
    hold."""
    held: list[scope_guard.Blocked] = []
    for index, item in enumerate(result.items, start=1):
        cited = set(item.sources) & set(records)
        if item.kind is not ItemKind.NOTE or not cited:
            continue
        if not cited <= set(settled):
            held.append(scope_guard.Blocked(index, "note", "record_not_accepted"))
        elif set(item.sources) <= set(records) and not note_grounded(
            item.text, [lines[s] for s in sorted(cited)]
        ):
            held.append(scope_guard.Blocked(index, "note", "note_not_in_records"))
    return held


def budget_line(run: _Run, estimate: Decimal | None) -> str:
    """The plan message's last line: what the rest of the turn may spend."""
    left = plan_cost.left_today_usd(run.db, run.gateway, run.owner_id, run.clock.next())
    return plan_cost.budget_line(estimate, left)


def take_resumed(run: _Run) -> plan_cost.Resumed | None:
    """Take (consume) the confirmed plan waiting for this task, if any.
    Called only by a pass that runs a work step, so a pass without one
    leaves it for the pass that does."""
    resumed = plan_cost.take_confirmed(
        run.db, run.owner_id, run.task_id, run.clock.next()
    )
    run.db.commit()
    return resumed


def new_turn(run: _Run) -> None:
    """A new plan is about to be made: a pause still pending on this task
    is replaced (its id becomes ``other_turn``). Only a new turn does this."""
    plan_cost.supersede_open(run.db, run.owner_id, run.task_id, run.clock.next())
    run.db.commit()


def ask_first(
    run: _Run,
    department: Department,
    brief: str,
    estimate: Decimal,
    seen: uuid.UUID | None,
    board_usd: Decimal = Decimal(0),
) -> None:
    """Stop before the department runs when the turn may spend more than
    the owner's ask-first amount: store the plan and a single-use id the
    app's "Go ahead" sends, bound to ``seen`` (the newest owner message
    the plan saw), and leave a note (ADR 0043 D4)."""
    limit = plan_cost.threshold_usd(run.db, run.owner_id)
    if estimate <= limit:
        return
    pause(run, department, brief, estimate, limit, seen, board_usd)


def pause(
    run: _Run,
    department: Department,
    brief: str,
    estimate: Decimal,
    limit: Decimal,
    seen: uuid.UUID | None,
    board_usd: Decimal,
) -> NoReturn:
    """See :func:`ask_first`. Ends the run as stopped; nothing has run."""
    task = run.db.get(Task, run.task_id)
    if task is None:  # pragma: no cover - the pass checked it
        raise _Stop(NO_USABLE_RESULT)
    row = plan_cost.new_pause(
        run.db,
        task=task,
        run_id=run.run_id,
        department=department,
        brief=brief,
        estimate=estimate,
        now=run.clock.next(),
        seen_message_id=seen,
        board_usd=board_usd,
    )
    note = plan_cost.PAUSED.format(
        estimate=plan_cost.dollars(estimate), limit=plan_cost.dollars(limit)
    )
    run.add("system", note)
    run.record(
        SYSTEM_ACTOR,
        "plan.paused",
        {
            "confirmation": Ref.of("plan_confirmation", row.id),
            "estimate_usd": plan_cost.dollars(estimate),
            "limit_usd": plan_cost.dollars(limit),
        },
    )
    raise _Paused("", posted=True)


def within_confirmed(
    run: _Run, resumed: plan_cost.Resumed, body: Callable[[], None]
) -> None:
    """Run a confirmed turn's rounds inside a budget envelope of exactly
    their share of the amount (the Board's share, if any, is held by the
    Board), through a capped gateway view: a call that doesn't fit what is
    left is refused and the turn stops with the budget note. The amount is
    never raised (ADR 0043 D4)."""
    run.record(
        SYSTEM_ACTOR,
        "plan.resumed",
        {
            "confirmation": Ref.of("plan_confirmation", resumed.confirmation_id),
            "estimate_usd": plan_cost.dollars(resumed.estimate_usd),
        },
    )
    outer = run.gateway
    try:
        envelope = anyio.from_thread.run(
            partial(outer.hold_budget, run.owner_id, Role.DEPARTMENT, resumed.work_usd)
        )
    except BudgetExceededError:
        raise _Stop(BUDGET_REACHED) from None
    run.gateway = outer.capped(envelope)
    try:
        body()
    finally:
        run.gateway = outer
        anyio.from_thread.run(outer.release_budget, envelope)


def _rounds(
    run: _Run,
    plan: CeoPlan,
    today: date,
    time_zone: str,
    name: str,
    scope: str,
    fence: scope_guard.Scope,
    thread: list[ThreadMessage],
    given: frozenset[str],
) -> None:
    """The department's rounds for a planned turn: work, scope guard,
    verification desk, CEO review; up to ``MAX_REVISIONS`` revisions."""
    if plan.department is None:
        return
    spec = departments.spec(plan.department)
    given_facts = _facts_for(run, plan.department, today, time_zone, scope, thread)
    facts = list(given_facts.lines)
    from_email = given_facts.from_email
    # A Life Admin note may answer only from settled records: never from a
    # suggested promise or a proposed event, which injected text can make.
    records = given_facts.settled
    lines = dict(facts)
    allowed = ALLOWED_KINDS.get(plan.department)
    if from_email:
        # A code-written marker: this task saw inbox-derived facts, so a
        # Google disconnect redacts it whole (replies, items, held items).
        run.record(spec.actor, FACTS_USED, {"facts": len(facts)})
        run.db.commit()
    notes = ""
    for round_no in range(MAX_REVISIONS + 1):
        result = run.call(
            spec.actor,
            partial(
                life_admin.run,
                run.gateway,
                owner_id=run.owner_id,
                assistant_name=name,
                scope=scope,
                brief=plan.brief,
                thread=thread,
                today=today,
                time_zone=time_zone,
                notes=notes,
                prompt_name=spec.prompt,
                facts=facts,
                allowed_kinds=allowed,
                who_allowed=plan.department is not Department.PERSONAL_FINANCE,
            ),
        )
        run.record(
            spec.actor,
            "agent.work",
            {
                "round": round_no,
                "prompt": result.prompt_ref,
                "model_request_id": ref(result.request_id),
                "items": len(result.items),
                "questions": len(result.questions),
                "kinds": sorted({i.kind.value for i in result.items}),
            },
        )
        # Scope guard (#58): items outside the task's scope are held back
        # and audited before anything is verified, shown or stored. Life
        # Admin notes that cite only the owner's records answer the
        # question (#619); they are never saved, so they pass as a note
        # even when the router's kinds left notes out. A note from the
        # thread (pasted text) is still held back, and so is every other
        # kind and every other department's note.
        round_fence = fence
        if plan.department is Department.LIFE_ADMIN and answers_only_from_records(
            result, records
        ):
            round_fence = replace(fence, kinds=fence.kinds | {ItemKind.NOTE.value})
        kept, blocked = scope_guard.check_items(round_fence, result.items)
        if plan.department is Department.LIFE_ADMIN:
            extra = [
                b
                for b in record_notes_held(result, lines, records, lines)
                if b.item not in {x.item for x in blocked}
            ]
            if extra:
                out = {b.item for b in extra}
                kept = [
                    i
                    for n, i in enumerate(result.items, 1)
                    if n not in out and n not in {x.item for x in blocked}
                ]
                blocked = sorted([*blocked, *extra], key=lambda b: b.item)
        held = len(blocked)
        if blocked:
            scope_guard.hold(
                run.db,
                owner_id=run.owner_id,
                task_id=run.task_id,
                round_no=round_no,
                items=result.items,
                # A record note held for what it says is stored under the
                # existing reason (no schema change); the audit entry below
                # keeps the exact one. Own held reasons: #649.
                blocked=[
                    replace(b, reason="kind_not_in_scope")
                    if b.reason in RECORD_NOTE_REASONS
                    else b
                    for b in blocked
                ],
            )
            run.record(
                SYSTEM_ACTOR,
                "scope.blocked",
                {
                    "round": round_no,
                    "blocked": [
                        {"item": b.item, "kind": b.kind, "reason": b.reason}
                        for b in blocked
                    ],
                },
            )
            if not kept and not result.questions:
                notes = plan_cost.cap_notes(scope_guard.revision_note(fence, blocked))
                continue
            result = replace(result, items=tuple(kept))
        # Verification desk (#56): L0 and L1 in code, then the independent
        # L2 verifier; any failure goes back to the department as notes.
        checks = _verify(run, name, today, ZoneInfo(time_zone), thread, result, facts)
        claims = verification.claims_from_items(result.items)
        desk = report(STAKES, *checks)
        run.record(
            VERIFIER_ACTOR,
            "agent.verify",
            {
                "round": round_no,
                "levels": desk.as_record(),
                "confidence": desk.confidence.value,
            },
        )
        if not desk.passed:
            _store_round(run, desk, round_no, claims)
            notes = plan_cost.cap_notes(
                "\n".join(n for c in checks for n in c.notes) or "Check the items."
            )
            continue
        review = run.call(
            spec.ceo_actor,
            partial(
                personal_ceo.review_result,
                run.gateway,
                owner_id=run.owner_id,
                assistant_name=name,
                scope=scope,
                brief=plan.brief,
                thread=thread,
                result=result,
                facts=facts,
            ),
        )
        run.record(
            spec.ceo_actor,
            "agent.review",
            {
                "round": round_no,
                "level": "L3",
                "verdict": review.verdict.value,
                "prompt": review.prompt_ref,
                "model_request_id": ref(review.request_id),
            },
        )
        if review.verdict is Verdict.ACCEPT:
            if from_email:
                result = inbox_first(result)
            # Commitment items become suggestions for the owner to accept
            # (#52); same transaction as the message that shows them.
            # Wants and dates become suggested facts on people cards (#53).
            stored = {
                **commitments.suggest(
                    run.db,
                    owner_id=run.owner_id,
                    task_id=run.task_id,
                    items=result.items,
                    actor=spec.actor,
                ),
                **people.suggest_facts(
                    run.db,
                    owner_id=run.owner_id,
                    task_id=run.task_id,
                    items=result.items,
                    actor=spec.actor,
                ),
            }
            flags = {
                i: ALREADY_SUGGESTED if s.identical else POSSIBLE_DUPLICATE
                for i, s in stored.items()
                if s.duplicate_of is not None
            }
            reply = run.checked(
                PERSONAL_CEO_ACTOR,
                review.reply,
                PERSONAL_CHECKED,
                can=("email",) if from_email else (),  # it was given email facts
                given=given,
            )
            questions = run.checked_all(
                spec.actor,
                result.questions,
                PERSONAL_CHECKED,
                can=("email",) if from_email else (),
                given=given,
            )
            reply = without_save_claims(reply)  # nothing is saved yet (#622)
            run.add("assistant", render_reply(reply, questions))
            body = render_result(result, flags, held)
            shown = run.add("assistant", body) if body is not None else None
            verification.store(
                run.db,
                owner_id=run.owner_id,
                report=report(STAKES, *checks, Check(Level.L3, passed=True)),
                subject=SUBJECT,
                # On the suggestions only (none: recorded, shown on nothing).
                message_id=shown.id if shown is not None and result.items else None,
                task_id=run.task_id,
                round_no=round_no,
                actor=VERIFIER_ACTOR,
                claims=claims,
            )
            run.db.commit()
            return
        l3 = Check(Level.L3, passed=False, problems=(f"L3:{review.verdict.value}",))
        _store_round(run, report(STAKES, *checks, l3), round_no, claims)
        if review.verdict is Verdict.REJECT:
            break
        notes = plan_cost.cap_notes(review.notes)
    raise _Stop(NOT_ACCEPTED)


def _store_round(
    run: _Run,
    desk: Report,
    round_no: int,
    claims: Sequence[Claim],
    subject: str = SUBJECT,
) -> None:
    """Record a round that didn't produce a result, and commit it now: a
    run that ends unaccepted rolls back what's uncommitted."""
    verification.store(
        run.db,
        owner_id=run.owner_id,
        report=desk,
        subject=subject,
        task_id=run.task_id,
        round_no=round_no,
        actor=VERIFIER_ACTOR,
        claims=claims,
    )
    run.db.commit()


def _verify(
    run: _Run,
    name: str,
    today: date,
    zone: ZoneInfo,
    thread: list[ThreadMessage],
    result: DepartmentResult,
    facts: Sequence[tuple[str, str]] = (),
) -> list[Check]:
    """L0, L1 and, if they pass, L2 for one department result. ``facts``
    (source id, code-rendered line) are sources too (Personal Finance)."""
    claims = verification.claims_from_items(result.items)
    texts = {**verification.source_text(thread), **dict(facts)}
    grounding = l1(claims, texts, today=today, owner_zone=zone)
    checks = [
        l0(claims, owns=verification.owner_sources(run.db, run.owner_id), today=today),
        grounding,
    ]
    if all(c.passed for c in checks):
        checks.append(
            run.call(
                VERIFIER_ACTOR,
                partial(
                    verify,
                    run.gateway,
                    owner_id=run.owner_id,
                    assistant_name=name,
                    stakes=STAKES,
                    today=today,
                    claims=claims,
                    source_text=texts,
                    flagged={code.partition(":")[0] for code in grounding.flags},
                    owner_zone=zone,
                ),
            )
        )
    return checks


def _stale() -> Any:
    """SQL: this running row's last sign of life is older than STALE_AFTER.
    Uses the database clock, so instances with skewed clocks agree."""
    return func.coalesce(TaskRun.heartbeat_at, TaskRun.started_at) < (
        func.now() - STALE_AFTER
    )


def _overdue() -> Any:
    """SQL: this run started more than RUN_DEADLINE ago (heartbeat or not)."""
    return TaskRun.started_at < func.now() - RUN_DEADLINE


def _mark_failed(
    db: Session, row: TaskRun, at: datetime, *, reason: str = "no_heartbeat"
) -> None:
    """Fail a run (in the caller's transaction): note and audit."""
    row.status = "failed"
    row.finished_at = at
    row.rerun = False
    note = OVERDUE if reason == "deadline" else INTERRUPTED
    row.outcome = "failed"
    row.note_id = _note(db, row.owner_id, row.task_id, note, at)
    audit.append(
        db,
        owner_id=row.owner_id,
        actor=SYSTEM_ACTOR,
        action="task.run.failed",
        target=Ref.of("task", row.task_id),
        details={"run": ref(row.id), "reason": reason},
    )


def claim_run(
    db: Session,
    *,
    owner_id: uuid.UUID,
    task_id: uuid.UUID,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> uuid.UUID | None:
    """Start a run on ``task_id``, or join the one already running.

    In the caller's transaction. Returns the new run's id, which the caller
    hands to :func:`run_task` once committed. Returns None when a live run
    is active: it's flagged to take one more pass, so the new message is
    answered by that run (or gets a note if it can't be). A running row
    whose heartbeat has stopped is failed first, so a dead run never
    swallows the message.
    """
    stale = db.scalar(
        select(TaskRun)
        .where(
            TaskRun.task_id == task_id,
            TaskRun.owner_id == owner_id,
            TaskRun.status == "running",
            or_(_stale(), _overdue()),
        )
        .with_for_update(skip_locked=True)
    )
    if stale is not None:
        overdue = db.scalar(select(stale.started_at < func.now() - RUN_DEADLINE))
        _mark_failed(db, stale, now(), reason="deadline" if overdue else "no_heartbeat")
        db.flush()
    for _ in range(2):
        run_id = db.scalar(
            pg_insert(TaskRun)
            .values(
                id=uuid.uuid4(),
                owner_id=owner_id,
                task_id=task_id,
                heartbeat_at=func.now(),
            )
            .on_conflict_do_nothing(
                index_elements=[TaskRun.task_id],
                index_where=text("status = 'running'"),
            )
            .returning(TaskRun.id)
        )
        if run_id is not None:
            return uuid.UUID(str(run_id))
        joined = db.scalar(
            update(TaskRun)
            .where(
                TaskRun.task_id == task_id,
                TaskRun.owner_id == owner_id,
                TaskRun.status == "running",
            )
            .values(rerun=True)
            .returning(TaskRun.id)
        )
        if joined is not None:
            return None
        # The active run finished in between: try to start a new one.
    msg = "could not start or join a run"
    raise RuntimeError(msg)


def _note(
    db: Session, owner_id: uuid.UUID, task_id: uuid.UUID, body: str, at: datetime
) -> uuid.UUID:
    """Leave a system note in the task's thread; returns its id."""
    row = Message(
        id=uuid.uuid4(),
        owner_id=owner_id,
        task_id=task_id,
        role="system",
        body=body,
        created_at=at,
    )
    db.add(row)
    return row.id


def _owner_today(db: Session, owner_id: uuid.UUID, now: datetime) -> tuple[date, str]:
    """Today's date in the owner's time zone, and the zone's name."""
    name = db.scalar(
        select(UserSettings.time_zone).where(UserSettings.owner_id == owner_id)
    )
    try:
        zone = ZoneInfo(name or DEFAULT_TIME_ZONE)
    except (ZoneInfoNotFoundError, ValueError):
        zone = ZoneInfo(DEFAULT_TIME_ZONE)
    return now.astimezone(zone).date(), zone.key


def _one_pass(
    db: Session,
    gateway: Gateway[Any],
    owner_id: uuid.UUID,
    task_id: uuid.UUID,
    now: datetime,
    run_id: uuid.UUID | None = None,
) -> bool:
    """One CEO turn. False when the run should stop (task gone or closed,
    or a step stopped with a note)."""
    task = db.get(Task, task_id)
    if task is None or task.owner_id != owner_id or task.status != "open":
        return False
    today, zone = _owner_today(db, owner_id, now)
    run = _Run(db, gateway, task, now, run_id)
    try:
        if task.ceo == Ceo.BUSINESS.value:
            # Same run, heartbeat and limits; the Business CEO's steps (#133).
            from jarvis_core import business  # imports this module

            business.work(run, task, today, zone)
        elif task.ceo == Ceo.ENGINEERING.value:
            # The Engineering department's steps (Phase 7, #210).
            from jarvis_core import engineering  # imports this module

            engineering.work(run, task, today, zone)
        else:
            _work(run, task, today, zone)
    except _Abandon:
        return False  # failed by the deadline or a sweep, which left the note
    except _Stop as stop:
        db.rollback()
        if not stop.posted:
            run.add("system", stop.note)
        # The note that ended the run, for its outcome (#392): this stop's,
        # or the last one a step posted (and committed) before stopping.
        ended_by = run.last_note
        kept = ended_by is not None and db.get(Message, ended_by) is not None
        if run_id is not None and kept:
            db.execute(
                update(TaskRun)
                .where(TaskRun.id == run_id, TaskRun.status == "running")
                .values(note_id=ended_by)
            )
        db.commit()
        return False
    return True


def _locked_run(
    db: Session, run_id: uuid.UUID, owner_id: uuid.UUID, task_id: uuid.UUID
) -> TaskRun | None:
    """The run's row under lock, if it's this run and still running."""
    row = db.get(TaskRun, run_id, with_for_update=True)
    if (
        row is None
        or row.owner_id != owner_id
        or row.task_id != task_id
        or row.status != "running"
    ):
        db.rollback()
        return None
    return row


def _settle(
    db: Session,
    row: TaskRun,
    status: str,
    now: datetime,
    why: str,
    note_id: uuid.UUID | None = None,
) -> None:
    """Close a locked running row. A message that arrived and won't get a
    pass is answered with a note: it's never dropped silently.

    The outcome (#392) says how it ended: ``failed``; ``answered`` when it
    ran to its answer (``why`` is "limit": no further pass to take); or
    ``stopped`` when it ended early. ``note_id`` is the note that ended a
    failed run; a stopped run's note was recorded when it stopped."""
    row.status = status
    row.finished_at = now
    if status == "failed":
        row.outcome = "failed"
        row.note_id = note_id
    else:
        row.outcome = "answered" if why == "limit" else "stopped"
    if row.rerun:
        row.rerun = False
        if status == "done":  # a failed run already says to post again
            note = UNANSWERED_LIMIT if why == "limit" else UNANSWERED_STOPPED
            _note(db, row.owner_id, row.task_id, note, now)


def _start_pass(
    db: Session, run_id: uuid.UUID, owner_id: uuid.UUID, task_id: uuid.UUID
) -> bool:
    row = _locked_run(db, run_id, owner_id, task_id)
    if row is None:
        return False
    row.passes += 1
    db.commit()
    return True


def _another_pass(
    db: Session,
    run_id: uuid.UUID,
    owner_id: uuid.UUID,
    task_id: uuid.UUID,
    now: datetime,
) -> bool:
    """Take another pass if a message arrived during this one; otherwise
    finish the run, in the same locked transaction, so a message posted
    right now either sets ``rerun`` before this check or starts a new run
    after it. Past :data:`MAX_PASSES`, the waiting message gets a note."""
    row = _locked_run(db, run_id, owner_id, task_id)
    if row is None:
        return False
    if row.rerun and row.passes < MAX_PASSES:
        row.rerun = False
        db.commit()
        return True
    _settle(db, row, "done", now, "limit")
    db.commit()
    return False


def _finish(
    db: Session,
    run_id: uuid.UUID,
    owner_id: uuid.UUID,
    task_id: uuid.UUID,
    status: str,
    now: datetime,
    note_id: uuid.UUID | None = None,
) -> None:
    """Close the run if it's still running (it stopped early or failed)."""
    try:
        row = _locked_run(db, run_id, owner_id, task_id)
        if row is None:
            return
        _settle(db, row, status, now, "stopped", note_id)
        db.commit()
    except Exception:
        db.rollback()
        logger.error("task run not closed", extra={"run": ref(run_id)})


class Heartbeat:
    """Keeps a running row's ``heartbeat_at`` fresh from a daemon thread,
    in its own sessions, while this process works on the run. The sweep
    only fails runs whose heartbeat has stopped, so an old instance still
    finishing its runs during a deploy isn't cut off by the new one."""

    def __init__(
        self,
        factory: sessionmaker[Session],
        run_id: uuid.UUID,
        every: float = HEARTBEAT_SECONDS,
    ) -> None:
        self._factory = factory
        self._run_id = run_id
        self._every = every
        self._stop = threading.Event()
        self._thread = threading.Thread(
            target=self._loop, name="task-run-heartbeat", daemon=True
        )

    def beat(self) -> None:
        """Touch the heartbeat once. Never raises."""
        try:
            with self._factory() as db, db.begin():
                db.execute(
                    update(TaskRun)
                    .where(TaskRun.id == self._run_id, TaskRun.status == "running")
                    .values(heartbeat_at=func.now())
                )
        except Exception as exc:
            logger.warning(
                "task run heartbeat failed", extra={"error": type(exc).__name__}
            )

    def _loop(self) -> None:
        while not self._stop.wait(self._every):
            self.beat()

    def __enter__(self) -> Heartbeat:
        self.beat()
        self._thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self._stop.set()
        self._thread.join(timeout=5)


def run_task(
    factory: sessionmaker[Session],
    gateway: Gateway[Any],
    *,
    owner_id: uuid.UUID,
    task_id: uuid.UUID,
    run_id: uuid.UUID,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> None:
    """Run ``run_id`` (from :func:`claim_run`) on ``task_id`` to the end.

    Never raises: it runs after the response is sent, so every outcome ends
    as a message in the task's thread. Only an open task owned by
    ``owner_id`` is worked on. A message that arrived during a pass gets
    one more pass, up to :data:`MAX_PASSES` in all; after that it gets a
    note asking the owner to post again.
    """
    with factory() as db, Heartbeat(factory, run_id):
        status = "done"
        failed_note: uuid.UUID | None = None
        try:
            while _start_pass(db, run_id, owner_id, task_id):
                if not _one_pass(db, gateway, owner_id, task_id, now(), run_id):
                    break
                if not _another_pass(db, run_id, owner_id, task_id, now()):
                    break
        except Exception as exc:
            db.rollback()
            status = "failed"
            # Type only: database errors can carry row values in their text.
            logger.error(
                "personal task failed",
                extra={"task": Ref.of("task", task_id), "error": type(exc).__name__},
            )
            try:
                failed_note = _note(db, owner_id, task_id, FAILED, now())
                db.commit()
            except Exception:
                db.rollback()
                failed_note = None
        finally:
            _finish(db, run_id, owner_id, task_id, status, now(), failed_note)


def fail_stale_runs(
    factory: sessionmaker[Session],
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> int:
    """Fail runs whose heartbeat is older than :data:`STALE_AFTER`, or that
    started more than :data:`RUN_DEADLINE` ago whatever their heartbeat.

    Runs at startup and every :data:`SWEEP_SECONDS` (see ``app.py``). A run
    with a fresh heartbeat belongs to a live process (possibly the old
    instance during a deploy) and is left alone. Each failed run gets a
    note in its task's thread and an audit entry. Returns how many failed.
    """
    with factory() as db:
        candidates = list(
            db.scalars(
                select(TaskRun.id).where(
                    TaskRun.status == "running", or_(_stale(), _overdue())
                )
            )
        )
    failed = 0
    for run_id in candidates:
        with factory() as db, db.begin():
            row = db.scalar(
                select(TaskRun)
                .where(
                    TaskRun.id == run_id,
                    TaskRun.status == "running",
                    or_(_stale(), _overdue()),
                )
                .with_for_update(skip_locked=True)
            )
            if row is None:
                continue  # it beat again, finished, or another sweep has it
            overdue = db.scalar(select(row.started_at < func.now() - RUN_DEADLINE))
            _mark_failed(
                db, row, now(), reason="deadline" if overdue else "no_heartbeat"
            )
            failed += 1
    if failed:
        logger.warning("stale task runs failed", extra={"count": failed})
    return failed
