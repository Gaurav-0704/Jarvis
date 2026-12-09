"""Run the relay: ``python -m jarvis_relay /etc/jarvis-relay/relay.toml``.

SIGHUP re-reads the config (to add a laptop or replace a stolen key); a bad
new config is refused and the running one is kept.
"""

from __future__ import annotations

import asyncio
import logging
import signal
import sys
from pathlib import Path

from jarvis_relay import config as relay_config
from jarvis_relay.server import Relay

log = logging.getLogger("jarvis_relay")


async def _main(path: Path) -> None:
    relay = Relay(relay_config.load(path))
    await relay.start()
    log.info(
        "relay listening public=%d tunnel=%d laptops=%d",
        relay.public_port,
        relay.tunnel_port,
        len(relay.laptops),
    )
    loop = asyncio.get_running_loop()
    stop = asyncio.Event()
    reloads: set[asyncio.Task[None]] = set()

    async def reload() -> None:
        try:
            await relay.reload(relay_config.load(path))
        except relay_config.ConfigError as exc:
            log.error("reload refused, keeping the running config: %s", exc)

    def on_hup() -> None:
        task = asyncio.create_task(reload())
        reloads.add(task)
        task.add_done_callback(reloads.discard)

    loop.add_signal_handler(signal.SIGHUP, on_hup)
    loop.add_signal_handler(signal.SIGTERM, stop.set)
    loop.add_signal_handler(signal.SIGINT, stop.set)
    await stop.wait()
    await relay.close()


def main(argv: list[str]) -> int:
    """Entry point."""
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    if len(argv) != 1:
        print("usage: python -m jarvis_relay <relay.toml>", file=sys.stderr)
        return 2
    try:
        asyncio.run(_main(Path(argv[0])))
    except relay_config.ConfigError as exc:
        print(f"jarvis_relay: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
