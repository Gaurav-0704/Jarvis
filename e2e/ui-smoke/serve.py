"""Serve the real core with the scripted fake model and the web build, for
the UI smoke test only (e2e/ui-smoke/README.md).

Same as ``infra/scripts/smoke_core.py`` (it reuses that script's fake-model
answers), except that it binds the address given on the command line. Inside
the dev container that is ``0.0.0.0``, and the container publishes the port
on the host's ``127.0.0.1`` only, so the browser on the host can reach it and
nothing else can. It refuses to run unless the environment is ``local``.

    python e2e/ui-smoke/serve.py HOST PORT
"""

from __future__ import annotations

import sys
from pathlib import Path

import uvicorn

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "infra" / "scripts"))

from smoke_core import answer  # noqa: E402

from jarvis_agents.fake import FakeProvider  # noqa: E402
from jarvis_agents.gateway import Gateway  # noqa: E402
from jarvis_core.app import create_app  # noqa: E402
from jarvis_core.llm.spend import make_spend_guard  # noqa: E402
from jarvis_core.settings import Environment, Settings  # noqa: E402


def main(argv: list[str]) -> None:
    """Serve the app, with the fake model, on ``HOST PORT``."""
    settings = Settings()
    if settings.environment is not Environment.LOCAL:
        raise SystemExit("serve.py runs only with JARVIS_ENVIRONMENT=local")
    if not settings.web_dir:
        raise SystemExit("set JARVIS_WEB_DIR to the exported web app")
    app = create_app(settings)
    app.state.gateway = Gateway(
        settings.role_models(),
        FakeProvider(responder=answer),
        make_spend_guard(app.state.session_factory, settings),
    )
    host, port = argv[0], int(argv[1])
    uvicorn.run(app, host=host, port=port, log_config=None)


if __name__ == "__main__":
    main(sys.argv[1:])
