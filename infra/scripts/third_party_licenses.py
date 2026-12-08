"""Third-party licences of what Jarvis ships (Phase 11 slice 2, #275; D8).

What ships: the core's locked Python runtime (``services/core/requirements.txt``,
installed in the image) and the app's non-dev npm packages
(``apps/mobile/package-lock.json``, built into the web app). Licences come
from the installed Python packages' metadata and from the npm lock file.

    python infra/scripts/third_party_licenses.py           # check (CI: a repo test)
    python infra/scripts/third_party_licenses.py --write   # regenerate the list

Data and code copied into Jarvis's own files (owner-approved reuse, #453)
are listed by hand in COPIED, with their licence notices.

The check fails on a licence that isn't on the allowed list (permissive, or
file-level copyleft used unmodified) unless the package is in REVIEWED with a
reason, and when ``THIRD_PARTY_LICENSES.md`` is out of date. Standard library
only.
"""

from __future__ import annotations

import importlib.metadata
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PY_LOCKS = (ROOT / "services" / "core" / "requirements.txt",)
NPM_LOCK = ROOT / "apps" / "mobile" / "package-lock.json"
OUT = ROOT / "THIRD_PARTY_LICENSES.md"

# Compatible with distributing an MIT project and with how the packages are
# used (unmodified, as separate libraries).
ALLOWED = frozenset(
    {
        "0BSD",
        "Apache-2.0",
        "BlueOak-1.0.0",
        "BSD",  # the bare "BSD License" classifier
        "BSD-2-Clause",
        "BSD-3-Clause",
        "CC-BY-4.0",  # data (browser tables), attributed in the list
        "CC0-1.0",
        "ISC",
        "MIT",
        "MIT-0",
        "MPL-2.0",  # file-level copyleft; files used unmodified
        "PSF-2.0",
        "Python-2.0",
        "Unlicense",
    }
)
# Licences outside ALLOWED, each reviewed for how the package is used.
REVIEWED = {
    "psycopg": "LGPL-3.0: the Postgres driver, used unmodified as a separate "
    "library that can be replaced; no Jarvis code is derived from it",
    "psycopg-binary": "LGPL-3.0: the same driver's prebuilt binary, as psycopg",
}
# Data and code copied into Jarvis's own files (#453): source (with the
# commit read), licence, copyright line, what was copied, and where it is.
# Add an entry in the same PR as the copy.
COPIED: tuple[tuple[str, str, str, str, str], ...] = (
    (
        "Presidio (github.com/data-privacy-stack/presidio, commit b8b8a41)",
        "MIT",
        "Copyright (c) Presidio Contributors.",
        "IBAN length and layout per country (`iban_patterns.py`); the ABA "
        "routing number shape, context words and checksum "
        "(`aba_routing_recognizer.py`); the bank-account context word "
        '"debit" (`us_bank_recognizer.py`) (#451)',
        "`packages/guardian/src/jarvis_guardian/dlp.py`",
    ),
    (
        "dateparser (github.com/scrapinghub/dateparser, v1.5.1, commit 4cb76b6)",
        "BSD-3-Clause",
        "Copyright (c) 2014, Scrapinghub\nAll rights reserved.",
        "Time-zone abbreviations and their UTC offsets (`timezones.py`), as "
        "data only, no dateparser code (#105, #251, #470)",
        "`packages/verify/src/jarvis_verify/zone_data.py`",
    ),
)
MIT_NOTICE = """\
Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE."""
BSD3_NOTICE = """\
Redistribution and use in source and binary forms, with or without
modification, are permitted provided that the following conditions are met:

* Redistributions of source code must retain the above copyright notice, this
  list of conditions and the following disclaimer.

* Redistributions in binary form must reproduce the above copyright notice,
  this list of conditions and the following disclaimer in the documentation
  and/or other materials provided with the distribution.

* Neither the name of DateParser nor the names of its contributors may be used
  to endorse or promote products derived from this software without specific
  prior written permission.

THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS "AS IS"
AND ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT LIMITED TO, THE
IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS FOR A PARTICULAR PURPOSE ARE
DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT HOLDER OR CONTRIBUTORS BE LIABLE
FOR ANY DIRECT, INDIRECT, INCIDENTAL, SPECIAL, EXEMPLARY, OR CONSEQUENTIAL
DAMAGES (INCLUDING, BUT NOT LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR
SERVICES; LOSS OF USE, DATA, OR PROFITS; OR BUSINESS INTERRUPTION) HOWEVER
CAUSED AND ON ANY THEORY OF LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY,
OR TORT (INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE
OF THIS SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE."""
# Licence name as written above the notice, and the notice after the
# copyright line. A copied source under any other licence fails the check.
NOTICES = {
    "MIT": ("MIT License", MIT_NOTICE),
    "BSD-3-Clause": ("BSD 3-Clause License", BSD3_NOTICE),
}
_CLASSIFIERS = {
    "MIT License": "MIT",
    "Apache Software License": "Apache-2.0",
    "BSD License": "BSD",
    "ISC License (ISCL)": "ISC",
    "Mozilla Public License 2.0 (MPL 2.0)": "MPL-2.0",
    "Python Software Foundation License": "PSF-2.0",
}
_NAMES = {"Apache License, Version 2.0": "Apache-2.0", "BSD": "BSD"}
_PIN = re.compile(r"^([A-Za-z0-9_.-]+)==([^\s\\;]+)")

