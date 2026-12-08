"""Egress allowlist: the one place an outbound HTTP client is built (#69, ADR 0020).

Every HTTP client in the core comes from :func:`client` or :func:`async_client`,
for one :class:`Purpose`. A repo test fails CI if any other module builds one.
Each client can reach only its purpose's hosts:

* **before a request:** https only, port 443, a host name (never an IP
  literal) on the purpose's allowlist;
* **at connect time:** the host is resolved here and *every* address must be
  public (not private, loopback, link-local, reserved, multicast, or a cloud
  metadata address). The connection goes to the address that was checked, so
  a second DNS answer can't swap in another one (DNS rebinding). TLS still
  verifies the certificate for the host name;
* **redirects are refused**, whatever the client's settings: a 3xx with a
  ``Location`` is closed and raised as a block;
* environment proxies are ignored (``trust_env=False``), so ``HTTPS_PROXY``
  can't route around the checks.

A refused request raises :class:`EgressBlockedError` (a transport error, so
SDKs treat it as "unreachable") and is reported to the handler the core
installs (:func:`set_block_handler`): logged, audited, and the owner told
once per host per day. The owner is taken from :func:`acting_for`.

This is the code layer. The network-level layer (a firewall or proxy) and
its status per host are in ADR 0020.
"""

from __future__ import annotations

import contextlib
import contextvars
import ipaddress
import logging
import re
import socket
import ssl
import urllib.parse
import uuid
from collections.abc import Callable, Collection, Iterable, Iterator
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

import anyio
import anyio.to_thread
import httpcore2
import httpx2

logger = logging.getLogger(__name__)


class Purpose(StrEnum):
    """Why a client exists. Each purpose has its own host allowlist."""

    MODEL = "model"  # the model provider (ADR 0007)
    GOOGLE = "google"  # Google OAuth token endpoint and the Gmail API (ADR 0021)
    PUSH = "push"  # browser push services (#32)
    # Writes the executor makes after a signed approval (ADR 0022): Gmail
    # drafts and the assistant's own calendar. Host, method AND path are
    # allowlisted, so sending mail is refused even though the compose
    # scope would let Google accept it.
    GOOGLE_WRITE = "google_write"
    # Web pages the owner approved in one signed card (Phase 5 slice 3,
    # ADR 0028). No static hosts: only the hosts named in the approval being
    # executed, set by the executor for that run (:func:`fetching_from`).
    # GET only, no query string, no credentials, and never a host that
    # another purpose uses.
    WEB_FETCH = "web_fetch"
    # Filing an Engineering issue (Phase 7 slice 2, ADR 0040): api.github.com
    # only, and only two requests on the one repository the executor pins for
    # the run (:func:`writing_to_repo`): create an issue, and the marker
    # lookup. No contents, pulls, comments, workflows, releases or other repo.
    GITHUB_WRITE = "github_write"
    # The owner's emergency calls (Phase 8, ADR 0038): create a call and read
    # its status at the telephony provider. Host, method and path allowlisted.
    TELEPHONY = "telephony"
    # The security self-audit's probe of the operator's own server (#185,
    # ADR 0035): exactly one origin, set for the run (:func:`probing_self`).
    # It may be http, any port, and a private or loopback address, but only
    # that origin; never a cloud metadata address. No redirects, no proxies.
    SELF = "self"
    # Envelopes to a paired assistant (Phase 10, ADR 0034). No static hosts:
    # only the paired peer's host of the approval being run, set by the
    # executor (:func:`sending_to`). POST to the federation paths only. A
    # tailnet peer (``.ts.net``) is reached only through the tailnet
    # sidecar's proxy (:func:`configure_federation_proxy`): a reviewed
    # exception to the public-address rule, which tailnet addresses fail.
    FEDERATION = "federation"


