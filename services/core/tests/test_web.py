"""Same-origin web app (#33, ADR 0005): static app at /app/, API unchanged."""

from __future__ import annotations

import gzip
import re
from collections.abc import Iterator
from pathlib import Path

import anyio
import pytest
from fastapi import FastAPI
from signing_client import SigningTestClient as TestClient
from starlette.types import ASGIApp, Message

from jarvis_core.app import PUBLIC_ROUTES, create_app
from jarvis_core.settings import Settings
from jarvis_core.web import (
    CSP,
    WEB_PUBLIC_ROUTES,
    accepted_encodings,
    add_compression,
)

UUID_STUB = "00000000-0000-0000-0000-000000000001"
INDEX = "<!doctype html><html><body><div id=root></div></body></html>"
FONT_HASH = "b4eb097d35f44ed943676fd56f6bdc51"


@pytest.fixture
def web_dir(tmp_path: Path) -> Path:
    (tmp_path / "index.html").write_text(INDEX)
    (tmp_path / "sw.js").write_text("self.addEventListener('push', () => {});")
    static = tmp_path / "_expo" / "static" / "js"
    static.mkdir(parents=True)
    (static / "entry-abc123.js").write_text("console.log(1)")
    fonts = tmp_path / "assets" / "node_modules" / "icons" / "Fonts"
    fonts.mkdir(parents=True)
    (fonts / f"Ionicons.{FONT_HASH}.ttf").write_bytes(b"font-bytes")
    (fonts / "plain.ttf").write_bytes(b"font-bytes")
    return tmp_path


@pytest.fixture
def web_client(
    app_settings: Settings, web_dir: Path, clean_accounts: None
) -> Iterator[TestClient]:
    app = create_app(app_settings.model_copy(update={"web_dir": str(web_dir)}))
    with TestClient(app, follow_redirects=False) as c:
        yield c
    app.state.engine.dispose()


def test_root_redirects_to_app(web_client: TestClient) -> None:
    r = web_client.get("/")
    assert r.status_code == 307 and r.headers["location"] == "/app/"


@pytest.mark.parametrize(
    "path", ["/app/", "/app/tasks", "/app/task/123", "/app/settings"]
)
def test_app_routes_serve_the_shell(web_client: TestClient, path: str) -> None:
    r = web_client.get(path)
    assert r.status_code == 200 and "id=root" in r.text
    assert r.headers["content-security-policy"] == CSP
    assert r.headers["cache-control"] == "no-cache"


def test_assets_cached_and_missing_assets_404(web_client: TestClient) -> None:
    r = web_client.get("/app/_expo/static/js/entry-abc123.js")
    assert r.status_code == 200 and "immutable" in r.headers["cache-control"]
    assert web_client.get("/app/_expo/static/js/missing.js").status_code == 404
    assert web_client.get("/app/sw.js").headers["cache-control"] == "no-cache"


def test_content_hashed_assets_are_cached_like_bundles(web_client: TestClient) -> None:
    """#381: the icon font (390 KB) was sent no-cache, revalidated on every
    open. A content-hashed asset is immutable; an unhashed one is not."""
    base = "/app/assets/node_modules/icons/Fonts"
    r = web_client.get(f"{base}/Ionicons.{FONT_HASH}.ttf")
    assert r.status_code == 200
    assert r.headers["cache-control"] == "public, max-age=31536000, immutable"
    # Control: the same folder without a content hash is revalidated.
    assert web_client.get(f"{base}/plain.ttf").headers["cache-control"] == "no-cache"


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("_expo/static/js/web/entry-abc.js", True),
        (f"assets/node_modules/a/Fonts/Ionicons.{FONT_HASH}.ttf", True),
        (f"assets/node_modules/a/close-icon.{FONT_HASH}@2x.png", True),
        ("assets/node_modules/a/plain.ttf", False),
        (f"assets/x.{FONT_HASH[:31]}.ttf", False),  # too short to be a hash
        (f"x.{FONT_HASH}.ttf", False),  # outside assets/
        (f"assets/a/Ionicons.{FONT_HASH}.ttf\n", False),  # `$` would match
        ("index.html", False),
        ("sw.js", False),
        ("manifest.json", False),
    ],
)
def test_only_hashed_names_are_immutable(path: str, expected: bool) -> None:
    from jarvis_core.web import immutable

    assert immutable(path) is expected


