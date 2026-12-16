"""Nothing fetches a URL from untrusted content (#68, ADR 0014).

Static checks over the shipped code:
* only an allowlist of modules may import an HTTP or socket client: the
  egress allowlist (the one place outbound clients are built, #69), the model
  provider adapter (the Anthropic SDK, given an egress client), the
  redactor sidecar client (ADR 0033) and the relay connector (#538). The
  self-audit's probe uses the egress
  `self` purpose since #185. Agents,
  departments, the verification desk, the Gmail reader and the
  untrusted-content module have none, so none can fetch anything;
* the untrusted-content module never names a network call;
* the app never opens or previews a link and loads no remote images (it
  renders message text only; the CSP limits images to the app's own origin).
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CODE_DIRS = ["packages", "services"]
NETWORK_IMPORT = re.compile(
    r"^\s*(?:from|import)\s+(httpx2?|urllib\.request|urllib3|requests|aiohttp|"
    r"http\.client|socket|websockets?|smtplib|ftplib|pycurl|webbrowser|anthropic|"
    r"googleapiclient|httplib2|grpc|google\.auth\.transport)\b"
    r"|^\s*from\s+(?:urllib|http)\s+import\s+[^\n]*\b(?:request|client)\b"
    r"|\b(?:asyncio\.open_connection|anyio\.connect_tcp|anyio\.connect_unix)\b"
    r"|\bimport_module\(\s*[\"'](?:socket|urllib|http|httpx|requests)",
    re.M,
)
ALLOWED = {
    "packages/agents/src/jarvis_agents/anthropic_provider.py",  # the model API
    "packages/guardian/src/jarvis_guardian/egress.py",  # every HTTP client (#69)
    # The redactor sidecar on the internal network: one configured http://
    # name:port, no redirects, no proxy (#155, ADR 0033).
    "services/core/src/jarvis_core/llm/redactor_client.py",
    # The embedding sidecar on its internal network, the same way (Phase
    # 13.1b, ADR 0046).
    "services/core/src/jarvis_core/memory/embedder_client.py",
    # The relay connector, a separate process from the core: it dials only the
    # relay named in its config file and the core's loopback listener, never
    # an address taken from content (#538, ADR 0030 Design A).
    "services/worker/src/jarvis_worker/connector.py",
}
UNTRUSTED = ROOT / "services/core/src/jarvis_core/untrusted"
NETWORK_CALL = re.compile(r"\b(urlopen|create_connection|getaddrinfo|\.get\(\s*url)\b")
APP = ROOT / "apps/mobile"


def _sources() -> list[Path]:
    return [
        p
        for d in CODE_DIRS
        for p in (ROOT / d).rglob("*.py")
        if "tests" not in p.parts and ".venv" not in p.parts
    ]


def test_the_scan_sees_indirect_imports() -> None:
    """Positive control for the pattern itself."""
    for sample in (
        "from urllib import request",
        "from http import client",
        "reader, writer = await asyncio.open_connection(host, 80)",
        "await anyio.connect_tcp(host, 443)",
        "mod = importlib.import_module('socket')",
        "import webbrowser",
        "from googleapiclient.discovery import build",
        "import httplib2",
        "from google.auth.transport.requests import Request",
    ):
        assert NETWORK_IMPORT.search(sample), sample
    assert not NETWORK_IMPORT.search("from urllib.parse import urlsplit")


def test_only_allowlisted_modules_can_reach_the_network() -> None:
    found = {
        p.relative_to(ROOT).as_posix()
        for p in _sources()
        if NETWORK_IMPORT.search(p.read_text(encoding="utf-8"))
    }
    assert found <= ALLOWED, (
        f"new network client outside the allowlist: {found - ALLOWED}"
    )
    # Positive control: the scan sees every known client.
    assert found == ALLOWED


def test_the_untrusted_content_module_makes_no_network_calls() -> None:
    files = list(UNTRUSTED.rglob("*.py"))
    assert len(files) >= 3  # positive control: the module is there
    for path in files:
        text = path.read_text(encoding="utf-8")
        assert not NETWORK_IMPORT.search(text), path.name
        assert not NETWORK_CALL.search(text), path.name


def test_the_app_never_opens_or_previews_links() -> None:
    sources = [
        p for p in (APP / "src").rglob("*.ts*") if "__tests__" not in p.parts
    ] + list((APP / "app").rglob("*.tsx"))
    assert len(sources) > 20  # positive control: the scan sees the app
    pattern = re.compile(
        r"Linking\.openURL|WebView|<Image\b|source=\{\{\s*uri|openBrowserAsync"
        r"|window\.open\(|<iframe"
    )
    for sample in (
        "Linking.openURL(link)",
        "<Image source={{ uri: u }} />",
        "WebBrowser.openBrowserAsync(url)",
        "window.open(url)",
    ):
        assert pattern.search(sample)  # positive control: the pattern bites
    offenders = [
        p.relative_to(ROOT).as_posix()
        for p in sources
        if pattern.search(p.read_text("utf-8"))
    ]
    assert offenders == []


def test_csp_blocks_remote_images_and_connections() -> None:
    web = (ROOT / "services/core/src/jarvis_core/web.py").read_text(encoding="utf-8")
    assert "\"img-src 'self' data: blob:\"" in web
    assert "\"connect-src 'self'\"" in web


def test_only_the_gmail_card_navigates_away_and_only_to_google_consent() -> None:
    """#161: the one place the app leaves for another site is Google's consent
    page, with a URL the core built and the card checks. Nothing else in the
    app navigates the window."""
    sources = [
        p for p in (APP / "src").rglob("*.ts*") if "__tests__" not in p.parts
    ] + list((APP / "app").rglob("*.tsx"))
    pattern = re.compile(r"window\.location\.(?:assign|replace)\(|location\.href\s*=")
    assert pattern.search("window.location.assign(url)")  # positive control
    offenders = {
        p.relative_to(ROOT).as_posix()
        for p in sources
        if pattern.search(p.read_text("utf-8"))
    }
    card = "apps/mobile/src/google/GoogleSettings.tsx"
    # #263: the browser-sheet page goes back to the native app, only to the
    # app's own scheme (checked) with the URL-encoded result code and state.
    handoff = "apps/mobile/src/auth/HandoffPage.tsx"
    assert offenders == {card, handoff}
    page = (ROOT / handoff).read_text("utf-8")
    assert "window.location.assign(url)" in page
    assert "done(returnUrl(result, params.state, scheme ?? appScheme()))" in page
    assert "/^[a-z][a-z0-9+.-]{0,31}$/.test(v)" in page
    text = (ROOT / card).read_text("utf-8")
    assert "https://accounts.google.com/o/oauth2/v2/auth?" in text
    assert "if (!isGoogleConsentUrl(url)) throw" in text
