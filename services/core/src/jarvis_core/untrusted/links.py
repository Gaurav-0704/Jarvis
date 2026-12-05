"""URLs found in untrusted content are data, never fetched (#68).

A fetch is an outbound action: a URL can carry the owner's data out in its
query (the exfiltration step in ShadowLeak-style attacks), or tell a sender
the email was read (a tracking pixel). So nothing in the core, the agents
or a reader ever opens a URL that came from an email, a web page, a document
or another assistant. This module only *describes* such URLs: where they
point, where they came from (``source_ref``), and what looks wrong about
them. Agents may mention a link; they can't open it, and no agent has a
fetch tool (tested). Opening one needs an owner-approved proposal that the
executor checks (#99, a later phase).
"""

from __future__ import annotations

import ipaddress
import re
import unicodedata
from dataclasses import dataclass
from urllib.parse import parse_qsl, unquote, urlsplit

MAX_LINKS = 200
MAX_URL_CHARS = 2048
SAFE_SCHEMES = frozenset({"http", "https", "mailto"})
# A query value this long, or one that looks encoded, may carry data out.
LONG_QUERY_VALUE = 64
_URL_IN_TEXT = re.compile(r"\b(?:https?://|www\.)[^\s<>\"')\]]+", re.I)
_ENCODED = re.compile(r"^[A-Za-z0-9+/=_-]{24,}$")
# Brands an attacker imitates. Only used to say "looks like", never to trust.
_LOOKALIKE_TARGETS = (
    "google",
    "gmail",
    "microsoft",
    "outlook",
    "apple",
    "icloud",
    "paypal",
    "amazon",
    "github",
    "anthropic",
    "railway",
)
_CONFUSABLE = str.maketrans(
    {"0": "o", "1": "l", "3": "e", "5": "s", "@": "a", "$": "s"}
)


@dataclass(frozen=True)
class Link:
    """One URL from untrusted content, as data. ``flags`` say what looks
    wrong; ``text_host`` is a host the visible link text claims, when it
    differs from the real one."""

    url: str
    scheme: str
    host: str
    source_ref: str | None
    flags: tuple[str, ...]
    text_host: str | None = None

    def with_source(self, source_ref: str) -> Link:
        """The same link, tagged with where it came from (provenance)."""
        return Link(
            self.url, self.scheme, self.host, source_ref, self.flags, self.text_host
        )

    def for_agent(self) -> str:
        """How an agent sees it: host and flags, marked as never opened."""
        flags = f"; {', '.join(self.flags)}" if self.flags else ""
        return f"link to {self.host or self.scheme + ':'} (not opened{flags})"


def _host_flags(host: str) -> list[str]:
    flags: list[str] = []
    if not host:
        return flags
    try:
        ipaddress.ip_address(host.strip("[]"))
        flags.append("ip_host")
    except ValueError:
        pass
    if "xn--" in host:
        flags.append("punycode_host")
    if any(ord(c) > 127 for c in host):
        flags.append("non_ascii_host")
        scripts = {unicodedata.name(c, "?").split()[0] for c in host if c.isalpha()}
        if len(scripts) > 1:
            flags.append("mixed_script_host")
    labels = host.lower().split(".")
    registrable = labels[-2] if len(labels) >= 2 else labels[0]
    folded = registrable.translate(_CONFUSABLE).replace("rn", "m").replace("vv", "w")
    for brand in _LOOKALIKE_TARGETS:
        if registrable != brand and (
            folded == brand
            or (brand in registrable and registrable != brand)
            or any(brand == lab for lab in labels[:-2])
        ):
            flags.append("lookalike_host")
            break
    return flags


def describe(raw: str, *, text: str = "") -> Link:
    """Describe one URL without touching the network."""
    url = raw.strip()[:MAX_URL_CHARS]
    flags: list[str] = []
    if len(raw.strip()) > MAX_URL_CHARS:
        flags.append("too_long")
    lowered = re.sub(r"[\s\x00-\x1f]", "", url).lower()
    scheme = lowered.split(":", 1)[0] if ":" in lowered else ""
    if lowered.startswith("www."):
        url, scheme = "https://" + url, "https"
    if scheme not in SAFE_SCHEMES:
        flags.append("unsafe_scheme")  # javascript:, data:, file:, vbscript:, ...
        return Link(url, scheme or "none", "", None, tuple(flags))
    try:
        parts = urlsplit(url)
        host = (parts.hostname or "").rstrip(".")
        parts.port  # noqa: B018 - raises on a malformed port
    except ValueError:
        return Link(url, scheme, "", None, ("invalid_url",))
    if parts.username or parts.password:
        flags.append("userinfo")  # https://google.com@evil.example/
    flags.extend(_host_flags(host))
    for _, value in parse_qsl(parts.query, keep_blank_values=True):
        value = unquote(value)
        if len(value) >= LONG_QUERY_VALUE or _ENCODED.match(value):
            flags.append("data_in_query")
            break
    if re.search(
        r"[?&](url|redirect|next|goto|dest|continue|target)=https?", url, re.I
    ):
        flags.append("redirect_param")
    text_host = None
    shown = _URL_IN_TEXT.search(text or "")
    if shown:
        claimed = describe_host(shown.group(0))
        if claimed and claimed != host:
            flags.append("text_host_mismatch")
            text_host = claimed
    return Link(url, scheme, host, None, tuple(dict.fromkeys(flags)), text_host)


def describe_host(url: str) -> str:
    """Just the host of a URL-looking string (no network); empty if it
    isn't a valid URL."""
    if url.lower().startswith("www."):
        url = "https://" + url
    try:
        return (urlsplit(url).hostname or "").rstrip(".")
    except ValueError:
        return ""


class LinkCollector:
    """Collects ``<a href>`` targets and bare URLs in visible text."""

    def __init__(self, source_ref: str | None = None) -> None:
        self._source_ref = source_ref
        self._found: list[tuple[str, str]] = []
        self._open: str | None = None
        self._text: list[str] = []

    def start(self, href: str) -> None:
        self.end()
        self._open = href
        self._text = []

    def text(self, chunk: str) -> None:
        if self._open is not None:
            self._text.append(chunk)

    def end(self) -> None:
        if self._open is not None:
            self._found.append((self._open, " ".join("".join(self._text).split())))
        self._open = None
        self._text = []

    def links(self, *, plain_text: str = "") -> tuple[Link, ...]:
        """Every distinct link, anchors first, then bare URLs in the text,
        each tagged with the source it came from."""
        self.end()
        seen: dict[str, Link] = {}
        for href, text in self._found:
            link = describe(href, text=text)
            seen.setdefault(link.url, link)
        for m in _URL_IN_TEXT.finditer(plain_text):
            link = describe(m.group(0))
            seen.setdefault(link.url, link)
        found = tuple(seen.values())[:MAX_LINKS]
        if self._source_ref is None:
            return found
        return tuple(link.with_source(self._source_ref) for link in found)


def links_as_data(text: str) -> str:
    """``text`` with every URL replaced by ``[link to <host> (not opened)]``,
    so a reader sees where a link points but never its path or query (which
    can carry one-time tokens or exfiltration targets)."""
    return _URL_IN_TEXT.sub(lambda m: f"[{describe(m.group(0)).for_agent()}]", text)