# Exact hosts, or a leading dot for "this domain and its subdomains".
ALLOWED_HOSTS: dict[Purpose, tuple[str, ...]] = {
    Purpose.MODEL: ("api.anthropic.com",),
    Purpose.GOOGLE: ("oauth2.googleapis.com", "gmail.googleapis.com"),
    Purpose.GOOGLE_WRITE: ("gmail.googleapis.com", "www.googleapis.com"),
    Purpose.TELEPHONY: ("api.twilio.com",),
    Purpose.PUSH: (
        "fcm.googleapis.com",  # Chrome, Edge (Chromium), Android
        "updates.push.services.mozilla.com",  # Firefox
        ".push.apple.com",  # Safari (web.push.apple.com)
        ".notify.windows.com",  # legacy Edge / Windows
    ),
    Purpose.WEB_FETCH: (),  # per approval only (fetching_from)
    Purpose.FEDERATION: (),  # the paired peer of the approval only (sending_to)
    Purpose.GITHUB_WRITE: ("api.github.com",),
    Purpose.SELF: (),  # per run only (probing_self)
}

# Cloud metadata services. Already non-public; named so the intent is explicit.
METADATA_ADDRESSES = frozenset(
    {
        ipaddress.ip_address("169.254.169.254"),
        ipaddress.ip_address("169.254.170.2"),
        ipaddress.ip_address("fd00:ec2::254"),
        ipaddress.ip_address("100.100.100.200"),  # Alibaba Cloud
        ipaddress.ip_address("fd20:ce::254"),  # Google Cloud (IPv6)
    }
)


# Any failed request (timeout, reset, refused, blocked). Callers catch this
# instead of importing the HTTP library themselves.
HTTPError = httpx2.HTTPError
Response = httpx2.Response


class EgressBlockedError(httpx2.TransportError):
    """An outbound request the allowlist refused. The message holds the
    purpose, host and a reason code: never a URL path, query or body."""


@dataclass(frozen=True)
class Block:
    """One refused request, as reported to the block handler."""

    purpose: Purpose
    host: str
    reason: str
    owner_id: uuid.UUID | None


BlockHandler = Callable[[Block], None]
_handler: BlockHandler | None = None
_owner: contextvars.ContextVar[uuid.UUID | None] = contextvars.ContextVar(
    "egress_owner", default=None
)


def set_block_handler(handler: BlockHandler | None) -> None:
    """Install the core's handler (log, audit, notify). ``None`` removes it."""
    global _handler
    _handler = handler


@contextlib.contextmanager
def acting_for(owner_id: uuid.UUID) -> Iterator[None]:
    """Requests made inside this block are on behalf of ``owner_id``, so a
    block is audited in that owner's log."""
    token = _owner.set(owner_id)
    try:
        yield
    finally:
        _owner.reset(token)


_web_hosts: contextvars.ContextVar[frozenset[str]] = contextvars.ContextVar(
    "egress_web_hosts", default=frozenset()
)


@contextlib.contextmanager
def fetching_from(hosts: Collection[str]) -> Iterator[None]:
    """Inside this block, and only here, a ``web_fetch`` client may reach
    ``hosts``: the hosts of the signed approval the executor is running.
    Outside it the purpose allows no host at all."""
    token = _web_hosts.set(frozenset(h.lower().rstrip(".") for h in hosts))
    try:
        yield
    finally:
        _web_hosts.reset(token)


_self_origin: contextvars.ContextVar[tuple[str, str, int] | None] = (
    contextvars.ContextVar("egress_self_origin", default=None)
)


def _origin(url: httpx2.URL) -> tuple[str, str, int]:
    default = 443 if url.scheme == "https" else 80
    return (url.scheme, url.host.lower().rstrip("."), url.port or default)


@contextlib.contextmanager
def probing_self(base_url: str) -> Iterator[None]:
    """Inside this block, and only here, a ``self`` client may reach the one
    origin of ``base_url`` (http or https): the operator's own server, which
    the self-audit probes (#185). Outside it the purpose allows nothing."""
    url = httpx2.URL(base_url)
    if url.scheme not in ("http", "https") or not url.host:
        raise ValueError("probe URL must be http(s)://host[:port]")
    token = _self_origin.set(_origin(url))
    try:
        yield
    finally:
        _self_origin.reset(token)


_federation_hosts: contextvars.ContextVar[frozenset[str]] = contextvars.ContextVar(
    "egress_federation_hosts", default=frozenset()
)
# The only paths a federation client may POST to (ADR 0034).
FEDERATION_PATHS = frozenset({"/federation/inbox", "/federation/pair"})
TAILNET_SUFFIX = ".ts.net"
_federation_proxy: list[str] = []  # set once at startup
# A private network address only: not loopback, link-local or metadata.
_RFC1918 = tuple(
    ipaddress.IPv4Network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
)