def test_no_path_traversal(web_client: TestClient, web_dir: Path) -> None:
    secret = web_dir.parent / f"outside.{FONT_HASH}.ttf"
    secret.write_text("SECRET")
    # Positive control: the same file inside the export is served.
    (web_dir / "assets" / secret.name).write_text("INSIDE")
    assert web_client.get(f"/app/assets/{secret.name}").text == "INSIDE"
    for path in (
        "/app/../pyproject.toml",
        "/app/%2e%2e/%2e%2e/etc/passwd",
        f"/app/assets/../../{secret.name}",
        f"/app/assets/%2e%2e/%2e%2e/{secret.name}",
        f"/app/assets/..%2f..%2f{secret.name}",
    ):
        r = web_client.get(path)
        assert "root:" not in r.text and "[project]" not in r.text
        assert "SECRET" not in r.text


@pytest.mark.parametrize(
    "path",
    [
        "/app/_expo/static/js/missing",
        "/app/_expo/static/js/web/entry-gone",
        "/app/assets/fonts/missing",
    ],
)
def test_missing_build_files_404_not_the_shell(
    web_client: TestClient, path: str
) -> None:
    """A dot-less miss under the build folders isn't an app route: serving the
    shell there would cache it as an immutable file for a year."""
    r = web_client.get(path)
    assert r.status_code == 404 and "id=root" not in r.text
    assert "immutable" not in r.headers.get("cache-control", "")


def test_api_paths_still_require_auth(web_client: TestClient) -> None:
    """Rule 13: the same routes stay 401 with the web app mounted, including
    API paths that share a name with app screens (/tasks, /approvals)."""
    spec = web_client.app.openapi()  # type: ignore[attr-defined]
    public = PUBLIC_ROUTES | WEB_PUBLIC_ROUTES
    checked = 0
    for path, ops in spec["paths"].items():
        for method in ops:
            if method not in {"get", "post", "put", "patch", "delete"}:
                continue
            if (method.upper(), path) in public:
                continue
            concrete = re.sub(r"\{[^}]+\}", UUID_STUB, path)
            r = web_client.request(method.upper(), concrete, json={})
            # Auth runs before validation: every protected route answers 401.
            assert r.status_code == 401, f"{method} {path} -> {r.status_code}"
            checked += 1
    assert checked > 20
    for path in ("/tasks", "/approvals", "/settings", "/chat/messages"):
        r = web_client.get(path)
        assert r.status_code == 401 and r.headers["content-type"].startswith(
            "application/json"
        )


def test_security_headers_on_api_responses(web_client: TestClient) -> None:
    r = web_client.get("/health")
    assert r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["x-frame-options"] == "DENY"
    assert r.headers["referrer-policy"] == "no-referrer"
    assert "frame-ancestors 'none'" in r.headers["content-security-policy"]


def test_csp_forbids_inline_and_remote_script() -> None:
    script = next(d for d in CSP.split("; ") if d.startswith("script-src"))
    assert script == "script-src 'self'"
    assert "unsafe-eval" not in CSP and "*" not in CSP


def test_no_web_app_without_dir(client: TestClient) -> None:
    assert client.get("/").status_code == 404
    assert client.get("/app/").status_code == 404


# --- Compression (#383) ---------------------------------------------------

BUNDLE = "_expo/static/js/entry-abc123.js"


