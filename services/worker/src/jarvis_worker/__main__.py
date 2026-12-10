"""The connector's commands.

- ``python -m jarvis_worker keygen <key-file>``: make the connector key (never
  overwrites) and print the public key line for the relay's config.
- ``python -m jarvis_worker connect <connector.toml>``: run the connector.
"""

from __future__ import annotations

import asyncio
import logging
import sys
from pathlib import Path

from jarvis_worker.connector import (
    Connector,
    ConnectorError,
    load_config,
    write_new_key,
)


def main(argv: list[str]) -> int:
    """Entry point."""
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    if len(argv) != 2 or argv[0] not in ("keygen", "connect"):
        print(__doc__, file=sys.stderr)
        return 2
    try:
        if argv[0] == "keygen":
            print(f"public_key = {write_new_key(Path(argv[1]))!r}")
            return 0
        asyncio.run(Connector(load_config(Path(argv[1]))).run())
    except (ConnectorError, FileExistsError) as exc:
        print(f"jarvis_worker: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
