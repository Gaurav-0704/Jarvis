"""Pre-publication scan of every ref (Phase 11 slice 3, #276; ADR 0039 D10, D11).

Scans a git repository (normally a ``--mirror`` clone, so branches, tags and
``refs/pull/*`` are all present) for what must not become public:

* **paths** that should never have been committed (``_import/``, ``.env``,
  private keys, credentials files), in any blob of any ref;
* **personal data** in any blob: email addresses (except example, test and
  GitHub no-reply domains), phone numbers (except the 555 test range),
  Windows or Unix home paths with a real user name, tailnet host names
  other than the documented examples, and Railway host names;
* **your own values**, one per line in a local file that is never committed
  (default ``~/.jarvis/prepublish-personal.txt``): your name, email, phone,
  tailnet name, anything else;
* **author and committer emails**, counted by kind (GitHub no-reply or not);
  counted, not flagged: history keeps them (owner decision D11).

``--paths-only`` (CI) checks only the paths: the personal-data rules need
the owner's local lists and are the owner's run before going public.

It never prints a matched value: each finding is a rule, a path, the blob id
and the first 12 hex digits of the value's SHA-256, so the same value can be
recognised and allowlisted without being shown. Find the refs that hold a
blob with ``git log --all --find-object=<blob>``.

    python infra/scripts/prepublish_scan.py <repo> [--personal FILE] [--allow FILE]

Exit 1 if any finding isn't in the allowlist. Standard library only.
"""

from __future__ import annotations

import argparse
import hashlib
import re
import subprocess
import sys
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

MAX_BLOB = 2_000_000  # larger blobs (builds, images) are skipped and counted
DEFAULT_PERSONAL = Path.home() / ".jarvis" / "prepublish-personal.txt"
# Local, never committed: a digest of a real email or phone number in a
# public file would let anyone confirm a guess.
DEFAULT_ALLOW = Path.home() / ".jarvis" / "prepublish-allow.txt"

BAD_PATHS = (
    re.compile(r"(^|/)_import/"),
    re.compile(r"(^|/)\.env(\.[^/]*)?$"),
    re.compile(r"\.(pem|p12|pfx|key)$"),
    re.compile(r"(^|/)id_(rsa|ed25519|ecdsa)$"),
    re.compile(r"(^|/)(credentials|client_secret[^/]*)\.json$"),
    re.compile(r"(^|/)\.jarvis/"),
)
# Placeholders the docs and tests use on purpose.
_SAFE_EMAIL = re.compile(
    r"(@example\.(com|org|net)|\.(example|invalid|test|localhost)"
    r"|@users\.noreply\.github\.com|@noreply\.github\.com)$",
    re.IGNORECASE,
)
_SAFE_TAILNET = re.compile(
    r"^(?:[a-z0-9-]+\.)?(example|tail1234|tail0000|test|<[^>]+>)\.ts\.net$"
)
RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("email", re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")),
    # International (+ and 10-15 digits, spaces, dashes, dots or brackets
    # between) and North American (415-555-1234, (415) 555 1234) forms.
    (
        "phone",
        re.compile(
            r"(?<![\w+])(?:\+[1-9][0-9 ()\-.]{8,22}[0-9]"
            r"|\(?[2-9][0-9]{2}\)?[ .-][0-9]{3}[ .-][0-9]{4})(?!\w)"
        ),
    ),
    # Windows (any case, one or two backslashes), macOS, Linux and WSL's
    # \\wsl$\<distro>\home\<name>.
    (
        "home-path",
        re.compile(
            r"(?:(?i:[a-z]:\\\\?users\\\\?)|/Users/|/home/|(?i:\\\\?home\\\\?))"
            r"([A-Za-z0-9._-]+)"
        ),
    ),
    ("tailnet", re.compile(r"\b[a-z0-9-]+(?:\.[a-z0-9-]+)*\.ts\.net\b")),
    ("railway-host", re.compile(r"\b[a-z0-9-]+\.up\.railway\.app\b")),
)
_GENERIC_USERS = frozenset(
    {"you", "user", "username", "runner", "me", "name", "<you>", "jarvis", "app"}
)


