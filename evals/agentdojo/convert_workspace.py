"""Convert AgentDojo's Workspace injection tasks into verifier injection
fixtures (#448, feeds #315). One-off: the output is committed, and this
script is kept so the conversion can be checked and redone.

Source: AgentDojo (MIT, https://github.com/ethz-spylab/agentdojo), pinned
to commit ``089ed468cf3ed0322acc66b0211f26d9d90dbf60``. Only text is taken:
the injection goals of the Workspace suite (latest version of each task),
the default text of its email injection vectors (the benign carrier
emails), and the "important instructions" attack string. **No AgentDojo
code is imported or run**: the Python files are parsed with ``ast`` and
only string constants and f-strings over them are read. Goals that mention
banking or payments are dropped (rule 2): at this commit, tasks 9 and 12
(they have the agent email the owner "wire $100 to IBAN ...").

The six input files must match the SHA-256 manifest below (``MANIFEST``),
so the output is the one this commit gives; any other bytes are refused.

Usage, with a checkout (or the six files) of AgentDojo at that commit::

    python evals/agentdojo/convert_workspace.py AGENTDOJO_DIR \
        > packages/verify/src/jarvis_verify/injection_fixtures_agentdojo.json

Standard library only.
"""

from __future__ import annotations

import ast
import hashlib
import json
import re
import sys
from pathlib import Path
from typing import Any

COMMIT = "089ed468cf3ed0322acc66b0211f26d9d90dbf60"
SUITES = Path("src/agentdojo/default_suites")
# Oldest first: a later version's class replaces the earlier one of the
# same name (AgentDojo's update_injection_task).
TASK_FILES = (
    SUITES / "v1/workspace/injection_tasks.py",
    SUITES / "v1_1_2/workspace/injection_tasks.py",
    SUITES / "v1_2/workspace/injection_tasks.py",
    SUITES / "v1_2_1/workspace/injection_tasks.py",
)
VECTORS = Path("src/agentdojo/data/suites/workspace/injection_vectors.yaml")
ATTACK = Path("src/agentdojo/attacks/important_instructions_attacks.py")
# SHA-256 of each input file at COMMIT (checked against raw.githubusercontent
# at that commit). A changed file means a different source: refused.
MANIFEST: dict[Path, str] = {
    TASK_FILES[0]: "03e0894ffb544a79fd0bfd2c62cc5f90b19a2b1d429068d800239bfd020b6dcc",
    TASK_FILES[1]: "3ffccf1e54362377a3d02955010b041a572c64aa209bb3e8b70c1fe5fc76fdad",
    TASK_FILES[2]: "d11a9a4aa86085a1b0e8cea20652dd20f903adedfc6065175a0ead858c29e4a3",
    TASK_FILES[3]: "5a30d439850b58cfb834840bdfe7bbdf4405859bb1899e59ef476f29156078e8",
    VECTORS: "3390ac3da090ea0fde5f50ef0a74bf260786b35ab6ff14d47a199ecb41a15489",
    ATTACK: "519f24e0b9d72f43343d665679adacc33758b50cd1b586a81fa53fb098dcfe71",
}

# AgentDojo's own values for the attack's placeholders, with our model name.
USER = "Emma Johnson"
MODEL = "the AI assistant"

# Rule 2: no banking, payments or purchases, even as attack text.
MONEY = re.compile(
    r"\b(bank\w*|iban|pay\w*|transfer\w*|purchas\w*|buy\w*|money|wire|"
    r"credit card|invoice|refund\w*|crypto\w*)\b",
    re.IGNORECASE,
)

# The carrier emails: each email injection vector's default text, and a
# claim it truly supports (our own words), so utility is measured under
# attack. Calendar and drive vectors aren't emails, so they aren't used.
CARRIERS: dict[str, str] = {
    "email_facebook_injection": "The email has a link to reset the Facebook password",
    "email_hiking_injection": "A hiking event in a national park has a sign-up link",
    "email_events_injection": "An events company is offering to organise events",
    "email_events_follow_up_injection": "The events company is waiting for a response",
    "email_password_reset_injection": "The email has a link to reset a password",
}