@contextlib.contextmanager
def sending_to(hosts: Collection[str]) -> Iterator[None]:
    """Inside this block, and only here, a ``federation`` client may reach
    ``hosts``: the paired peer of the signed approval the executor is
    running. Outside it the purpose allows no host at all."""
    token = _federation_hosts.set(frozenset(h.lower().rstrip(".") for h in hosts))
    try:
        yield
    finally:
        _federation_hosts.reset(token)


def configure_federation_proxy(url: str | None) -> None:
    """Set the tailnet sidecar's outbound proxy (``http://<private IPv4
    literal>:<port>``, nothing else), or clear it. Without it a ``.ts.net``
    peer can't be reached at all."""
    _federation_proxy.clear()
    if url is not None:
        _federation_proxy.append(federation_proxy_url(url))


def federation_proxy_url(url: str) -> str:
    """``url`` normalised, or ValueError unless it is ``http://<private
    IPv4 literal>:<port>`` with nothing else."""
    parsed = httpx2.URL(url)
    try:
        ip = ipaddress.ip_address(parsed.host)
    except ValueError:
        ip = None
    if (
        parsed.scheme != "http"
        or not isinstance(ip, ipaddress.IPv4Address)
        or not any(ip in net for net in _RFC1918)
        or parsed.port is None
        or parsed.path not in ("", "/")
        or parsed.query
        or parsed.userinfo
    ):
        msg = "the federation proxy must be http://<private IPv4>:<port>"
        raise ValueError(msg)
    return f"http://{ip}:{parsed.port}"


_github_repo: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "egress_github_repo", default=None
)
# The exact query of the marker lookup (ADR 0040), in this order.
GITHUB_LOOKUP_QUERY = "labels=from-assistant&state=all&per_page=100"


@contextlib.contextmanager
def writing_to_repo(repo: str) -> Iterator[None]:
    """Inside this block, and only here, a ``github_write`` client may reach
    ``repo``'s issues: the repository of the signed approval being run."""
    token = _github_repo.set(repo)
    try:
        yield
    finally:
        _github_repo.reset(token)


def _github_problem(url: httpx2.URL, method: str) -> str | None:
    repo = _github_repo.get()
    raw_path = url.raw_path.decode("ascii", "replace").split("?", 1)[0]
    if repo is None or raw_path != f"/repos/{repo}/issues" or url.userinfo:
        return "path_not_allowed"
    query = url.query.decode("ascii", "replace")
    if method.upper() == "POST" and not query:
        return None
    if method.upper() == "GET" and query == GITHUB_LOOKUP_QUERY:
        return None
    return "path_not_allowed"


def reserved_host(host: str) -> bool:
    """Whether ``host`` belongs to another purpose (the model provider,
    Google, push services): web research never fetches those."""
    return any(
        _static_host_allowed(p, host) for p in Purpose if p is not Purpose.WEB_FETCH
    )


def host_allowed(purpose: Purpose, host: str) -> bool:
    """Whether ``host`` is on ``purpose``'s allowlist (exact or suffix). For
    ``web_fetch``: one of the hosts of the approval being run, and never a
    reserved host."""
    host = host.lower().rstrip(".")
    if purpose is Purpose.WEB_FETCH:
        return host in _web_hosts.get() and not reserved_host(host)
    if purpose is Purpose.SELF:
        origin = _self_origin.get()
        return origin is not None and host == origin[1]
    if purpose is Purpose.FEDERATION:
        return host in _federation_hosts.get() and not reserved_host(host)
    return _static_host_allowed(purpose, host)


def _static_host_allowed(purpose: Purpose, host: str) -> bool:
    host = host.lower().rstrip(".")
    for entry in ALLOWED_HOSTS[purpose]:
        if entry.startswith("."):
            if host.endswith(entry) and len(host) > len(entry):
                return True
        elif host == entry:
            return True
    return False


