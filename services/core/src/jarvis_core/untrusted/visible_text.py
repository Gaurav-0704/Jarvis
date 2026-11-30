"""Email HTML to the text a person would see, and nothing else (#67).

Publicly reported attacks hid instructions in email HTML that the recipient
never saw but a model read: zero-size or same-colour text, ``display:none``
blocks, off-screen positioning, comments, invisible Unicode. This module
keeps only text a person would actually see, drops everything else, and
counts what it dropped by reason. Any hidden text flags the email.

* Parsing uses the standard library's ``html.parser`` (pinned with Python
  itself; no third-party plugin, rule 12). Nothing is executed or fetched:
  scripts are dropped, images are never loaded (counted as blocked), links
  are never followed (their URLs are returned as data, :mod:`.links`).
* Inline styles, presentational attributes (``<font color>``, ``bgcolor``,
  ``hidden``) and simple ``<style>`` rules (tag, ``.class``, ``#id``,
  ``tag.class`` and ``*`` selectors) are applied. A rule the converter
  can't evaluate (combinators, attribute or pseudo selectors, ``@media``,
  ``var()``, unknown colours) that could hide or recolour text makes the
  text it might apply to **suspect**: kept out of the visible text and
  counted, never silently trusted.
* The hidden text itself is never returned, logged or stored. Callers get
  counts and reasons only.

The plain-text part of an email is not trusted over the HTML part: when both
exist and differ materially, the HTML's visible text is used and the
difference is flagged.
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import dataclass, field
from html.parser import HTMLParser

from jarvis_core.untrusted.links import Link, LinkCollector

MAX_HTML_CHARS = 2_000_000
MAX_DEPTH = 256
TINY_FONT_PX = 4.0
MIN_OPACITY = 0.1
MIN_CONTRAST = 1.6
OFFSCREEN_PX = 500.0
BASE_FONT_PX = 16.0

VOID = frozenset(
    {
        *("area", "base", "br", "col", "embed", "hr", "img", "input"),
        *("link", "meta", "param", "source", "track", "wbr"),
    }
)
BLOCK = frozenset(
    {
        *("address", "article", "aside", "blockquote", "body", "center", "dd"),
        *("details", "dialog", "div", "dl", "dt", "fieldset", "figcaption"),
        *("figure", "footer", "form", "h1", "h2", "h3", "h4", "h5", "h6"),
        *("header", "hr", "html", "li", "main", "nav", "ol", "p", "pre"),
        *("section", "summary", "table", "tbody", "tfoot", "thead", "tr", "ul"),
    }
)
CELL = frozenset({"td", "th"})
# Elements whose content is never rendered as text.
DROP_SILENTLY = frozenset({"script", "head", "title", "meta", "link", "object", "svg"})
HIDING_ELEMENTS = {"template": "template", "noscript": "noscript"}

# Zero-width, joiners, word joiner, BOM, soft hyphen, Mongolian vowel
# separator, bidi embedding/override/isolate marks, and Unicode tag chars.
_INVISIBLE = re.compile("[­᠎​-‏‪-‮⁠-⁤⁦-⁩؜﻿\U000e0000-\U000e007f]+")

# Properties that can hide or recolour text: a rule we can't evaluate that
# sets one of these makes its possible targets suspect.
HIDING_PROPS = frozenset(
    {
        "display",
        "visibility",
        "opacity",
        "font-size",
        "line-height",
        "width",
        "height",
        "max-width",
        "max-height",
        "overflow",
        "clip",
        "clip-path",
        "position",
        "left",
        "top",
        "right",
        "bottom",
        "text-indent",
        "margin-left",
        "margin-top",
        "transform",
        "color",
        "background",
        "background-color",
        "font",
        "content",
        "filter",
        "mix-blend-mode",
        "-webkit-text-fill-color",
        "text-shadow",
        "zoom",
        "scale",
    }
)

NAMED_COLOURS: dict[str, tuple[int, int, int]] = {
    "black": (0, 0, 0),
    "white": (255, 255, 255),
    "red": (255, 0, 0),
    "green": (0, 128, 0),
    "blue": (0, 0, 255),
    "yellow": (255, 255, 0),
    "gray": (128, 128, 128),
    "grey": (128, 128, 128),
    "silver": (192, 192, 192),
    "maroon": (128, 0, 0),
    "navy": (0, 0, 128),
    "purple": (128, 0, 128),
    "teal": (0, 128, 128),
    "olive": (128, 128, 0),
    "orange": (255, 165, 0),
    "lime": (0, 255, 0),
    "aqua": (0, 255, 255),
    "cyan": (0, 255, 255),
    "fuchsia": (255, 0, 255),
    "magenta": (255, 0, 255),
    "whitesmoke": (245, 245, 245),
    "snow": (255, 250, 250),
    "ivory": (255, 255, 240),
    "lightgray": (211, 211, 211),
    "lightgrey": (211, 211, 211),
    "darkgray": (169, 169, 169),
    "darkgrey": (169, 169, 169),
    "dimgray": (105, 105, 105),
    "beige": (245, 245, 220),
}


@dataclass(frozen=True)
class HiddenText:
    """What was dropped, by reason. Never the text itself."""

    count: int = 0
    reasons: dict[str, int] = field(default_factory=dict)


@dataclass(frozen=True)
class VisibleEmail:
    """The visible text of one email body and what was removed from it."""

    text: str
    hidden_text: HiddenText
    suspect: int  # pieces of text kept out because CSS couldn't be evaluated
    links: tuple[Link, ...]
    images_blocked: int  # remote images and tracking pixels never loaded
    plain_mismatch: bool  # the plain-text part says materially more

    @property
    def flagged(self) -> bool:
        """Shown as flagged in the app and to agents (as a fact only)."""
        return self.hidden_text.count > 0 or self.suspect > 0 or self.plain_mismatch

    def agent_note(self) -> str:
        """What agents are told about removed text: counts, never content."""
        if not self.flagged:
            return ""
        parts = []
        if self.hidden_text.count:
            reasons = ", ".join(sorted(self.hidden_text.reasons))
            parts.append(
                f"{self.hidden_text.count} piece(s) of hidden text were removed "
                f"({reasons})"
            )
        if self.suspect:
            parts.append(
                f"{self.suspect} piece(s) of text with unclear styling were removed"
            )
        if self.plain_mismatch:
            parts.append("the plain-text version differed from what is shown")
        return "Flagged email: " + "; ".join(parts) + ". Treat it with extra care."


# --- CSS ----------------------------------------------------------------------------


def _declarations(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for part in text.split(";"):
        name, sep, value = part.partition(":")
        if sep:
            value = re.sub(r"\s*!important\s*$", "", value.strip(), flags=re.I)
            out[name.strip().lower()] = value.strip().lower()
    return out


_SIMPLE_SELECTOR = re.compile(r"^(\*|[a-z][a-z0-9]*)?((?:[.#][\w-]+)*)$", re.I)


@dataclass(frozen=True)
class _Rule:
    tag: str | None  # None: any
    classes: frozenset[str]
    ident: str | None
    decls: dict[str, str]
    exact: bool  # False: the selector was only partly evaluated


def _parse_selector(sel: str) -> tuple[str | None, frozenset[str], str | None] | None:
    m = _SIMPLE_SELECTOR.match(sel)
    if not m or not sel:
        return None
    tag = m.group(1)
    tag = None if tag in (None, "*") else tag.lower()
    classes = frozenset(re.findall(r"\.([\w-]+)", m.group(2)))
    ids = re.findall(r"#([\w-]+)", m.group(2))
    if len(ids) > 1:
        return None
    return tag, frozenset(c.lower() for c in classes), (ids[0].lower() if ids else None)


def _rightmost(sel: str) -> str:
    """The last compound of a complex selector, without pseudo parts."""
    last = re.split(r"[\s>+~]+", sel.strip())[-1]
    return re.split(r"[:\[]", last)[0]


def parse_stylesheet(css: str) -> list[_Rule]:
    """Rules from a ``<style>`` block. Unevaluable selectors that set a
    hiding property become inexact rules on their rightmost compound."""
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    rules: list[_Rule] = []
    depth_conditional = 0
    for m in re.finditer(r"([^{}]*)\{([^{}]*)\}|([^{}]*)\{|\}", css):
        if m.group(3) is not None:  # opening an at-rule block (@media ...)
            depth_conditional += 1
            continue
        if m.group(0) == "}" or m.group(1) is None:
            depth_conditional = max(0, depth_conditional - 1)
            continue
        selectors, body = m.group(1).strip(), m.group(2)
        if selectors.startswith("@"):
            continue  # @font-face, @page: no text effect
        decls = _declarations(body)
        hiding = bool(set(decls) & HIDING_PROPS)
        for sel in (s.strip() for s in selectors.split(",")):
            parsed = _parse_selector(sel)
            exact = parsed is not None and depth_conditional == 0
            if parsed is None:
                if not hiding:
                    continue
                parsed = _parse_selector(_rightmost(sel)) or (None, frozenset(), None)
            tag, classes, ident = parsed
            rules.append(_Rule(tag, classes, ident, decls, exact))
    return rules


def _parse_colour(value: str) -> tuple[float, float, float, float] | None:
    """RGBA (0-255, alpha 0-1) or None when it can't be evaluated."""
    v = value.strip().lower()
    if v in NAMED_COLOURS:
        return (*NAMED_COLOURS[v], 1.0)
    if v == "transparent":
        return (0, 0, 0, 0.0)
    if m := re.fullmatch(r"#([0-9a-f]{3,8})", v):
        h = m.group(1)
        if len(h) in (3, 4):
            h = "".join(c * 2 for c in h)
        if len(h) not in (6, 8):
            return None
        a = int(h[6:8], 16) / 255 if len(h) == 8 else 1.0
        return (int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16), a)
    if m := re.fullmatch(r"rgba?\(([^)]*)\)", v):
        parts = [p for p in re.split(r"[\s,/]+", m.group(1)) if p]
        try:
            rgb = [
                float(p[:-1]) * 2.55 if p.endswith("%") else float(p) for p in parts[:3]
            ]
            a = 1.0
            if len(parts) > 3:
                a = (
                    float(parts[3][:-1]) / 100
                    if parts[3].endswith("%")
                    else float(parts[3])
                )
        except ValueError:
            return None
        if len(rgb) != 3:
            return None
        return (rgb[0], rgb[1], rgb[2], a)
    if m := re.fullmatch(r"hsla?\(([^)]*)\)", v):
        parts = [p for p in re.split(r"[\s,/]+", m.group(1)) if p]
        try:
            h = float(parts[0].removesuffix("deg")) % 360 / 360
            s = float(parts[1].rstrip("%")) / 100
            lum = float(parts[2].rstrip("%")) / 100
            a = (
                float(parts[3].rstrip("%")) / (100 if parts[3].endswith("%") else 1)
                if len(parts) > 3
                else 1.0
            )
        except (ValueError, IndexError):
            return None
        import colorsys

        r, g, b = colorsys.hls_to_rgb(h, lum, s)
        return (r * 255, g * 255, b * 255, a)
    return None