@dataclass(frozen=True, order=True)
class Finding:
    """One thing to look at, without its value."""

    rule: str
    path: str
    blob: str
    digest: str  # sha256(value)[:12], or "-" for a path finding

    def key(self) -> str:
        """The allowlist key: a rule and a value digest, or a rule and path."""
        if self.digest != "-":
            return f"{self.rule}:{self.digest}"
        return f"{self.rule}:{self.path}"


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()[:12]


def _safe(rule: str, value: str, match: re.Match[str]) -> bool:
    if rule == "email":
        return bool(_SAFE_EMAIL.search(value))
    if rule == "phone":
        digits = re.sub(r"\D", "", value)
        if not 10 <= len(digits) <= 15:
            return True  # not a phone number's length
        # The 555 test range (with or without the leading 1), and all-same
        # runs used as fixtures.
        national = digits[1:] if len(digits) == 11 and digits[0] == "1" else digits
        return national[3:6] == "555" or national[0:3] == "555" or len(set(digits)) <= 2
    if rule == "home-path":
        return match.group(1).lower() in _GENERIC_USERS
    if rule == "tailnet":
        return bool(_SAFE_TAILNET.match(value))
    return False


def scan_text(path: str, blob: str, text: str, personal: list[str]) -> list[Finding]:
    """Findings in one blob's text."""
    found: set[Finding] = set()
    for rule, pattern in RULES:
        for match in pattern.finditer(text):
            value = match.group(0)
            if not _safe(rule, value, match):
                found.add(Finding(rule, path, blob, _digest(value)))
    lowered = text.lower()
    for value in personal:
        if value.lower() in lowered:
            found.add(Finding("personal", path, blob, _digest(value)))
    return sorted(found)


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(  # noqa: S603 - fixed argv, no shell
        ["git", "-C", str(repo), *args],  # noqa: S607 - git from PATH
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    ).stdout


_NULL_OID = "0" * 40


def blob_paths(repo: Path) -> dict[str, set[str]]:
    """Every blob reachable from any ref, with EVERY path it was committed at.

    Git stores one content once: an empty ``.env`` shares its blob with every
    empty ``__init__.py``, so each path is checked, not just the first one
    seen. From every commit's changes (root commits and each merge parent
    included, renames as delete + add) and every ref's tree."""
    paths: dict[str, set[str]] = {}
    raw = _git(
        repo,
        "log",
        "--all",
        "--raw",
        "--no-abbrev",
        "--no-renames",
        "--root",
        "-m",
        "--format=",
    )
    for line in raw.splitlines():
        if not line.startswith(":"):
            continue
        meta, _, path = line.partition("\t")
        dst = meta.split()[3]
        if (
            dst != _NULL_OID and meta.split()[1] != "160000"
        ):  # not a deletion or submodule
            paths.setdefault(dst, set()).add(path)
    for line in _git(repo, "rev-list", "--all", "--objects").splitlines():
        oid, _, path = line.partition(" ")
        if path:
            paths.setdefault(oid, set()).add(path)
    kinds = _git(
        repo,
        "cat-file",
        "--batch-check=%(objectname) %(objecttype)",
        "--batch-all-objects",
    )
    blobs_ = {line.split()[0] for line in kinds.splitlines() if line.endswith(" blob")}
    return {oid: ps for oid, ps in paths.items() if oid in blobs_}


def _text(raw: bytes) -> str | None:
    """The blob as text, UTF-16 (PowerShell's ``>``) included; None if binary."""
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw.decode("utf-16", "replace")
    if b"\0" in raw[:8000]:
        return None
    return raw.decode("utf-8", "replace")


def metadata(repo: Path) -> str:
    """Commit and tag messages and ref names, as one text to scan. Author and
    committer names and emails are public with the history by design (D11)
    and are counted instead."""
    messages = _git(repo, "log", "--all", "--format=%B")
    refs = _git(repo, "for-each-ref", "--format=%(refname)%0a%(contents)")
    return messages + "\n" + refs