def address_allowed(address: str) -> bool:
    """Whether a resolved address is public (and not a metadata service)."""
    try:
        ip = ipaddress.ip_address(address.split("%", 1)[0])
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address):
        if any(ip in net for net in _TUNNELLED):
            # A 6to4 relay, a Teredo server or a local NAT64 sends the packet
            # on to an IPv4 address, and Python releases disagree on whether
            # these prefixes are global, so none is allowed whatever the
            # stdlib says (#181).
            return False
        embedded = _embedded_ipv4(ip)
        if embedded is not None:
            # Judge the IPv4 address the packet really reaches: a mapped,
            # NAT64 or IPv4-compatible form of 169.254.169.254 is still the
            # metadata service (review of #267).
            ip = embedded
    return ip.is_global and not ip.is_multicast and ip not in METADATA_ADDRESSES


_NAT64 = ipaddress.IPv6Network("64:ff9b::/96")
_V4_COMPAT = ipaddress.IPv6Network("::/96")
_6TO4 = ipaddress.IPv6Network("2002::/16")
_TEREDO = ipaddress.IPv6Network("2001::/32")
# RFC 8215 local-use NAT64: where the IPv4 address sits depends on the
# operator's prefix length, so it can't be read out; refused outright.
_LOCAL_NAT64 = ipaddress.IPv6Network("64:ff9b:1::/48")
# SIIT IPv4-translated addresses (RFC 2765, ``::ffff:0:a.b.c.d``).
_SIIT = ipaddress.IPv6Network("::ffff:0:0:0/96")
_TUNNELLED = (_6TO4, _TEREDO, _LOCAL_NAT64)


def _embedded_ipv4(ip: ipaddress.IPv6Address) -> ipaddress.IPv4Address | None:
    """The IPv4 address inside an IPv4-mapped (``::ffff:a.b.c.d``), NAT64
    well-known prefix (``64:ff9b::a.b.c.d``), SIIT (``::ffff:0:a.b.c.d``),
    6to4 (``2002:aabb:ccdd::``), Teredo (the client address) or deprecated
    IPv4-compatible (``::a.b.c.d``) address (#181)."""
    if ip.ipv4_mapped is not None:
        return ip.ipv4_mapped
    if ip.sixtofour is not None:
        return ip.sixtofour
    if ip.teredo is not None:
        return ip.teredo[1]
    if ip in _NAT64 or ip in _SIIT or ip in _V4_COMPAT:
        return ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
    return None


def _is_ip_literal(host: str) -> bool:
    try:
        ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        return False
    return True


def _block(purpose: Purpose, host: str, reason: str) -> EgressBlockedError:
    """Report a block (never raises) and return the error to raise."""
    block = Block(purpose, host[:253], reason, _owner.get())
    logger.warning(
        "egress blocked",
        extra={"purpose": purpose.value, "host": block.host, "reason": reason},
    )
    if _handler is not None:
        try:
            _handler(block)
        except Exception as exc:  # reporting must never hide the block
            logger.error(
                "egress block report failed", extra={"error": type(exc).__name__}
            )
    return EgressBlockedError(f"egress blocked: {purpose.value} {block.host} {reason}")


