"""``python -m jarvis_core.selfaudit``: see :mod:`jarvis_core.selfaudit`."""

from __future__ import annotations

import argparse
import os
import sys

from jarvis_core.db.engine import make_engine
from jarvis_core.selfaudit import default_url, exit_code, render, run_all
from jarvis_core.settings import Settings


def main(argv: list[str]) -> int:
    """CLI entry point. Exit 1 if any check fails, 2 on bad arguments."""
    parser = argparse.ArgumentParser(
        prog="python -m jarvis_core.selfaudit",
        description="Read-only security checks of this instance.",
    )
    parser.add_argument("--json", action="store_true", help="print JSON")
    parser.add_argument(
        "--url", help="server to probe (default: http://127.0.0.1:$PORT)"
    )
    parser.add_argument("--no-probe", action="store_true", help="skip the HTTP probe")
    args = parser.parse_args(argv)
    settings = Settings()
    engine = (
        make_engine(settings.sqlalchemy_url())
        if settings.database_url is not None
        else None
    )
    url = None if args.no_probe else (args.url or default_url(os.environ))
    try:
        results = run_all(settings, engine=engine, url=url)
    finally:
        if engine is not None:
            engine.dispose()
    print(
        render(
            results,
            environment=settings.environment.value,
            as_json=args.json,
            secrets=settings.secret_values(),
        )
    )
    return exit_code(results)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