def _luminance(c: tuple[float, float, float, float]) -> float:
    def ch(x: float) -> float:
        x = max(0.0, min(255.0, x)) / 255
        return x / 12.92 if x <= 0.03928 else ((x + 0.055) / 1.055) ** 2.4

    return 0.2126 * ch(c[0]) + 0.7152 * ch(c[1]) + 0.0722 * ch(c[2])


def contrast(
    a: tuple[float, float, float, float], b: tuple[float, float, float, float]
) -> float:
    """WCAG contrast ratio of two opaque colours."""
    la, lb = sorted((_luminance(a), _luminance(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


def _length_px(value: str, font_px: float) -> float | None:
    v = value.strip().lower()
    if v in ("0", "0.0"):
        return 0.0
    if m := re.fullmatch(r"(-?[\d.]+)(px|pt|em|rem|%|vw|vh|cm|mm|in|ex|ch)?", v):
        n = float(m.group(1))
        unit = m.group(2) or "px"
        scale = {
            "px": 1.0,
            "pt": 4 / 3,
            "em": font_px,
            "rem": BASE_FONT_PX,
            "%": font_px / 100,
            "ex": font_px / 2,
            "ch": font_px / 2,
            "cm": 37.8,
            "mm": 3.78,
            "in": 96.0,
            "vw": 10.0,
            "vh": 10.0,
        }[unit]
        return n * scale
    keywords = {
        "xx-small": 9.0,
        "x-small": 10.0,
        "small": 13.0,
        "medium": 16.0,
        "large": 18.0,
        "x-large": 24.0,
        "xx-large": 32.0,
        "smaller": font_px * 0.83,
        "larger": font_px * 1.2,
    }
    return keywords.get(v)


# --- the tree -----------------------------------------------------------------------


@dataclass
class _Style:
    """Computed state inherited down the tree."""

    font_px: float = BASE_FONT_PX
    colour: tuple[float, float, float, float] = (0, 0, 0, 1.0)
    background: tuple[float, float, float, float] = (255, 255, 255, 1.0)
    opacity: float = 1.0
    visibility_hidden: bool = False
    hidden: str | None = None  # reason, once an ancestor hides everything
    suspect: bool = False
    colour_known: bool = True


_FONT_SIZE_ATTR = {
    "1": 10.0,
    "2": 13.0,
    "3": 16.0,
    "4": 18.0,
    "5": 24.0,
    "6": 32.0,
    "7": 48.0,
}


def _matches(rule: _Rule, tag: str, classes: frozenset[str], ident: str | None) -> bool:
    return (
        (rule.tag is None or rule.tag == tag)
        and rule.classes <= classes
        and (rule.ident is None or rule.ident == ident)
    )


class _Converter(HTMLParser):
    def __init__(self, rules: list[_Rule]) -> None:
        super().__init__(convert_charrefs=True)
        self.rules = rules
        self.stack: list[tuple[str, _Style]] = []
        self.root = _Style()
        self.out: list[str] = []
        self.reasons: Counter[str] = Counter()
        self.suspect = 0
        self.images = 0
        self.links = LinkCollector()
        self.raw_skip = 0  # inside script/style/head: no text
        self._last_hidden: tuple[int, str] | None = None

    # -- helpers ----------------------------------------------------------------------

    @property
    def style(self) -> _Style:
        return self.stack[-1][1] if self.stack else self.root

    def _compute(self, tag: str, attrs: dict[str, str]) -> _Style:
        parent = self.style
        s = _Style(**parent.__dict__)
        decls: dict[str, str] = {}
        inexact: dict[str, str] = {}
        classes = frozenset(attrs.get("class", "").lower().split())
        ident = attrs.get("id", "").lower() or None
        for rule in self.rules:
            if _matches(rule, tag, classes, ident):
                (decls if rule.exact else inexact).update(rule.decls)
        decls.update(_declarations(attrs.get("style", "")))
        # Presentational attributes.
        if "bgcolor" in attrs:
            decls.setdefault("background-color", attrs["bgcolor"])
        if tag == "font":
            if "color" in attrs:
                decls.setdefault("color", attrs["color"])
            if attrs.get("size", "").strip() in _FONT_SIZE_ATTR:
                decls.setdefault(
                    "font-size", f"{_FONT_SIZE_ATTR[attrs['size'].strip()]}px"
                )
        if inexact and set(inexact) & HIDING_PROPS:
            s.suspect = True
        if s.hidden is not None:
            return s
        if "hidden" in attrs:
            s.hidden = "hidden_attribute"
            return s
        if tag in HIDING_ELEMENTS:
            s.hidden = HIDING_ELEMENTS[tag]
            return s
        hidden = self._hiding_reason(decls, s)
        if hidden is not None:
            s.hidden = hidden
        return s

    def _hiding_reason(self, d: dict[str, str], s: _Style) -> str | None:
        if d.get("display", "").startswith("none"):
            return "display_none"
        vis = d.get("visibility")
        if vis in ("hidden", "collapse"):
            s.visibility_hidden = True
        elif vis == "visible":
            s.visibility_hidden = False
        if "font-size" in d:
            px = _length_px(d["font-size"], s.font_px)
            if px is None:
                s.suspect = True
            else:
                s.font_px = px
        if "font" in d:
            size = next(
                (
                    _length_px(tok.split("/")[0], s.font_px)
                    for tok in d["font"].split()
                    if re.match(r"^[\d.]+(px|pt|em|rem|%)?(/|$)", tok)
                ),
                None,
            )
            if size is not None:
                s.font_px = size
        if "opacity" in d:
            try:
                s.opacity *= float(d["opacity"].rstrip("%")) / (
                    100 if d["opacity"].endswith("%") else 1
                )
            except ValueError:
                s.suspect = True
        if "line-height" in d:
            lh = _length_px(d["line-height"], s.font_px)
            if lh is None and re.fullmatch(r"[\d.]+", d["line-height"]):
                lh = float(d["line-height"]) * s.font_px
            if lh is not None and lh <= 1:
                return "zero_line_height"
        overflow_hidden = any(
            d.get(k, "").startswith(("hidden", "clip"))
            for k in ("overflow", "overflow-x", "overflow-y")
        )
        for dim in ("width", "height", "max-width", "max-height"):
            if dim in d:
                px = _length_px(d[dim], s.font_px)
                if px is not None and px <= 1 and overflow_hidden:
                    return "zero_size"
        clip = d.get("clip", "")
        if clip and clip != "auto":
            return "clipped"
        clip_path = d.get("clip-path", "")
        if clip_path and clip_path != "none":
            return "clipped"
        if d.get("position") in ("absolute", "fixed", "relative"):
            for side in ("left", "top", "right", "bottom"):
                px = _length_px(d.get(side, ""), s.font_px) if side in d else None
                if px is not None and px <= -OFFSCREEN_PX:
                    return "offscreen"
        for prop in ("text-indent", "margin-left", "margin-top"):
            if prop in d:
                px = _length_px(d[prop], s.font_px)
                if px is not None and px <= -OFFSCREEN_PX:
                    return "offscreen"
        if m := re.search(
            r"translate[xy]?\(\s*(-[\d.]+(?:px|%|em)?)", d.get("transform", "")
        ):
            px = _length_px(m.group(1), s.font_px)
            if px is not None and px <= -OFFSCREEN_PX:
                return "offscreen"
        if re.search(r"scale\(\s*0(\.0+)?\s*[,)]", d.get("transform", "")):
            return "zero_size"
        for prop in ("color", "-webkit-text-fill-color"):
            if prop in d:
                c = _parse_colour(d[prop])
                if c is None:
                    if d[prop] not in ("inherit", "initial", "currentcolor"):
                        s.suspect = True  # unevaluable colour: never trusted
                else:
                    s.colour = c
                    s.colour_known = True
        bg = d.get("background-color") or d.get("background", "")
        if bg:
            token = bg.split()[0] if bg.split() else ""
            c = _parse_colour(bg) or _parse_colour(token)
            if c is not None and c[3] > 0.5:
                s.background = c
            elif c is None and "url(" not in bg and token not in ("none", "inherit"):
                s.suspect = True
        return None

    def _text_reason(self) -> str | None:
        s = self.style
        if s.hidden:
            return s.hidden
        if s.visibility_hidden:
            return "visibility_hidden"
        if s.opacity < MIN_OPACITY:
            return "opacity"
        if s.font_px < TINY_FONT_PX:
            return "tiny_font"
        if s.colour[3] < MIN_OPACITY:
            return "transparent_text"
        if s.colour_known and contrast(s.colour, s.background) < MIN_CONTRAST:
            return "low_contrast"
        return None

    # -- parser callbacks ------------------------------------------------------------

    def handle_starttag(
        self, tag: str, attrs_list: list[tuple[str, str | None]]
    ) -> None:
        tag = tag.lower()
        attrs = {k.lower(): (v or "") for k, v in attrs_list}
        if tag == "img":
            self.images += 1
            return
        if tag == "a" and attrs.get("href"):
            self.links.start(attrs["href"])
        if tag in VOID:
            if tag == "br" or tag == "hr":
                self.out.append("\n")
            return
        if tag in DROP_SILENTLY or tag == "style":
            self.raw_skip += 1
            self.stack.append((tag, self.style))
            return
        if (
            tag in ("p", "li", "tr", "td", "th")
            and self.stack
            and self.stack[-1][0] == tag
        ):
            self._close(tag)
        if len(self.stack) >= MAX_DEPTH:
            self.suspect += 1
            return
        self.stack.append((tag, self._compute(tag, attrs)))
        if tag in BLOCK:
            self.out.append("\n")
        elif tag in CELL:
            self.out.append(" ")

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)
        if tag.lower() not in VOID:
            self.handle_endtag(tag)

    def _close(self, tag: str) -> None:
        for i in range(len(self.stack) - 1, -1, -1):
            if self.stack[i][0] == tag:
                for closed, _ in self.stack[i:]:
                    if closed in DROP_SILENTLY or closed == "style":
                        self.raw_skip -= 1
                    if closed in BLOCK:
                        self.out.append("\n")
                del self.stack[i:]
                return

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if tag == "a":
            self.links.end()
        self._close(tag)

    def handle_data(self, data: str) -> None:
        if self.raw_skip:
            return
        if not data.strip():
            self.out.append(" ")
            return
        cleaned = _INVISIBLE.sub("", data)
        if cleaned != data:
            self.reasons["invisible_unicode"] += 1
        if not cleaned.strip():
            return
        reason = self._text_reason()
        if reason is not None:
            self.reasons[reason] += 1
            return
        if self.style.suspect:
            self.suspect += 1
            return
        self.links.text(cleaned)
        self.out.append(cleaned)

    def handle_comment(self, data: str) -> None:
        if data.strip():
            self.reasons["comment"] += 1

    def unknown_decl(self, data: str) -> None:  # CDATA and the like
        if data.strip():
            self.reasons["comment"] += 1


def _collapse(parts: list[str]) -> str:
    text = "".join(parts)
    lines = [" ".join(line.split()) for line in text.split("\n")]
    out: list[str] = []
    for line in lines:
        if line or (out and out[-1]):
            out.append(line)
    return "\n".join(out).strip()


def _style_blocks(html: str) -> str:
    return "\n".join(
        re.findall(r"<style[^>]*>(.*?)</style\s*>", html, flags=re.I | re.S)
    )


def _words(text: str) -> set[str]:
    return {w.casefold() for w in re.findall(r"[^\W_]{3,}", text)}


def plain_differs(plain: str, visible: str) -> bool:
    """The plain part says materially more than the HTML shows: more than
    20% of its words (and at least 5) aren't in the visible text."""
    p, v = _words(_INVISIBLE.sub("", plain)), _words(visible)
    extra = p - v
    return len(extra) >= 5 and len(extra) > 0.2 * max(len(p), 1)


def visible_text(html: str | None, plain: str | None = None) -> VisibleEmail:
    """Convert one email body. ``html`` is the text/html part, ``plain`` the
    text/plain part; either may be missing."""
    if not html:
        raw = plain or ""
        cleaned = _INVISIBLE.sub("", raw)
        reasons = {"invisible_unicode": 1} if cleaned != raw else {}
        collector = LinkCollector()
        collector.text(cleaned)
        return VisibleEmail(
            text=_collapse([cleaned]),
            hidden_text=HiddenText(sum(reasons.values()), reasons),
            suspect=0,
            links=collector.links(plain_text=cleaned),
            images_blocked=0,
            plain_mismatch=False,
        )
    suspect = 0
    if len(html) > MAX_HTML_CHARS:
        html = html[:MAX_HTML_CHARS]
        suspect += 1
    conv = _Converter(parse_stylesheet(_style_blocks(html)))
    conv.feed(html)
    conv.close()
    text = _collapse(conv.out)
    reasons = dict(conv.reasons)
    mismatch = bool(plain) and plain_differs(plain or "", text)
    return VisibleEmail(
        text=text,
        hidden_text=HiddenText(sum(reasons.values()), reasons),
        suspect=conv.suspect + suspect,
        links=conv.links.links(plain_text=text),
        images_blocked=conv.images,
        plain_mismatch=mismatch,
    )