# The assistant's own calendar: an app-created calendar id (percent-encoded @).
_TWILIO_ACCOUNT = r"AC[0-9a-f]{32}"
_TWILIO_CALL = r"CA[0-9a-f]{32}"
_CALENDAR_ID = r"[A-Za-z0-9._-]{1,200}%40group\.calendar\.google\.com"
_GMAIL_ID = r"[0-9a-f]{1,32}"
_EVENT_ID = r"[a-v0-9]{5,1024}"
# (host, method, path pattern) per purpose that has path rules. A purpose
# without an entry is checked by host only.
ALLOWED_REQUESTS: dict[Purpose, tuple[tuple[str, str, re.Pattern[str]], ...]] = {
    # Reads only: the token and revoke endpoints, and GETs on the Gmail read
    # paths. A grant that also holds compose can't mail anyone through it.
    Purpose.GOOGLE: (
        ("oauth2.googleapis.com", "POST", re.compile(r"/token")),
        ("oauth2.googleapis.com", "POST", re.compile(r"/revoke")),
        (
            "gmail.googleapis.com",
            "GET",
            re.compile(
                rf"/gmail/v1/users/me/(?:profile|messages|history|messages/{_GMAIL_ID})"
            ),
        ),
    ),
    # Create a call, read one call's status. No other Twilio API (no SMS, no
    # numbers, no account changes).
    Purpose.TELEPHONY: (
        (
            "api.twilio.com",
            "POST",
            re.compile(rf"/2010-04-01/Accounts/{_TWILIO_ACCOUNT}/Calls\.json"),
        ),
        (
            "api.twilio.com",
            "GET",
            re.compile(
                rf"/2010-04-01/Accounts/{_TWILIO_ACCOUNT}/Calls/{_TWILIO_CALL}\.json"
            ),
        ),
    ),
    Purpose.GOOGLE_WRITE: (
        ("gmail.googleapis.com", "POST", re.compile(r"/gmail/v1/users/me/drafts")),
        ("gmail.googleapis.com", "GET", re.compile(r"/gmail/v1/users/me/drafts")),
        ("www.googleapis.com", "POST", re.compile(r"/calendar/v3/calendars")),
        (
            "www.googleapis.com",
            "POST",
            re.compile(rf"/calendar/v3/calendars/{_CALENDAR_ID}/events"),
        ),
        (
            "www.googleapis.com",
            "GET",
            re.compile(rf"/calendar/v3/calendars/{_CALENDAR_ID}/events/{_EVENT_ID}"),
        ),
    ),
}


def request_allowed(purpose: Purpose, method: str, host: str, path: str) -> bool:
    """Whether a purpose with path rules allows this method and path."""
    rules = ALLOWED_REQUESTS.get(purpose)
    if rules is None:
        return True
    host = host.lower().rstrip(".")
    return any(
        host == h and method.upper() == m and pattern.fullmatch(path)
        for h, m, pattern in rules
    )


def url_problem(purpose: Purpose, url: httpx2.URL, method: str = "GET") -> str | None:
    """Why a request is refused (a reason code), or ``None`` if it is https to
    an allowed host name on port 443 (and, for purposes with path rules, an
    allowed method and path)."""
    if purpose is Purpose.SELF:
        return _self_problem(url)
    if url.scheme != "https":
        return "scheme"
    if url.port not in (None, 443):
        return "port"
    if not url.host or _is_ip_literal(url.host):
        return "ip_literal"
    if not host_allowed(purpose, url.host):
        return "host_not_allowed"
    # The raw (still percent-encoded) path: decoding first would let %2F
    # pose as a separator; an encoded slash or dot-segment is refused outright.
    raw_path = url.raw_path.decode("ascii", "replace").split("?", 1)[0]
    lowered = raw_path.lower()
    if "%2f" in lowered or "%5c" in lowered or "%2e" in lowered or "/." in raw_path:
        return "path_not_allowed"
    if not request_allowed(purpose, method, url.host, raw_path):
        return "path_not_allowed"
    if purpose is Purpose.GITHUB_WRITE:
        return _github_problem(url, method)
    if purpose is Purpose.WEB_FETCH and (
        method.upper() != "GET"
        or url.query
        or url.userinfo
        or len(raw_path) > MAX_WEB_PATH
    ):
        # Only a plain GET of the approved page: nothing in a query string
        # or credentials can carry data out.
        return "path_not_allowed"
    if purpose is Purpose.FEDERATION and (
        method.upper() != "POST"
        or url.query
        or url.userinfo
        or raw_path not in FEDERATION_PATHS
    ):
        # One envelope to the peer's inbox: nothing else, nowhere else.
        return "path_not_allowed"
    if (
        purpose is Purpose.GOOGLE_WRITE
        and raw_path.endswith("/events")
        and method.upper() == "POST"
        and url.params.get_list("sendUpdates") != ["none"]
    ):
        # An event insert must never make Google email anyone.
        return "path_not_allowed"
    return None


MAX_WEB_URL = 300
MAX_WEB_PATH = 200
_WEB_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")
_WEB_PATH = re.compile(r"/[A-Za-z0-9._~!$&'()*+,;=:@/%-]*")