def _raw(
    app: ASGIApp, path: str, accept: str, **headers: str
) -> tuple[int, dict[str, str], bytes]:
    """Status, headers and the bytes on the wire, straight from the ASGI app.

    The test client decodes Content-Encoding; these tests check the encoding.
    """
    request = {"accept-encoding": accept, **{k.lower(): v for k, v in headers.items()}}
    scope = {
        "type": "http",
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "server": ("testserver", 80),
        "client": ("127.0.0.1", 1),
        "root_path": "",
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "headers": [(k.encode(), v.encode()) for k, v in request.items()],
    }
    messages: list[Message] = []

    async def run() -> None:
        sent = False
        done = anyio.Event()

        async def receive() -> Message:
            nonlocal sent
            if not sent:
                sent = True
                return {"type": "http.request", "body": b"", "more_body": False}
            await done.wait()  # like a client: hang up once the reply is in
            return {"type": "http.disconnect"}

        async def send(message: Message) -> None:
            messages.append(message)
            if message["type"] == "http.response.body" and not message.get(
                "more_body", False
            ):
                done.set()

        await app(scope, receive, send)

    anyio.run(run)
    start = messages[0]
    body = b"".join(m.get("body", b"") for m in messages[1:])
    return (
        start["status"],
        {k.decode(): v.decode() for k, v in start["headers"]},
        body,
    )


@pytest.fixture
def copies(web_dir: Path) -> Path:
    """Precompressed copies as compress-web.mjs writes them."""
    for name in (BUNDLE, "index.html"):
        (web_dir / f"{name}.br").write_bytes(b"BROTLI:" + name.encode())
        (web_dir / f"{name}.gz").write_bytes(
            gzip.compress((web_dir / name).read_bytes())
        )
    return web_dir


def test_brotli_copy_served_when_accepted(web_client: TestClient, copies: Path) -> None:
    status, headers, body = _raw(web_client.app, f"/app/{BUNDLE}", "gzip, deflate, br")
    assert status == 200 and body == b"BROTLI:" + BUNDLE.encode()
    assert headers["content-encoding"] == "br"
    assert headers["content-type"].startswith("text/javascript")
    assert "Accept-Encoding" in headers["vary"]
    assert "immutable" in headers["cache-control"]


def test_gzip_copy_when_brotli_refused(web_client: TestClient, copies: Path) -> None:
    status, headers, body = _raw(web_client.app, f"/app/{BUNDLE}", "br;q=0, gzip")
    assert status == 200 and headers["content-encoding"] == "gzip"
    assert gzip.decompress(body) == b"console.log(1)"


def test_identity_when_nothing_accepted(web_client: TestClient, copies: Path) -> None:
    status, headers, body = _raw(web_client.app, f"/app/{BUNDLE}", "identity")
    assert status == 200 and body == b"console.log(1)"
    assert "content-encoding" not in headers
    assert "Accept-Encoding" in headers["vary"]


def test_shell_fallback_is_compressed(web_client: TestClient, copies: Path) -> None:
    """App routes fall back to index.html, and get its compressed copy."""
    status, headers, body = _raw(web_client.app, "/app/tasks", "br")
    assert status == 200 and body == b"BROTLI:index.html"
    assert headers["content-type"].startswith("text/html")
    assert headers["cache-control"] == "no-cache"
    assert headers["content-security-policy"] == CSP


def test_compressed_copy_revalidates(web_client: TestClient, copies: Path) -> None:
    _, headers, _ = _raw(web_client.app, "/app/", "br")
    status, again, body = _raw(
        web_client.app, "/app/", "br", **{"If-None-Match": headers["etag"]}
    )
    assert status == 304 and body == b"" and again["etag"] == headers["etag"]


def test_other_responses_gzipped() -> None:
    """Responses without a copy go through GZipMiddleware once large enough."""
    app = FastAPI()
    add_compression(app)

    @app.get("/big")
    def big() -> dict[str, str]:
        return {"items": "x" * 5000}

    @app.get("/small")
    def small() -> dict[str, str]:
        return {"ok": "yes"}

    status, headers, body = _raw(app, "/big", "gzip")
    assert status == 200 and headers["content-encoding"] == "gzip"
    assert gzip.decompress(body).startswith(b'{"items"')
    _, plain, _ = _raw(app, "/small", "gzip")
    assert "content-encoding" not in plain


@pytest.mark.parametrize(
    ("header", "expected"),
    [
        ("gzip, deflate, br, zstd", {"gzip", "deflate", "br", "zstd"}),
        ("br;q=0, gzip;q=0.5", {"gzip"}),
        ("GZIP ; q=1.0", {"gzip"}),
        ("br;q=oops", set()),
        ("", set()),
    ],
)
def test_accepted_encodings(header: str, expected: set[str]) -> None:
    assert accepted_encodings(header) == expected
