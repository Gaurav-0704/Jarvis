"""File an Engineering issue on GitHub (Phase 7 slice 2, ADR 0040).
**Protected path.**

* Every request goes through the ``github_write`` egress purpose:
  ``api.github.com`` only, and only two requests on the one repository the
  executor pins for the run (:func:`egress.writing_to_repo`): create an
  issue, and the marker lookup. Nothing else on GitHub is reachable.
* The token is the owner's fine-grained token for that repository
  (``Issues: read and write`` only), read from config here and nowhere
  else, sent only as the ``Authorization`` header, never logged, never put
  in an error, an audit entry or a response.
* Exactly once (ADR 0022 D4): the body carries a marker naming the
  Engineering item, set by code. Every run first looks for it among the
  ``from-assistant`` issues and adopts the issue it finds, so a retry, or a
  card proposed again after a lost answer (a timeout), files one issue.
* An issue GitHub created without the ``from-assistant`` label can't be
  found again by the lookup: that is a loud failure, not a silent success.
* Errors are short codes (``github_<status>``, ``unreachable``); GitHub's
  response text is never kept.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from typing import Any

from jarvis_core.actions import GitHubIssue
from jarvis_executor.google_write import WriteError
from jarvis_guardian import egress

API = "https://api.github.com"
Factory = Callable[[], Any]


def marker(item_id: uuid.UUID) -> str:
    """The body marker that makes filing exactly once, per item."""
    return f"<!-- jarvis-engineering-item: {item_id} -->"


def _default_factory() -> Any:
    return egress.client(egress.Purpose.GITHUB_WRITE, timeout=20.0)


class GitHubWriter:
    """Stateless; pass the token in."""

    def __init__(self, factory: Factory | None = None) -> None:
        self._factory = factory or _default_factory

    def file_issue(self, token: str, approval_id: uuid.UUID, issue: GitHubIssue) -> str:
        """File ``issue`` (or adopt the one a crashed run filed). Returns the
        issue number as text."""
        headers = {
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "personal-assistant-engineering/1",
        }
        url = f"{API}/repos/{issue.repo}/issues"
        del approval_id  # the item, not the card, is what is filed once
        tag = marker(issue.item_id)
        try:
            with egress.writing_to_repo(issue.repo), self._factory() as client:
                found = client.get(
                    f"{url}?{egress.GITHUB_LOOKUP_QUERY}", headers=headers
                )
                if found.status_code != 200:
                    raise WriteError(f"github_{found.status_code}")
                for item in found.json():
                    if isinstance(item, dict) and tag in str(item.get("body") or ""):
                        return str(int(item["number"]))
                made = client.post(
                    url,
                    headers=headers,
                    json={
                        "title": issue.title,
                        "body": f"{issue.body}\n\n{tag}",
                        "labels": list(issue.labels),
                    },
                )
                if made.status_code != 201:
                    raise WriteError(f"github_{made.status_code}")
                created = made.json()
                labels = {
                    str(label.get("name") if isinstance(label, dict) else label)
                    for label in created.get("labels") or []
                }
                if "from-assistant" not in labels:
                    # The marker lookup filters on this label: without it a
                    # retry would file again. Say so, loudly.
                    raise WriteError("github_label_dropped")
                return str(int(created["number"]))
        except egress.EgressBlockedError:
            raise WriteError("blocked") from None
        except egress.HTTPError:
            raise WriteError("unreachable") from None
        except (ValueError, KeyError, TypeError):
            raise WriteError("github_bad_answer") from None