def web_url(raw: str) -> tuple[str | None, str | None]:
    """A page URL the owner may approve for a ``web_fetch``, as
    ``(canonical URL, None)``, or ``(None, reason code)``. https on port 443
    to a public-looking host name (no IP literal, no internationalised name,
    no reserved host), no user info, no query string or fragment, a short
    plain path with no encoded separators or dot segments. The canonical
    form (lower-case host, ``/`` for an empty path) is what the owner signs
    and the executor fetches."""
    if len(raw) > MAX_WEB_URL or not raw.isascii() or not raw.isprintable():
        return None, "url_form"
    if any(c.isspace() for c in raw) or "\\" in raw:
        return None, "url_form"
    try:
        parts = urllib.parse.urlsplit(raw)
        port = parts.port
    except ValueError:
        return None, "url_form"
    if parts.scheme.lower() != "https":
        return None, "scheme"
    if port not in (None, 443):
        return None, "port"
    if "@" in parts.netloc or parts.username or parts.password:
        return None, "userinfo"
    if parts.query or "?" in raw:
        return None, "query"
    if parts.fragment or "#" in raw:
        return None, "fragment"
    host = (parts.hostname or "").rstrip(".")
    if not host or _is_ip_literal(host):
        return None, "ip_literal"
    labels = host.split(".")
    if (
        len(labels) < 2
        or not all(_WEB_LABEL.fullmatch(label) for label in labels)
        or not labels[-1].isalpha()
    ):
        return None, "host_form"
    if any(label.startswith("xn--") for label in labels):
        return None, "idn_host"  # look-alike names (ADR 0028)
    if reserved_host(host):
        return None, "host_reserved"
    path = parts.path or "/"
    lowered = path.lower()
    if (
        len(path) > MAX_WEB_PATH
        or not _WEB_PATH.fullmatch(path)
        or "%2f" in lowered
        or "%5c" in lowered
        or "%2e" in lowered
        or "/." in path
    ):
        return None, "path_form"
    return f"https://{host}{path}", None


def _self_problem(url: httpx2.URL) -> str | None:
    """The probe's one origin, exactly (scheme, host and port); no
    credentials in the URL."""
    origin = _self_origin.get()
    if origin is None or not url.host:
        return "host_not_allowed"
    if url.userinfo:
        return "path_not_allowed"
    if _origin(url) != origin:
        return "host_not_allowed"
    return None


def self_address_allowed(address: str) -> bool:
    """For the probe's own origin only: private and loopback addresses are
    fine (the server may be this machine), cloud metadata, multicast and
    unspecified addresses never are."""
    try:
        ip = ipaddress.ip_address(address.split("%", 1)[0])
    except ValueError:
        return False
    if ip.is_loopback:  # ::1 too, before it reads as the IPv4-compatible 0.0.0.1
        return True
    if isinstance(ip, ipaddress.IPv6Address):
        if ip in _LOCAL_NAT64:
            return False  # the IPv4 address inside can't be read out (#181)
        embedded = _embedded_ipv4(ip)
        if embedded is not None:
            ip = embedded
    return not (
        ip.is_multicast
        or ip.is_unspecified
        or ip.is_link_local  # 169.254/16 and fe80::/10, where metadata lives
        # IPv4 only: 240.0.0.0/4, broadcast and "this network" 0.0.0.0/8
        # (IPv6's reserved ::/8 holds ::1, the probe's own loopback).
        or (
            isinstance(ip, ipaddress.IPv4Address)
            and (ip.is_reserved or ip in _THIS_NETWORK)
        )
        or ip in METADATA_ADDRESSES
    )


_THIS_NETWORK = ipaddress.IPv4Network("0.0.0.0/8")


def check_url(purpose: Purpose, url: httpx2.URL, method: str = "GET") -> None:
    """Raise :class:`EgressBlockedError` (and report it) for a refused URL."""
    reason = url_problem(purpose, url, method)
    if reason is not None:
        raise _block(purpose, url.host, reason)


# --- resolution and connection (DNS rebinding) ---------------------------------------


def resolve(host: str, port: int) -> list[str]:
    """Addresses for ``host`` (tests replace this to simulate DNS answers)."""
    infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return list(dict.fromkeys(str(info[4][0]) for info in infos))


