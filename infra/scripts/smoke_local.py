"""Smoke runs touch only a local database.

The smoke scripts register an owner, write jobs and age sessions directly in
the database, so pointing one at a real deployment would damage it. They
accept only a database on this machine or on a Docker Compose service (a
single-label host name such as ``testdb``), and refuse anything else before
connecting.

    python infra/scripts/smoke_local.py "$URL"   # exit 2 unless local
"""

from __future__ import annotations

import re
import sys
from urllib.parse import urlsplit

LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
SERVICE_NAME = re.compile(r"[a-z0-9][a-z0-9_-]{0,62}")


def is_local(url: str) -> bool:
    """True for a database URL on this machine or a Compose service name."""
    try:
        host = (urlsplit(url).hostname or "").lower()
    except ValueError:
        return False
    return host in LOCAL_HOSTS or SERVICE_NAME.fullmatch(host) is not None


def local_database_url(url: str, name: str) -> str:
    """``url`` if it is local; otherwise stop the run (never printing it)."""
    if not is_local(url):
        msg = f"{name} must be on localhost or a Docker service name; refusing"
        raise SystemExit(msg)
    return url


if __name__ == "__main__":
    sys.exit(0 if len(sys.argv) == 2 and is_local(sys.argv[1]) else 2)