Row = tuple[str, str, str]  # name, version, licence


def _python_licence(name: str) -> str:
    try:
        meta = importlib.metadata.metadata(name)
    except importlib.metadata.PackageNotFoundError:
        return "NOT INSTALLED"
    expression = meta.get("License-Expression")
    if expression:
        return str(expression).strip()
    text = str(meta.get("License") or "").strip()
    if text and "\n" not in text and len(text) <= 60:
        return _NAMES.get(text, text)
    for classifier in meta.get_all("Classifier") or []:
        if classifier.startswith("License :: OSI Approved :: "):
            short = classifier.rsplit(" :: ", 1)[1]
            if short in _CLASSIFIERS:
                return _CLASSIFIERS[short]
    return "UNKNOWN"


def python_packages() -> list[Row]:
    """The pinned runtime packages, with their installed licence."""
    rows: dict[str, Row] = {}
    for lock in PY_LOCKS:
        for line in lock.read_text(encoding="utf-8").splitlines():
            match = _PIN.match(line)
            if match:
                name, version = match.groups()
                rows[name.lower()] = (name, version, _python_licence(name))
    return sorted(rows.values(), key=lambda r: r[0].lower())


def npm_packages() -> list[Row]:
    """The app's non-dev packages, from the lock file."""
    lock = json.loads(NPM_LOCK.read_text(encoding="utf-8"))
    rows: set[Row] = set()
    for path, entry in lock.get("packages", {}).items():
        if not path or entry.get("dev") or entry.get("link"):
            continue
        name = path.rsplit("node_modules/", 1)[-1]
        licence = entry.get("license")
        rows.add((name, str(entry.get("version", "")), str(licence or "UNKNOWN")))
    return sorted(rows, key=lambda r: (r[0].lower(), r[1]))


def allowed(licence: str) -> bool:
    """An SPDX expression: any side of OR, every side of AND."""
    text = licence.strip().strip("()")
    if " OR " in text:
        return any(allowed(part) for part in text.split(" OR "))
    if " AND " in text:
        return all(allowed(part) for part in text.split(" AND "))
    return text.strip("()") in ALLOWED


def problems(rows: list[Row]) -> list[str]:
    """Every package whose licence isn't allowed and wasn't reviewed, and
    every copied source whose licence isn't allowed."""
    return [
        f"{name} {version}: {licence}"
        for name, version, licence in rows
        if not allowed(licence) and name not in REVIEWED
    ] + [f"copied {src}: {lic}" for src, lic, *_ in COPIED if not allowed(lic)]


def render(python: list[Row], npm: list[Row]) -> str:
    """The list as committed in THIRD_PARTY_LICENSES.md."""
    lines = [
        "# Third-party licences",
        "",
        "Generated by `infra/scripts/third_party_licenses.py --write`; checked in CI",
        "(`tests/repo/test_third_party_licenses.py`). "
        "Jarvis itself is MIT (`LICENSE`).",
        "Each package's own licence text ships with the package.",
        "",
        f"## Python runtime ({len(python)} packages, `services/core/requirements.txt`)",
        "",
        "| Package | Version | Licence |",
        "|---|---|---|",
        *(f"| {n} | {v} | {lic} |" for n, v, lic in python),
        "",
        "Reviewed licences outside the permissive list:",
        *(f"- `{name}`: {why}." for name, why in sorted(REVIEWED.items())),
        "",
        f"## App, web build ({len(npm)} packages, `apps/mobile/package-lock.json`)",
        "",
    ]
    by_licence: dict[str, list[str]] = {}
    for name, version, licence in npm:
        by_licence.setdefault(licence, []).append(f"{name}@{version}")
    for licence in sorted(by_licence, key=lambda k: (-len(by_licence[k]), k)):
        names = by_licence[licence]
        lines += [f"### {licence} ({len(names)})", "", ", ".join(names), ""]
    lines += [
        f"## Copied into Jarvis's own files ({len(COPIED)})",
        "",
        "Data or code adapted from these projects, with attribution (#453).",
        "",
        "| Source | Licence | What | Where |",
        "|---|---|---|---|",
        *(
            f"| {src} | {lic} | {what} | {where} |"
            for src, lic, _, what, where in COPIED
        ),
        "",
    ]
    for src, licence, copyright_line, _, _ in COPIED:
        if licence not in NOTICES:
            msg = f"add the {licence} notice for {src}"
            raise ValueError(msg)
        title, notice = NOTICES[licence]
        lines += [f"### {src}", "", "```", title, "", *copyright_line.splitlines()]
        lines += ["", *notice.splitlines(), "```", ""]
    return "\n".join(lines).rstrip() + "\n"


def main(argv: list[str]) -> int:
    """Check (default) or ``--write`` the list. Exit 1 on any problem."""
    python, npm = python_packages(), npm_packages()
    text = render(python, npm)
    found = problems(python + npm)
    if "--write" in argv:
        OUT.write_text(text, encoding="utf-8", newline="\n")
    elif not OUT.exists() or OUT.read_text(encoding="utf-8") != text:
        found.append("THIRD_PARTY_LICENSES.md is out of date: run with --write")
    for line in found:
        print(f"licence: {line}", file=sys.stderr)
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