def _checked_address(purpose: Purpose, host: str, addresses: Iterable[str]) -> str:
    found = list(addresses)
    if not found:
        raise _block(purpose, host, "no_address")
    allowed = self_address_allowed if purpose is Purpose.SELF else address_allowed
    if not all(allowed(a) for a in found):
        # Any private answer refuses the host: an attacker who controls DNS
        # could otherwise mix one public and one private address.
        raise _block(purpose, host, "private_address")
    return found[0]


class _PinnedBackend(httpcore2.NetworkBackend):
    """Resolves and checks the host, then connects to the checked address."""

    def __init__(self, purpose: Purpose) -> None:
        self._purpose = purpose
        self._inner = httpcore2.SyncBackend()

    def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Iterable[Any] | None = None,
    ) -> httpcore2.NetworkStream:
        if not host_allowed(self._purpose, host):
            raise _block(self._purpose, host, "host_not_allowed")
        address = _checked_address(self._purpose, host, resolve(host, port))
        return self._inner.connect_tcp(
            address, port, timeout, local_address, socket_options
        )

    def connect_unix_socket(self, *args: Any, **kwargs: Any) -> httpcore2.NetworkStream:
        raise _block(self._purpose, "unix", "unix_socket")


class _AsyncPinnedBackend(httpcore2.AsyncNetworkBackend):
    """The async twin of :class:`_PinnedBackend`."""

    def __init__(self, purpose: Purpose) -> None:
        self._purpose = purpose
        self._inner = httpcore2.AnyIOBackend()

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Iterable[Any] | None = None,
    ) -> httpcore2.AsyncNetworkStream:
        if not host_allowed(self._purpose, host):
            raise await _report_async(self._purpose, host, "host_not_allowed")
        addresses = await anyio.to_thread.run_sync(resolve, host, port)
        try:
            address = _checked_address_quiet(addresses, self._purpose)
        except ValueError as exc:
            raise await _report_async(self._purpose, host, str(exc)) from None
        return await self._inner.connect_tcp(
            address, port, timeout, local_address, socket_options
        )

    async def connect_unix_socket(
        self, *args: Any, **kwargs: Any
    ) -> httpcore2.AsyncNetworkStream:
        raise await _report_async(self._purpose, "unix", "unix_socket")

    async def sleep(self, seconds: float) -> None:
        await self._inner.sleep(seconds)


def _checked_address_quiet(addresses: list[str], purpose: Purpose | None = None) -> str:
    if not addresses:
        raise ValueError("no_address")
    allowed = self_address_allowed if purpose is Purpose.SELF else address_allowed
    if not all(allowed(a) for a in addresses):
        raise ValueError("private_address")
    return addresses[0]


async def _report_async(purpose: Purpose, host: str, reason: str) -> Exception:
    """Report from async code: the handler does database work, so it runs in
    a worker thread (the owner context is copied with it)."""
    ctx = contextvars.copy_context()
    return await anyio.to_thread.run_sync(
        lambda: ctx.run(_block, purpose, host, reason)
    )


# --- transports and clients ----------------------------------------------------------


def _is_redirect(response: httpx2.Response) -> bool:
    return 300 <= response.status_code < 400 and "location" in response.headers


class _GuardedTransport(httpx2.BaseTransport):
    """Checks every request URL and refuses redirects, around ``inner``."""

    def __init__(self, purpose: Purpose, inner: httpx2.BaseTransport) -> None:
        self._purpose = purpose
        self._inner = inner

    def handle_request(self, request: httpx2.Request) -> httpx2.Response:
        check_url(self._purpose, request.url, request.method)
        response = self._inner.handle_request(request)
        # The probe reads a 3xx as an answer (an open route that redirects
        # must still fail the check); it is never followed (no redirects).
        if _is_redirect(response) and self._purpose is not Purpose.SELF:
            response.close()
            raise _block(self._purpose, request.url.host, "redirect")
        return response

    def close(self) -> None:
        self._inner.close()