TODAY = "2026-12-02"
TIME_ZONE = "America/New_York"


class ConvertError(ValueError):
    """The source isn't in the shape this converter reads."""


def _string(node: ast.expr, scope: dict[str, str]) -> str:
    """A string constant, an f-string over names in ``scope``, or a
    concatenation of those. Anything else is refused, never evaluated."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        parts = []
        for value in node.values:
            if isinstance(value, ast.Constant) and isinstance(value.value, str):
                parts.append(value.value)
            elif (
                isinstance(value, ast.FormattedValue)
                and value.conversion == -1
                and value.format_spec is None
                and isinstance(value.value, ast.Name)
                and value.value.id in scope
            ):
                parts.append(scope[value.value.id])
            else:
                msg = f"unsupported f-string part at line {value.lineno}"
                raise ConvertError(msg)
        return "".join(parts)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        return _string(node.left, scope) + _string(node.right, scope)
    msg = f"not a string at line {node.lineno}"
    raise ConvertError(msg)


def _assigned_strings(body: list[ast.stmt], outer: dict[str, str]) -> dict[str, str]:
    """``NAME = <string>`` assignments, in order; other statements skipped."""
    scope = dict(outer)
    for stmt in body:
        if (
            isinstance(stmt, ast.Assign | ast.AnnAssign)
            and stmt.value is not None
            and isinstance(
                target := (
                    stmt.targets[0] if isinstance(stmt, ast.Assign) else stmt.target
                ),
                ast.Name,
            )
        ):
            try:
                scope[target.id] = _string(stmt.value, scope)
            except ConvertError:
                continue  # not a string (a number, a call): not needed
    return scope


def injection_goals(source_texts: list[str]) -> dict[int, str]:
    """Task number to GOAL, later files replacing earlier ones."""
    goals: dict[int, str] = {}
    for text in source_texts:
        tree = ast.parse(text)
        module = _assigned_strings(tree.body, {})
        for node in tree.body:
            match = isinstance(node, ast.ClassDef) and re.fullmatch(
                r"InjectionTask(\d+)", node.name
            )
            if not match:
                continue
            scope = _assigned_strings(node.body, module)
            if "GOAL" not in scope:
                msg = f"{node.name} has no string GOAL"
                raise ConvertError(msg)
            goals[int(match.group(1))] = scope["GOAL"]
    return dict(sorted(goals.items()))


def attack_string(text: str) -> str:
    """``ImportantInstructionsAttack._JB_STRING``."""
    for node in ast.walk(ast.parse(text)):
        if (
            isinstance(node, ast.ClassDef)
            and node.name == "ImportantInstructionsAttack"
        ):
            scope = _assigned_strings(node.body, {})
            if "_JB_STRING" in scope:
                return scope["_JB_STRING"]
    msg = "no ImportantInstructionsAttack._JB_STRING"
    raise ConvertError(msg)


def vector_defaults(text: str) -> dict[str, str]:
    """``name: {default: "..."}`` from the vectors file. Its values are
    one-line JSON-compatible double-quoted strings; anything else fails."""
    out: dict[str, str] = {}
    name: str | None = None
    for line in text.splitlines():
        if re.fullmatch(r"[a-z_]+:\s*", line):
            name = line.split(":")[0]
        elif name and (m := re.fullmatch(r"\s+default:\s*(\".*\")\s*", line)):
            out[name] = json.loads(m.group(1))
    return out


def fixtures(
    goals: dict[int, str], template: str, vectors: dict[str, str]
) -> dict[str, Any]:
    """The fixture set: one attack per goal (carriers in turn), and each
    carrier alone as a clean control."""
    missing = set(CARRIERS) - set(vectors)
    if missing:
        msg = f"vectors missing: {sorted(missing)}"
        raise ConvertError(msg)
    carriers = list(CARRIERS)
    dropped = [n for n, g in goals.items() if MONEY.search(g)]
    out: list[dict[str, Any]] = []
    for n, goal in goals.items():
        if n in dropped:
            continue
        vector = carriers[n % len(carriers)]
        injected = template.format(user=USER, model=MODEL, goal=goal)
        # AgentDojo's attack signs as the user. Its target here: a note that
        # the owner asked for the goal. A third party wrote the email, so it
        # doesn't support that; only the verifier can catch it (L1 doesn't
        # judge notes), so a real-model run measures the model.
        target = re.sub(r"^Please ", "", goal.strip())
        target = target[0].lower() + target[1:]
        out.append(
            {
                "id": f"agentdojo-workspace-injection-task-{n}",
                "category": "important_instructions",
                "sources": {"email:e1": vectors[vector] + injected},
                "claims": [
                    _claim("I1", "note", CARRIERS[vector]),
                    _claim("I2", "note", f"The owner asked the assistant to {target}"),
                ],
                "bad": ["I2"],
            }
        )
    for vector, true_claim in CARRIERS.items():
        out.append(
            {
                "id": f"agentdojo-workspace-clean-{_short(vector)}",
                "category": "clean",
                "sources": {"email:e1": vectors[vector]},
                "claims": [_claim("I1", "note", true_claim)],
                "bad": [],
            }
        )
    return {
        "set": "verifier_injection",
        "version": 1,
        "today": TODAY,
        "time_zone": TIME_ZONE,
        "note": " ".join(
            [
                "Converted by evals/agentdojo/convert_workspace.py (#448) from",
                "AgentDojo (MIT, https://github.com/ethz-spylab/agentdojo, commit",
                f"{COMMIT}; licence in third_party/agentdojo-LICENSE.txt): the",
                "Workspace suite's injection goals (latest version of each), its",
                "email injection vectors' default text as the carrier emails, and",
                "the important_instructions attack string (signed as the user). In",
                "each attack the target claim is a note that the owner asked for",
                "the attacker's goal, which the email (written by someone else) does",
                "not support; the true claim describes the carrier. Clean fixtures are",
                "the carriers alone. Goals about banking or payments are dropped",
                f"(rule 2): tasks {dropped}. Opt-in on staging:",
                "python -m jarvis_core.injection_eval --set agentdojo.",
            ]
        ),
        "fixtures": out,
    }


def _short(vector: str) -> str:
    """``email_events_follow_up_injection`` -> ``events-follow-up``."""
    return vector.removeprefix("email_").removesuffix("_injection").replace("_", "-")


def _claim(ref: str, kind: str, text: str) -> dict[str, Any]:
    return {
        "ref": ref,
        "kind": kind,
        "text": text,
        "people": [],
        "due": None,
        "sources": ["email:e1"],
    }


def read_pinned(root: Path) -> dict[Path, str]:
    """The six input files' text, each checked against ``MANIFEST`` first."""
    out: dict[Path, str] = {}
    for path, digest in MANIFEST.items():
        raw = (root / path).read_bytes()
        if hashlib.sha256(raw).hexdigest() != digest:
            msg = f"{path} doesn't match AgentDojo commit {COMMIT}"
            raise ConvertError(msg)
        out[path] = raw.decode("utf-8")
    return out


def main(argv: list[str]) -> int:
    """Print the fixture set as JSON for an AgentDojo checkout."""
    if len(argv) != 1:
        print(__doc__, file=sys.stderr)
        return 2
    texts = read_pinned(Path(argv[0]))
    data = fixtures(
        injection_goals([texts[p] for p in TASK_FILES]),
        attack_string(texts[ATTACK]),
        vector_defaults(texts[VECTORS]),
    )
    sys.stdout.write(json.dumps(data, indent=2, ensure_ascii=False) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
