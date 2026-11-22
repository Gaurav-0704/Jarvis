"""Push maintenance commands.

    python -m jarvis_core.push generate-vapid   # new VAPID private key (secret)
    python -m jarvis_core.push remind           # send due approval reminders

``generate-vapid`` prints a secret. Run it on your own machine and paste the
value straight into the Railway dashboard as ``JARVIS_VAPID_PRIVATE_KEY``.
Never commit it or put it in chat.
"""

from __future__ import annotations

import sys
from datetime import UTC, datetime

from sqlalchemy.orm import Session

from jarvis_core.db.engine import make_engine
from jarvis_core.push.service import remind_pending_approvals
from jarvis_core.push.webpush import Vapid
from jarvis_core.settings import Settings


def main(argv: list[str]) -> int:
    """CLI entry point."""
    match argv:
        case ["generate-vapid"]:
            print(Vapid.generate())
            return 0
        case ["remind"]:
            settings = Settings()
            engine = make_engine(settings.sqlalchemy_url())
            with Session(engine) as db, db.begin():
                count = remind_pending_approvals(db, settings, now=datetime.now(UTC))
            print(f"reminded {count} approval(s)")
            return 0
        case _:
            print(__doc__)
            return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