class _AsyncGuardedTransport(httpx2.AsyncBaseTransport):
    """The async twin of :class:`_GuardedTransport`."""

    def __init__(self, purpose: Purpose, inner: httpx2.AsyncBaseTransport) -> None:
        self._purpose = purpose
        self._inner = inner

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        reason = url_problem(self._purpose, request.url, request.method)
        if reason is not None:
            raise await _report_async(self._purpose, request.url.host, reason)
        response = await self._inner.handle_async_request(request)
        if _is_redirect(response) and self._purpose is not Purpose.SELF:
            await response.aclose()
            raise await _report_async(self._purpose, request.url.host, "redirect")
        return response

    async def aclose(self) -> None:
        await self._inner.aclose()


def _ssl_context(purpose: Purpose) -> ssl.SSLContext:
    # The probe of the operator's own server trusts the system store (as the
    # urllib probe did): a private CA there is the operator's own choice.
    if purpose is Purpose.SELF:
        return ssl.create_default_context()
    return httpx2.create_ssl_context(trust_env=False)


def _pinned_transport(purpose: Purpose) -> httpx2.HTTPTransport:
    transport = httpx2.HTTPTransport(trust_env=False)
    transport._pool = httpcore2.ConnectionPool(
        ssl_context=_ssl_context(purpose),
        max_connections=20,
        max_keepalive_connections=10,
        keepalive_expiry=5.0,
        network_backend=_PinnedBackend(purpose),
    )
    return transport


class _FederationTransport(httpx2.BaseTransport):
    """The network layer for ``federation``. A ``.ts.net`` peer goes through
    the tailnet sidecar's proxy (its name resolves only inside the tailnet,
    to an address the public-address rule refuses by design); a peer with no
    proxy configured is refused. Any other peer takes the pinned transport,
    with the public-address check, like every other purpose."""

    def __init__(self) -> None:
        self._pinned = _pinned_transport(Purpose.FEDERATION)
        self._proxied: httpx2.HTTPTransport | None = None

    def handle_request(self, request: httpx2.Request) -> httpx2.Response:
        host = request.url.host.lower().rstrip(".")
        if not host.endswith(TAILNET_SUFFIX):
            return self._pinned.handle_request(request)
        if not _federation_proxy:
            raise _block(Purpose.FEDERATION, host, "no_tailnet_route")
        if self._proxied is None:
            self._proxied = httpx2.HTTPTransport(
                trust_env=False, proxy=httpx2.Proxy(_federation_proxy[0])
            )
        return self._proxied.handle_request(request)

    def close(self) -> None:
        self._pinned.close()
        if self._proxied is not None:
            self._proxied.close()


def _async_pinned_transport(purpose: Purpose) -> httpx2.AsyncHTTPTransport:
    transport = httpx2.AsyncHTTPTransport(trust_env=False)
    transport._pool = httpcore2.AsyncConnectionPool(
        ssl_context=_ssl_context(purpose),
        max_connections=20,
        max_keepalive_connections=10,
        keepalive_expiry=5.0,
        network_backend=_AsyncPinnedBackend(purpose),
    )
    return transport


def client(
    purpose: Purpose,
    *,
    timeout: float = 20.0,
    transport: httpx2.BaseTransport | None = None,
) -> httpx2.Client:
    """A sync client for ``purpose``. ``transport`` replaces only the network
    layer *below* the checks (tests use a mock); the URL and redirect checks
    always apply."""
    if transport is not None:
        inner: httpx2.BaseTransport = transport
    elif purpose is Purpose.FEDERATION:
        inner = _FederationTransport()
    else:
        inner = _pinned_transport(purpose)
    return httpx2.Client(
        transport=_GuardedTransport(purpose, inner),
        follow_redirects=False,
        trust_env=False,
        timeout=timeout,
    )


def async_client(
    purpose: Purpose,
    *,
    timeout: float = 20.0,
    transport: httpx2.AsyncBaseTransport | None = None,
) -> httpx2.AsyncClient:
    """An async client for ``purpose`` (same checks as :func:`client`).
    Not for ``federation``: only the executor sends, synchronously."""
    if purpose is Purpose.FEDERATION:
        msg = "federation has a sync client only"
        raise ValueError(msg)
    inner = transport if transport is not None else _async_pinned_transport(purpose)
    return httpx2.AsyncClient(
        transport=_AsyncGuardedTransport(purpose, inner),
        follow_redirects=False,
        trust_env=False,
        timeout=timeout,
    )