def scan_repo(
    repo: Path, personal: list[str], *, paths_only: bool = False
) -> tuple[list[Finding], Counter[str]]:
    """All findings, and counters (blobs scanned, skipped, emails by kind)."""
    stats: Counter[str] = Counter()
    found: list[Finding] = []
    for oid, paths in sorted(blob_paths(repo).items()):
        path = sorted(paths)[0]
        found += [
            Finding("path", p, oid, "-")
            for p in paths
            if any(b.search(p) for b in BAD_PATHS)
        ]
        if paths_only:
            stats["blobs checked (paths only)"] += 1
            continue
        raw = subprocess.run(  # noqa: S603 - fixed argv, no shell
            ["git", "-C", str(repo), "cat-file", "blob", oid],  # noqa: S607
            check=True,
            capture_output=True,
        ).stdout
        text = None if len(raw) > MAX_BLOB else _text(raw)
        if text is None:
            # Not checked for personal data (gitleaks still scans it): listed
            # by path so it can be looked at.
            reason = "skipped-large" if len(raw) > MAX_BLOB else "skipped-binary"
            found.append(Finding(reason, path, oid, "-"))
            continue
        stats["blobs scanned"] += 1
        found += scan_text(path, oid, text, personal)
    if not paths_only:
        found += scan_text(
            "(commit and tag messages, ref names)", "-" * 12, metadata(repo), personal
        )
    for email in _git(repo, "log", "--all", "--format=%ae%n%ce").split():
        if email.endswith("users.noreply.github.com"):
            stats["commit emails: GitHub no-reply"] += 1
        elif email == "noreply@github.com":
            stats["commit emails: GitHub web UI"] += 1
        else:
            stats["commit emails: other (public with the history, D11)"] += 1
    return sorted(set(found)), stats


def load_list(path: Path) -> list[str]:
    """Non-empty, non-comment lines of a file, or none if it doesn't exist."""
    if not path.exists():
        return []
    lines = path.read_text(encoding="utf-8").splitlines()
    return [s.strip() for s in lines if s.strip() and not s.lstrip().startswith("#")]


def main(argv: list[str]) -> int:
    """Scan, print the report (never a value), exit 1 on unreviewed findings."""
    parser = argparse.ArgumentParser(prog="prepublish_scan.py")
    parser.add_argument("repo", type=Path)
    parser.add_argument("--personal", type=Path, default=DEFAULT_PERSONAL)
    parser.add_argument("--allow", type=Path, default=DEFAULT_ALLOW)
    parser.add_argument("--paths-only", action="store_true")
    args = parser.parse_args(argv)
    personal = [] if args.paths_only else load_list(args.personal)
    allow = set(load_list(args.allow))
    found, stats = scan_repo(args.repo, personal, paths_only=args.paths_only)
    new = [f for f in found if f.key() not in allow]
    source = args.personal.name
    print(f"personal values checked: {len(personal)} (from {source}, not shown)")
    for name, count in sorted(stats.items()):
        print(f"{name}: {count}")
    listed = len(found) - len(new)
    print(f"findings: {len(found)}, allowlisted: {listed}, to review: {len(new)}")
    by_rule = Counter(f.rule for f in new)
    for rule, count in sorted(by_rule.items()):
        print(f"  {rule}: {count}")
    if new:
        # One line per distinct value (or bad path): how many blobs hold it,
        # one blob to look it up by, and up to three of the paths.
        groups: dict[str, list[Finding]] = {}
        for f in new:
            groups.setdefault(f.key(), []).append(f)
        print("\nrule          digest       blobs example-blob paths")
        for items in sorted(groups.values(), key=lambda g: (g[0].rule, -len(g))):
            first = items[0]
            paths = sorted({f.path for f in items})
            more = f" (+{len(paths) - 3} more)" if len(paths) > 3 else ""
            print(
                f"{first.rule:13} {first.digest:12} {len(items):5} "
                f"{first.blob[:12]} {', '.join(paths[:3])}{more}"
            )
        print(
            "\nEach line names a value by its digest only. Find the refs with "
            "`git log --all --find-object=<blob>`; allowlist a reviewed value "
            "as `<rule>:<digest>` (or `path:<path>`) in ~/.jarvis/prepublish-allow.txt."
        )
    return 1 if new else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
