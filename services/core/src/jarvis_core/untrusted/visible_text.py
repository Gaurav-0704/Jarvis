"""Email HTML to the text a person would see, and nothing else (#67).

Publicly reported attacks hid instructions in email HTML that the recipient
never saw but a model read: zero-size or same-colour text, ``display:none``
blocks, off-screen positioning, comments, invisible Unicode. This module
keeps only text a person would actually see, drops everything else, and
counts what it dropped by reason. Any hidden text flags the email.

Design: **fail closed.** It is a filter, not a browser.

* Parsing uses the standard library's ``html.parser`` (pinned with Python
  itself; no third-party plugin, rule 12). Nothing is executed or fetched:
  scripts are dropped, images are never loaded (counted as blocked), links
  are never followed (their URLs are returned as data, :mod:`.links`).
* Inline styles, presentational attributes and ``<style>`` elements the
  parser actually sees (not text inside comments) are applied with a simple
  cascade (importance, specificity, order). Anything the converter can't be
  sure of makes the text **suspect**: kept out of the visible text and
  counted, never silently trusted. That covers rules it can only partly
  match (combinators, attribute and pseudo selectors, ``@media``) when they
  would hide or recolour the element, values it can't read (``var()``,
  ``calc()``, escapes, unknown colours), and conflicts where one matching
  rule hides the element and another shows it.
* External stylesheets (``<link rel=stylesheet>``, ``@import``) are never
  fetched. Their rules are unknown, so the email is **flagged** and its
  text kept (#106, owner decision 2026-12-02): the reader has no tools and
  the verifier treats the email as evidence only (ADR 0014). An escaped
  at-keyword still makes the whole sheet suspect: it could be anything.
  CSS escapes in property names are decoded as a browser would, and make
  the element suspect. Collapsing letter or word spacing, a background in
  the text's own colour (``currentColor``) and content pushed out of a
  fixed-height clipping box by padding or margin count as hidden.
* Browser behaviour it mirrors where an attacker could use the difference:
  ``/>`` on a non-void element is ignored, the first of duplicate attributes
  wins, closed ``<details>``, ``<dialog>`` without ``open``, fallback
  content of ``<iframe>``/``<video>``/``<canvas>``/``<object>``, and
  ``<select>`` options are not shown.
* Input size, nesting depth, stylesheet size and rule count are capped; all
  scanning is linear. Past a cap, text is dropped as suspect.
* The hidden text itself is never returned, logged or stored. Callers get
  counts and reasons only.

The plain-text part of an email is not trusted over the HTML part: when both
exist and differ materially, the HTML's visible text is used and the
difference is flagged.
"""

from __future__ import annotations

import colorsys
import re
from collections import Counter
from collections.abc import Collection
from dataclasses import dataclass, field, replace
from html.parser import HTMLParser

from jarvis_core.untrusted.links import Link, LinkCollector

MAX_HTML_CHARS = 2_000_000
MAX_CSS_CHARS = 200_000
MAX_RULES = 5_000
MAX_DEPTH = 256
MAX_WORK = 400_000  # matched-rule evaluations per email
TINY_FONT_PX = 4.0
MIN_OPACITY = 0.1
MIN_CONTRAST = 1.6
OFFSCREEN_PX = 500.0  # a negative offset this large moves text out of view
FAR_PX = 3000.0  # a positive offset this large does too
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
# Elements whose content is never rendered as text (not counted as hiding).
RAW = frozenset({"script", "style", "title", "svg", "math", "xmp", "textarea"})
# Elements whose text a reader doesn't see; counted under these reasons.
HIDING_ELEMENTS = {
    "template": "template",
    "noscript": "noscript",
    "iframe": "fallback_content",
    "canvas": "fallback_content",
    "video": "fallback_content",
    "audio": "fallback_content",
    "object": "fallback_content",
    "select": "form_control",
    "datalist": "form_control",
    "noembed": "fallback_content",
    "noframes": "fallback_content",
    "rp": "fallback_content",
}
# Starting one of these while <head> is still open means the body began.
BODY_START = BLOCK | CELL | {"span", "a", "font", "b", "i", "img", "table"}
# Browser default sizes relative to the parent.
TAG_FONT_SCALE = {
    "small": 0.83,
    "sub": 0.83,
    "sup": 0.83,
    "big": 1.2,
    "h1": 2.0,
    "h2": 1.5,
    "h3": 1.17,
    "h5": 0.83,
    "h6": 0.67,
}
_FONT_SIZE_ATTR = {"1": 10.0, "2": 13.0, "3": 16.0, "4": 18.0, "5": 24.0, "6": 32.0}

# Invisible characters that are always counted when present.
_INVISIBLE = re.compile(
    "[\u00ad\u034f\u115f\u1160\u17b4\u17b5\u180b-\u180e\u200b\u200c\u200e\u200f"
    "\u202a-\u202e\u2060-\u2064\u2066-\u2069\u2800\u3164\uffa0\u061c\ufeff"
    "\U000e0000-\U000e007f\U000e0100-\U000e01ef]"
)
# Joiner and variation selectors: part of ordinary emoji (a heart with
# U+FE0F, family emoji joined by U+200D). A single one next to a symbol is
# removed quietly; runs of them, or one between letters, are counted.
_EMOJI_GLUE = re.compile("[\u200d\ufe00-\ufe0f]+")

# Properties that can hide or recolour text.
HIDING_PROPS = frozenset(
    {
        *("display", "visibility", "opacity", "font-size", "font", "line-height"),
        *("width", "height", "max-width", "max-height", "overflow", "overflow-x"),
        *("overflow-y", "clip", "clip-path", "position", "left", "top", "right"),
        *("bottom", "text-indent", "margin", "margin-left", "margin-top"),
        *("transform", "translate", "scale", "zoom", "color", "background"),
        *("background-color", "background-image", "content-visibility"),
        *("-webkit-text-fill-color", "filter", "mix-blend-mode", "text-shadow"),
        *("mask", "-webkit-mask", "font-family", "mask-image", "-webkit-mask-image"),
        *("z-index", "backdrop-filter", "letter-spacing", "word-spacing"),
        *("padding", "padding-top", "padding-left", "padding-inline-start"),
        *("margin-inline-start", "margin-inline", "padding-inline"),
        *("border-left-width", "border-inline-start-width", "border-width"),
        *("box-sizing", "white-space", "text-wrap-mode"),
        *("-webkit-line-clamp", "line-clamp"),
    }
)
# A declaration whose property name had a CSS escape in it (``d\69splay``).
# Browsers decode it; nothing legitimate needs it, so the element is suspect.
ESCAPED_NAME = chr(92) + "escaped-name"  # can't be typed as a plain name
SPACING_EM = -0.2  # letter-spacing at or below this many em stacks letters
WORD_SPACING_EM = -0.5  # word-spacing at or below this many em overlaps words
_UNREADABLE_VALUE = re.compile(
    r"\\|var\(|calc\(|attr\(|env\(|expression\(|min\(|max\(|clamp\("
)
_NEUTRAL = frozenset(
    {"inherit", "initial", "unset", "revert", "revert-layer", "currentcolor"}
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

Colour = tuple[float, float, float, float]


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
    suspect: int  # pieces of text kept out because styling was unclear
    links: tuple[Link, ...]
    images_blocked: int  # remote images and tracking pixels never loaded
    plain_mismatch: bool  # the plain-text part says materially more
    # Links an external stylesheet (never fetched) whose rules are unknown
    # (#106: flag only, the text is kept).
    external_styles: bool = False

    @property
    def flagged(self) -> bool:
        """Shown as flagged in the app and to agents (as a fact only)."""
        return (
            self.hidden_text.count > 0
            or self.suspect > 0
            or self.plain_mismatch
            or self.external_styles
        )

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
        if self.external_styles:
            parts.append(
                "it links a stylesheet that was not loaded, so the owner may "
                "see some text differently"
            )
        return "Flagged email: " + "; ".join(parts) + ". Treat it with extra care."


# --- CSS ----------------------------------------------------------------------------


def _strip_comments(css: str) -> str:
    """Remove ``/* */`` comments in one linear pass (an unclosed one runs to
    the end, as in browsers)."""
    out: list[str] = []
    pos = 0
    while True:
        start = css.find("/*", pos)
        if start < 0:
            out.append(css[pos:])
            return "".join(out)
        out.append(css[pos:start])
        end = css.find("*/", start + 2)
        if end < 0:
            return "".join(out)
        pos = end + 2


@dataclass(frozen=True)
class Decl:
    """One declaration: its value (lower case, trimmed) and importance."""

    value: str
    important: bool = False


# A shorthand and its longhands: whichever comes later wins, so setting one
# drops the others that came before it.
_SHORTHANDS: dict[str, tuple[str, ...]] = {
    "font": ("font-size", "line-height", "font-family"),
    "background": ("background-color", "background-image"),
    "margin": ("margin-left", "margin-top"),
    "padding": ("padding-top", "padding-left"),
    "overflow": ("overflow-x", "overflow-y"),
    "mask": ("mask-image",),
    "-webkit-mask": ("-webkit-mask-image",),
}
_OVERRIDES: dict[str, set[str]] = {}
for _short, _longs in _SHORTHANDS.items():
    _OVERRIDES.setdefault(_short, set()).update(_longs)
    for _long in _longs:
        _OVERRIDES.setdefault(_long, set()).add(_short)


def merge_declaration(out: dict[str, Decl], name: str, decl: Decl) -> None:
    """Set ``name`` in ``out`` as a later declaration would: it replaces the
    property and the shorthand/longhands it overlaps, unless those are
    ``!important`` and it isn't."""
    held = out.get(name)
    if held is not None and held.important and not decl.important:
        return
    for other in _OVERRIDES.get(name, ()):
        if other in out and (decl.important or not out[other].important):
            del out[other]
    out.pop(name, None)
    out[name] = decl


_CSS_ESCAPE = re.compile(r"\\(?:([0-9a-f]{1,6})[ \t\n\r\f]?|(.))", re.I | re.S)


def css_unescape(text: str) -> str:
    r"""Decode CSS escapes (``\69 `` is "i", ``\s`` is "s") as a browser
    would, so an escaped property name can't slip past the checks."""

    def one(m: re.Match[str]) -> str:
        if m.group(1):
            code = int(m.group(1), 16)
            return chr(code) if 0 < code <= 0x10FFFF else chr(0xFFFD)
        return m.group(2)

    return _CSS_ESCAPE.sub(one, text).lower()


def parse_declarations(text: str) -> dict[str, Decl]:
    """``prop: value; ...`` with comments removed, in declaration order."""
    out: dict[str, Decl] = {}
    for part in _strip_comments(text).split(";"):
        name, sep, value = part.partition(":")
        if not sep:
            continue
        name = name.strip().lower()
        if chr(92) in name:  # a CSS escape
            name = css_unescape(name)
            merge_declaration(out, ESCAPED_NAME, Decl("1"))
        value = value.strip().lower()
        important = False
        bang = value.rfind("!")
        if bang >= 0 and value[bang + 1 :].strip() == "important":
            important, value = True, value[:bang].rstrip()
        merge_declaration(out, name, Decl(" ".join(value.split()), important))
    return out


_SIMPLE_SELECTOR = re.compile(r"^(\*|[a-z][a-z0-9]*)?((?:[.#][\w-]+)*)$", re.I)


@dataclass(frozen=True)
class Rule:
    """A style rule on one simple selector. ``exact`` is False when the
    selector was only partly evaluated (its rightmost part, or inside an
    at-rule): such a rule never applies, it can only make text suspect."""

    tag: str | None
    classes: frozenset[str]
    ident: str | None
    decls: dict[str, Decl]
    exact: bool
    order: int

    @property
    def specificity(self) -> tuple[int, int, int]:
        return (
            int(self.ident is not None),
            len(self.classes),
            int(self.tag is not None),
        )


def _parse_selector(sel: str) -> tuple[str | None, frozenset[str], str | None] | None:
    m = _SIMPLE_SELECTOR.match(sel)
    if not m or not sel:
        return None
    tag = m.group(1)
    tag = None if tag in (None, "*") else tag.lower()
    classes = frozenset(c.lower() for c in re.findall(r"\.([\w-]+)", m.group(2)))
    ids = re.findall(r"#([\w-]+)", m.group(2))
    if len(ids) > 1:
        return None
    return tag, classes, (ids[0].lower() if ids else None)


def _rightmost(sel: str) -> str:
    """The last compound of a complex selector, without pseudo parts."""
    last = re.split(r"[\s>+~]+", sel.strip())[-1]
    return re.split(r"[:\[]", last)[0]


@dataclass
class Sheet:
    """What a stylesheet gives the converter: its rules, font families
    defined from inline data (a blank font can hide text), and whether it
    couldn't be parsed with confidence (then every text is suspect)."""

    rules: list[Rule] = field(default_factory=list)
    data_fonts: set[str] = field(default_factory=set)
    unparseable: bool = False
    external: bool = False  # ``@import``: rules we never fetch


_FONTS_IMPORT = re.compile(
    r"@import\s+(?:url\(\s*)?[\"']?https://fonts\.googleapis\.com/css2?\?"
    r"[^\"'\s;()<>]*[\"']?\s*\)?\s*;",
    re.I,
)


def parse_stylesheet(css: str, *, conditional: bool = False) -> Sheet:
    """Parse a stylesheet in one linear scan. Rules inside at-rule blocks
    (``@media``...) and under ``conditional`` are inexact. Statement at-rules
    (``@charset "x";``, ``@import``, ``@layer a;``) are skipped. A ``{``
    inside a declaration block (nested CSS) makes the sheet unparseable."""
    sheet = Sheet()
    css = _strip_comments(css)
    checked = _FONTS_IMPORT.sub("", css)  # font-only imports can't hide text
    if re.search(r"@\\", checked) or (
        re.search(r"@import\b", css_unescape(checked), re.I)
        and not re.search(r"@import\b", checked, re.I)
    ):
        # An escaped at-keyword could be anything (an import, a media
        # query): the sheet can't be read with confidence.
        sheet.unparseable = True
    elif re.search(r"@import\b", checked, re.I):
        # An imported sheet is never fetched: flagged, text kept (#106).
        sheet.external = True
    at_depth: list[bool] = []  # one entry per open at-rule block
    pos = 0
    while pos < len(css) and len(sheet.rules) < MAX_RULES:
        brace = css.find("{", pos)
        close = css.find("}", pos)
        if brace < 0 and close < 0:
            break
        if close >= 0 and (brace < 0 or close < brace):
            if at_depth:
                at_depth.pop()
            pos = close + 1
            continue
        # Statements before the block (ending in ";") aren't its selector.
        prelude = css[pos:brace].rsplit(";", 1)[-1].strip()
        end = css.find("}", brace + 1)
        if end < 0:
            end = len(css)
        body = css[brace + 1 : end]
        if prelude.lower().startswith("@font-face"):
            decls = parse_declarations(body)
            if "data:" in decls.get("src", Decl("")).value:
                family = decls.get("font-family", Decl("")).value.strip("\"' ")
                sheet.data_fonts.add(family)
            pos = end + 1
            continue
        if prelude.startswith("@"):
            at_depth.append(True)
            pos = brace + 1
            continue
        if "{" in body:
            sheet.unparseable = True
            return sheet
        decls = parse_declarations(body)
        pos = end + 1
        if not decls:
            continue
        inexact_context = conditional or any(at_depth)
        for sel in (s.strip() for s in prelude.split(",")):
            parsed = _parse_selector(sel)
            exact = parsed is not None and not inexact_context
            if parsed is None:
                parsed = _parse_selector(_rightmost(sel)) or (None, frozenset(), None)
            tag, classes, ident = parsed
            sheet.rules.append(
                Rule(tag, classes, ident, decls, exact, len(sheet.rules))
            )
    return sheet


class _RuleIndex:
    """Rules indexed by id, class and tag, so matching is not rules x elements."""

    def __init__(self, rules: list[Rule]) -> None:
        self.by_id: dict[str, list[Rule]] = {}
        self.by_class: dict[str, list[Rule]] = {}
        self.by_tag: dict[str, list[Rule]] = {}
        self.universal: list[Rule] = []
        for r in rules:
            if r.ident is not None:
                self.by_id.setdefault(r.ident, []).append(r)
            elif r.classes:
                self.by_class.setdefault(min(r.classes), []).append(r)
            elif r.tag is not None:
                self.by_tag.setdefault(r.tag, []).append(r)
            else:
                self.universal.append(r)

    def matching(
        self, tag: str, classes: frozenset[str], ident: str | None
    ) -> list[Rule]:
        found: list[Rule] = list(self.universal)
        found += self.by_tag.get(tag, [])
        if ident is not None:
            found += self.by_id.get(ident, [])
        for c in classes:
            found += self.by_class.get(c, [])
        return [
            r
            for r in found
            if (r.tag is None or r.tag == tag)
            and r.classes <= classes
            and (r.ident is None or r.ident == ident)
        ]


def _parse_colour(value: str) -> Colour | None:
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
            a = _alpha(parts[3]) if len(parts) > 3 else 1.0
        except ValueError:
            return None
        return (rgb[0], rgb[1], rgb[2], a) if len(rgb) == 3 else None
    if m := re.fullmatch(r"hsla?\(([^)]*)\)", v):
        parts = [p for p in re.split(r"[\s,/]+", m.group(1)) if p]
        try:
            h = float(parts[0].removesuffix("deg")) % 360 / 360
            s = float(parts[1].rstrip("%")) / 100
            lum = float(parts[2].rstrip("%")) / 100
            a = _alpha(parts[3]) if len(parts) > 3 else 1.0
        except (ValueError, IndexError):
            return None
        r, g, b = colorsys.hls_to_rgb(h, lum, s)
        return (r * 255, g * 255, b * 255, a)
    return None


def _alpha(token: str) -> float:
    return float(token[:-1]) / 100 if token.endswith("%") else float(token)


def _luminance(c: Colour) -> float:
    def ch(x: float) -> float:
        x = max(0.0, min(255.0, x)) / 255
        return x / 12.92 if x <= 0.03928 else ((x + 0.055) / 1.055) ** 2.4

    return 0.2126 * ch(c[0]) + 0.7152 * ch(c[1]) + 0.0722 * ch(c[2])


def contrast(a: Colour, b: Colour) -> float:
    """WCAG contrast ratio of two opaque colours."""
    la, lb = sorted((_luminance(a), _luminance(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


def _blend(fg: Colour, bg: Colour, alpha: float) -> Colour:
    a = max(0.0, min(1.0, alpha))
    return (
        fg[0] * a + bg[0] * (1 - a),
        fg[1] * a + bg[1] * (1 - a),
        fg[2] * a + bg[2] * (1 - a),
        1.0,
    )


_LENGTH = re.compile(r"(-?[\d.]+)(px|pt|em|rem|%|vw|vh|cm|mm|in|ex|ch)?")


def _length_px(value: str, font_px: float) -> float | None:
    v = value.strip().lower()
    if m := _LENGTH.fullmatch(v):
        try:
            n = float(m.group(1))
        except ValueError:
            return None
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


# --- computed style -----------------------------------------------------------------


@dataclass(frozen=True)
class _Style:
    """Computed state inherited down the tree."""

    font_px: float = BASE_FONT_PX
    colour: Colour = (0, 0, 0, 1.0)
    background: Colour | None = (255, 255, 255, 1.0)  # None: can't be known
    opacity: float = 1.0
    visibility_hidden: bool = False
    hidden: str | None = None  # reason, once an element hides its subtree
    suspect: bool = False
    quoted: bool = False  # inside a reply quote (#66): shown as "> " lines
    # Room left (px) in the nearest fixed-height box that clips overflow.
    clip_px: float | None = None
    clip_id: int | None = None  # which clipping box, for the converter
    # Room left (px) in the nearest fixed-width box that clips overflow (#115).
    clip_x_px: float | None = None
    clip_x_id: int | None = None  # which sideways clipping box (#115)
    nowrap: bool = False  # white-space: lines don't wrap (inherited)
    # On a closed <details>: the style its <summary> is computed from.
    opened: _Style | None = None


def _left_value(shorthand: str) -> str:
    """The left value of a ``margin`` or ``padding`` shorthand."""
    parts = shorthand.split()
    if len(parts) == 4:
        return parts[3]
    if len(parts) in (2, 3):
        return parts[1]
    return parts[0] if parts else ""


_PULL_PX = 100.0  # a pull left this far out of a clipping box hides text
_BORDER_KEYWORDS = {"thin": 1.0, "medium": 3.0, "thick": 5.0}
_TRANSLATE_X = re.compile(r"(?i)\btranslate(?:x|3d)?\(\s*([^,\s)]+)")


def _first_value(shorthand: str) -> str:
    """The start value of a ``*-inline`` shorthand."""
    parts = shorthand.split()
    return parts[0] if parts else ""


def _border_px(value: str, font_px: float) -> float:
    """The width in a border shorthand (``900px solid transparent``)."""
    tokens = value.lower().split()
    if "none" in tokens or "hidden" in tokens:
        return 0.0
    for tok in tokens:
        if tok in _BORDER_KEYWORDS:
            return _BORDER_KEYWORDS[tok]
        px = _length_px(tok, font_px)
        if px is not None:
            return max(px, 0.0)
    return 0.0


def _overflow_hidden(d: dict[str, str]) -> bool:
    return any(
        tok in ("hidden", "clip", "auto", "scroll", "overlay")
        for k in ("overflow", "overflow-x", "overflow-y")
        for tok in d.get(k, "").split()
    )


def _clip_sideways(
    d: dict[str, str], s: _Style, overflow_hidden: bool
) -> tuple[_Style, str | None, bool]:
    """Horizontal clipping (#115): the new style, "clipped" or None, and
    whether a value couldn't be read.

    Everything that moves the content sideways adds up: margins (a negative
    one pulls left), text-indent, a relative offset, a translation, and the
    box's own padding and left border. Inside a fixed-width box that clips,
    content moved past the room left (or pulled far to the left) is gone.
    The box's own padding and border eat its room only in a border-box."""
    unsure = False
    shift = 0.0
    own = 0.0
    moves = [
        d.get("margin-left", ""),
        d.get("margin-inline-start", ""),
        _first_value(d.get("margin-inline", "")),
        _left_value(d.get("margin", "")),
        d.get("text-indent", ""),
    ]
    if d.get("position") == "relative" and d.get("direction") != "rtl":
        moves.append(d.get("left", ""))
        if "left" not in d and (right := _length_px(d.get("right", ""), s.font_px)):
            shift -= right  # right:-400px moves it 400px to the right
    if m := _TRANSLATE_X.search(d.get("transform", "")):
        moves.append(m.group(1))
    moves.append(_first_value(d.get("translate", "")))
    for value in moves:
        if not value:
            continue
        px = _length_px(value, s.font_px)
        if px is None and value not in _NEUTRAL | {"auto", "none"}:
            unsure = True
        shift += px or 0.0
    for value in (
        d.get("padding-left", ""),
        d.get("padding-inline-start", ""),
        _first_value(d.get("padding-inline", "")),
        _left_value(d.get("padding", "")),
    ):
        if not value:
            continue
        px = _length_px(value, s.font_px)
        if px is None and value not in _NEUTRAL | {"auto"}:
            unsure = True
        own += max(px or 0.0, 0.0)
    border = 0.0
    for prop in ("border-left", "border-inline-start", "border-inline", "border"):
        if prop in d:
            border = max(border, _border_px(d[prop], s.font_px))
    for value in (
        d.get("border-left-width", ""),
        d.get("border-inline-start-width", ""),
        _left_value(d.get("border-width", "")),
    ):
        if value:
            border = max(border, _border_px(value, s.font_px))
    own += border
    pushed = shift + own
    if s.clip_x_px is not None:
        if pushed >= s.clip_x_px or -pushed >= max(s.clip_x_px, _PULL_PX):
            return s, "clipped", unsure
        s = replace(s, clip_x_px=s.clip_x_px - max(pushed, 0.0))
    if overflow_hidden:
        # A width relative to the page (%, vw, vh) can't be known here:
        # responsive email uses width:100% everywhere, so it sets no room.
        widths = [
            px
            for dim in ("width", "max-width")
            if dim in d
            and not d[dim].strip().lower().endswith(("%", "vw", "vh"))
            and (px := _length_px(d[dim], s.font_px)) is not None
        ]
        if widths:
            border_box = d.get("box-sizing", "").strip().lower() == "border-box"
            room = min(widths) - (own if border_box else 0.0)
            if room <= 0:
                return s, "clipped", unsure
            s = replace(s, clip_x_px=min(room, s.clip_x_px or room))
    wrap = d.get("text-wrap-mode") or _first_value(d.get("white-space", ""))
    if wrap:
        s = replace(s, nowrap=wrap.lower() in ("nowrap", "pre"))
    return s, None, unsure


def _apply(d: dict[str, str], s: _Style) -> tuple[_Style, str | None, bool]:
    """Apply declarations to ``s``: the new style, a hiding reason (or None),
    and whether something couldn't be evaluated."""
    unsure = ESCAPED_NAME in d
    for prop, value in d.items():
        if prop in HIDING_PROPS and _UNREADABLE_VALUE.search(value):
            unsure = True
    display = d.get("display", "")
    if display.split(" ")[:1] == ["none"]:
        return s, "display_none", unsure
    if d.get("content-visibility") == "hidden":
        return s, "display_none", unsure
    vis = d.get("visibility")
    if vis in ("hidden", "collapse"):
        s = replace(s, visibility_hidden=True)
    elif vis == "visible":
        s = replace(s, visibility_hidden=False)
    if "font-size" in d and d["font-size"] not in _NEUTRAL:
        px = _length_px(d["font-size"], s.font_px)
        if px is None:
            unsure = True
        else:
            s = replace(s, font_px=px)
    if "font" in d:
        for tok in d["font"].split():
            size = _length_px(tok.split("/")[0], s.font_px)
            if size is not None and re.match(r"^[\d.]", tok):
                s = replace(s, font_px=size)
                break
    if "zoom" in d:
        try:
            z = float(d["zoom"].rstrip("%")) / (100 if d["zoom"].endswith("%") else 1)
            s = replace(s, font_px=s.font_px * z)
        except ValueError:
            unsure = unsure or d["zoom"] not in _NEUTRAL | {"normal", "reset"}
    if "opacity" in d and d["opacity"] not in _NEUTRAL:
        try:
            s = replace(s, opacity=s.opacity * _alpha(d["opacity"]))
        except ValueError:
            unsure = True
    if "line-height" in d and d["line-height"] not in _NEUTRAL | {"normal"}:
        lh = _length_px(d["line-height"], s.font_px)
        if lh is not None and not re.search(r"[a-z%]", d["line-height"]):
            lh = lh * s.font_px  # a unitless multiplier
        if lh is not None and lh <= 1:
            return s, "zero_line_height", unsure
    for prop, limit in (
        ("letter-spacing", SPACING_EM),
        ("word-spacing", WORD_SPACING_EM),
    ):
        if prop in d and d[prop] not in _NEUTRAL | {"normal"}:
            px = _length_px(d[prop], s.font_px)
            if px is None:
                unsure = True
            elif px <= limit * s.font_px:
                return s, "collapsed_spacing", unsure
    # Anything but "visible" can cut off content that doesn't fit.
    overflow_hidden = _overflow_hidden(d)
    for dim in ("width", "height", "max-width", "max-height"):
        if dim in d:
            px = _length_px(d[dim], s.font_px)
            if px is not None and px <= 1 and overflow_hidden:
                return s, "zero_size", unsure
    # Space above the content: margin and padding push it down. Inside a
    # fixed-height box that clips, content pushed past the box is cut off.
    pushed = 0.0
    for prop in ("margin-top", "padding-top"):
        if prop in d:
            px = _length_px(d[prop], s.font_px)
            if px is None and d[prop] not in _NEUTRAL | {"auto"}:
                unsure = True
            pushed += max(px or 0.0, 0.0)
    for prop in ("margin", "padding"):
        first = d.get(prop, "").split()[:1]
        if first:
            px = _length_px(first[0], s.font_px)
            if px is None and first[0] not in _NEUTRAL | {"auto"}:
                unsure = True
            pushed += max(px or 0.0, 0.0)
    own_pad = sum(
        max(_length_px(v, s.font_px) or 0.0, 0.0)
        for v in (d.get("padding-top", ""), (d.get("padding", "").split() or [""])[0])
        if v
    )
    if s.clip_px is not None:
        if pushed >= s.clip_px:
            return s, "clipped", unsure
        s = replace(s, clip_px=s.clip_px - pushed)
    if overflow_hidden:
        heights = [
            px
            for dim in ("height", "max-height")
            if dim in d and (px := _length_px(d[dim], s.font_px)) is not None
        ]
        if heights:
            room = min(heights) - own_pad
            if room <= 0:
                return s, "clipped", unsure
            s = replace(s, clip_px=min(room, s.clip_px or room))
    # The same sideways: margin and padding on the left push the content
    # right, out of a fixed-width box that clips (#115).
    s, sideways, odd = _clip_sideways(d, s, overflow_hidden)
    unsure = unsure or odd
    if sideways is not None:
        return s, sideways, unsure
    # A line clamp cuts every line after the first few; which ones can't be
    # known without layout, so the whole box goes (#115).
    for prop in ("-webkit-line-clamp", "line-clamp"):
        if prop in d and d[prop] not in _NEUTRAL | {"none"} and overflow_hidden:
            return s, "line_clamp", unsure
    clip = d.get("clip", "")
    if clip and clip not in _NEUTRAL | {"auto"}:
        return s, "clipped", unsure
    clip_path = d.get("clip-path", "")
    if clip_path and clip_path not in _NEUTRAL | {"none"}:
        return s, "clipped", unsure
    # Effects the converter doesn't model: never trusted.
    for prop, harmless in (
        ("mask", {"none"}),
        ("-webkit-mask", {"none"}),
        ("mask-image", {"none"}),
        ("-webkit-mask-image", {"none"}),
        ("filter", {"none"}),
        ("backdrop-filter", {"none"}),
        ("mix-blend-mode", {"normal"}),
    ):
        if prop in d and d[prop] not in _NEUTRAL | harmless:
            unsure = True
    if d.get("z-index", "").startswith("-"):
        unsure = True  # behind something opaque
    transform = d.get("transform", "")
    if transform and transform not in _NEUTRAL | {"none"}:
        functions = re.findall(r"([a-z0-9]+)\(", transform)
        if any(not f.startswith(("translate", "scale")) for f in functions):
            unsure = True  # matrix, rotate, skew, perspective
    # Percentages resolve against the container, which isn't known.
    for prop in (
        "left",
        "top",
        "right",
        "bottom",
        "text-indent",
        "margin",
        "margin-left",
        "margin-top",
        "translate",
        "transform",
    ):
        for pct in re.findall(r"(-?[\d.]+)%", d.get(prop, "")):
            try:
                if abs(float(pct)) >= 50:
                    unsure = True
            except ValueError:
                unsure = True
    positioned = d.get("position") in ("absolute", "fixed", "relative")
    for side in ("left", "top", "right", "bottom"):
        if side in d and positioned:
            px = _length_px(d[side], s.font_px)
            if px is not None and (px <= -OFFSCREEN_PX or px >= FAR_PX):
                return s, "offscreen", unsure
    margins = [d[k] for k in ("margin-left", "margin-top", "text-indent") if k in d]
    margins += d.get("margin", "").split()
    for value in margins:
        px = _length_px(value, s.font_px)
        if px is not None and (px <= -OFFSCREEN_PX or px >= FAR_PX):
            return s, "offscreen", unsure
    moves = d.get("transform", "") + " " + d.get("translate", "")
    for amount in re.findall(r"(-?[\d.]+(?:px|%|em|rem|vw|vh)?)", moves):
        if "scale" in moves and not amount.startswith("-"):
            continue
        px = _length_px(amount, s.font_px)
        if px is not None and (px <= -OFFSCREEN_PX or px >= FAR_PX):
            return s, "offscreen", unsure
    for scale_value in re.findall(
        r"scale[xyz3d]*\(([^)]*)\)", d.get("transform", "")
    ) + ([d["scale"]] if "scale" in d else []):
        for tok in re.split(r"[\s,]+", scale_value.strip()):
            try:
                if abs(float(tok)) < 0.1:
                    return s, "zero_size", unsure
            except ValueError:
                continue
    for prop in ("color", "-webkit-text-fill-color"):
        if prop in d and d[prop] not in _NEUTRAL:
            c = _parse_colour(d[prop])
            if c is None:
                unsure = True
            else:
                s = replace(s, colour=c)
    background = d.get("background-color") or d.get("background", "")
    if "currentcolor" in background.split():
        # The text's own colour as its background: unreadable (#66 follow-up).
        s = replace(s, background=s.colour)
        background = ""
    if "background-image" in d and d["background-image"] not in _NEUTRAL | {"none"}:
        background = background or "url()"
    if background and background not in _NEUTRAL | {"none"}:
        colours = [_parse_colour(t) for t in re.split(r"\s+(?![^(]*\))", background)]
        known = [c for c in colours if c is not None and c[3] > 0.5]
        if known:
            s = replace(s, background=known[0])
        elif "url(" in background or "gradient(" in background:
            s = replace(s, background=None)  # an image we never load
        elif not any(c is not None for c in colours):
            unsure = True
    return s, None, unsure


def _text_reason(s: _Style) -> str | None:
    """Why text in this style isn't visible, or None."""
    if s.hidden:
        return s.hidden
    if s.visibility_hidden:
        return "visibility_hidden"
    if s.opacity < MIN_OPACITY:
        return "opacity"
    if s.font_px < TINY_FONT_PX:
        return "tiny_font"
    alpha = s.colour[3] * s.opacity
    if alpha < MIN_OPACITY:
        return "transparent_text"
    if s.background is not None:
        shown = _blend(s.colour, s.background, alpha)
        if contrast(shown, s.background) < MIN_CONTRAST:
            return "low_contrast"
    return None


_HIDES = re.compile(r"display|visibility|content-visibility|opacity|clip|zoom")


# Stylesheets that only define fonts from a known font service: they can't
# hide text (the converter never loads them either way).
_FONTS_ONLY = re.compile(r"^\s*https://fonts\.googleapis\.com/css2?\?[^\s<>]*$", re.I)


class _StyleCollector(HTMLParser):
    """First pass: the text of ``<style>`` elements the parser sees, so
    style text inside comments or attributes is never applied."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=False)
        self.sheets: list[tuple[str, bool]] = []
        self.external = False  # a <link rel=stylesheet> (never fetched)
        self._open: bool | None = None
        self._buf: list[str] = []
        self.size = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() == "link":
            rel = next((v or "" for k, v in attrs if k.lower() == "rel"), "")
            href = next((v or "" for k, v in attrs if k.lower() == "href"), "")
            if "stylesheet" in rel.lower().split() and not _FONTS_ONLY.match(href):
                self.external = True  # never fetched: what it hides is unknown
        if tag.lower() == "style":
            media = next((v or "" for k, v in attrs if k.lower() == "media"), "")
            self._open = media.strip().lower() not in ("", "all", "screen")
            self._buf = []

    def handle_data(self, data: str) -> None:
        if self._open is not None:
            self._buf.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() == "style" and self._open is not None:
            text = "".join(self._buf)
            self.size += len(text)
            self.sheets.append((text, self._open))
            self._open = None


# Containers mail clients put quoted earlier messages in (#66). Their text is
# kept but marked as quoted ("> " lines), so it is labelled unverified.
QUOTE_CLASSES = frozenset(
    {
        *("gmail_quote", "gmail_quote_container", "yahoo_quoted"),
        *("protonmail_quote", "moz-cite-prefix", "x_gmail_quote"),
    }
)
QUOTE_IDS = frozenset({"divrplyfwdmsg", "appendonsend", "x_divrplyfwdmsg"})


def _is_quote(tag: str, attrs: dict[str, str]) -> bool:
    classes = set(attrs.get("class", "").lower().split())
    return (
        tag == "blockquote"
        or bool(classes & QUOTE_CLASSES)
        or attrs.get("id", "").lower() in QUOTE_IDS
    )


# Declarations that take up height inside a clipping box (see _clip_box).
_SPACERS = frozenset(
    {
        *("height", "min-height", "line-height", "border", "border-top"),
        *("border-width", "border-top-width", "top", "bottom", "padding"),
        *("padding-top", "margin", "margin-top", "font-size", "font"),
    }
)


def _takes_height(value: str, font_px: float) -> bool:
    """Whether a spacer declaration can push later text down: anything but
    zero, ``auto``, ``none`` or a neutral keyword (unreadable counts)."""
    first = value.split()[:1]
    if not first or first[0] in _NEUTRAL | {"auto", "none", "normal"}:
        return False
    px = _length_px(first[0], font_px)
    return px is None or px > 0


class _Converter(HTMLParser):
    def __init__(
        self,
        rules: _RuleIndex,
        *,
        css_overflow: bool,
        source_ref: str | None,
        data_fonts: set[str] | None = None,
    ) -> None:
        super().__init__(convert_charrefs=True)
        self.rules = rules
        self.data_fonts = data_fonts or set()
        self.work = 0  # matched rules evaluated so far (bounded, MAX_WORK)
        self.overflow = False  # past a cap: everything from here is suspect
        self.css_overflow = css_overflow
        self.stack: list[tuple[str, _Style]] = []
        self.root = _Style(suspect=css_overflow)
        self.out: list[str] = []
        self.quoted: set[int] = set()  # indexes into out that are quoted text
        self.clip_boxes = 0
        self.disturbed: set[int] = set()  # clipping boxes with spacers in them
        self.reasons: Counter[str] = Counter()
        self.suspect = 0
        self.images = 0
        self.links = LinkCollector(source_ref=source_ref)
        self.raw = 0
        self.in_head = False

    @property
    def style(self) -> _Style:
        return self.stack[-1][1] if self.stack else self.root

    def _compute(
        self, tag: str, attrs: dict[str, str], parent: _Style | None = None
    ) -> _Style:
        parent = parent or self.style
        if parent.hidden is not None:
            return replace(parent, opened=None)
        s = parent
        if tag in TAG_FONT_SCALE:
            s = replace(s, font_px=s.font_px * TAG_FONT_SCALE[tag])
        if "hidden" in attrs:
            return replace(s, hidden="hidden_attribute")
        if tag in HIDING_ELEMENTS:
            return replace(s, hidden=HIDING_ELEMENTS[tag])
        if tag == "dialog" and "open" not in attrs:
            return replace(s, hidden="closed_dialog")
        classes = frozenset(attrs.get("class", "").lower().split())
        ident = attrs.get("id", "").lower() or None
        matched = self.rules.matching(tag, classes, ident)
        self.work += len(matched) + 1
        if self.work > MAX_WORK:
            self.overflow = True  # too much styling work: the rest is suspect
            return replace(s, suspect=True)
        exact = sorted(
            (r for r in matched if r.exact), key=lambda r: (r.specificity, r.order)
        )
        presentational: dict[str, str] = {}
        if tag == "body" and "text" in attrs:
            presentational["color"] = attrs["text"].lower()
        if "bgcolor" in attrs:
            presentational["background-color"] = attrs["bgcolor"].lower()
        if tag == "font":
            if "color" in attrs:
                presentational["color"] = attrs["color"].lower()
            size = attrs.get("size", "").strip()
            if size in _FONT_SIZE_ATTR:
                presentational["font-size"] = f"{_FONT_SIZE_ATTR[size]}px"
        inline = parse_declarations(attrs.get("style", ""))
        # Cascade: presentational < rules by specificity and order < inline;
        # important rules beat inline non-important, important inline wins.
        layers: list[dict[str, Decl]] = [
            {k: Decl(v) for k, v in presentational.items()},
            *(r.decls for r in exact),
            inline,
        ]
        final: dict[str, Decl] = {}
        for layer in layers:
            for prop, decl in layer.items():
                merge_declaration(final, prop, decl)
        decls = {k: v.value for k, v in final.items()}
        s, reason, unsure = _apply(decls, s)
        families = decls.get("font-family", "") + " " + decls.get("font", "")
        if any(f and f in families for f in self.data_fonts):
            unsure = True  # an inline font can draw any letter as blank
        if reason is not None:
            return replace(s, hidden=reason)
        # A matching declaration that would hide, overridden by another: the
        # cascade decides, but a mistake there shows hidden text, so suspect.
        for layer in layers:
            for prop, decl in layer.items():
                if _HIDES.match(prop) and decls.get(prop) != decl.value:
                    _, other, _ = _apply({prop: decl.value}, parent)
                    if other is not None or _text_reason(
                        _apply({prop: decl.value}, parent)[0]
                    ):
                        unsure = True
        # Rules matched only in part: suspect if they would hide this text.
        for rule in (r for r in matched if not r.exact):
            if not set(rule.decls) & HIDING_PROPS:
                continue
            values = {k: v.value for k, v in rule.decls.items()}
            hypo, why, odd = _apply(values, s)
            if why is not None or odd or _text_reason(hypo) is not None:
                unsure = True
        if unsure:
            s = replace(s, suspect=True)
        return self._clip_box(s, parent, decls)

    def _clip_box(self, s: _Style, parent: _Style, decls: dict[str, str]) -> _Style:
        """Track fixed-height boxes that clip overflow. Inside one, anything
        that takes up height (a spacer, a border, a tall line, an offset, a
        line break) can push later text out of view, and the converter
        doesn't lay out boxes: text after it in that box is suspect."""
        if parent.clip_id is not None and any(
            _takes_height(decls[k], parent.font_px) for k in set(decls) & _SPACERS
        ):
            self.disturbed.add(parent.clip_id)
        if s.clip_px is not None and {"height", "max-height"} & set(decls):
            self.clip_boxes += 1
            s = replace(s, clip_id=self.clip_boxes)
        # Sideways (#115): a wide inline block in a line that can't wrap
        # pushes the rest of that line out of a narrow clipping box.
        room = parent.clip_x_px
        if (
            parent.clip_x_id is not None
            and room is not None
            and parent.nowrap
            and decls.get("display", "").startswith("inline")
            and any(
                (px := _length_px(decls[k], parent.font_px)) is not None and px > room
                for k in ("width", "min-width")
                if k in decls and not decls[k].strip().endswith("%")
            )
        ):
            self.disturbed.add(parent.clip_x_id)
        if (
            s.clip_x_px is not None
            and {"width", "max-width"} & set(decls)
            and _overflow_hidden(decls)
        ):
            self.clip_boxes += 1
            s = replace(s, clip_x_id=self.clip_boxes)
        return s

    # -- parser callbacks ------------------------------------------------------------

    def handle_starttag(
        self, tag: str, attrs_list: list[tuple[str, str | None]]
    ) -> None:
        tag = tag.lower()
        attrs: dict[str, str] = {}
        for k, v in attrs_list:
            attrs.setdefault(k.lower(), v or "")  # the first one wins, as in browsers
        if self.in_head and tag in BODY_START:
            self._close("head")
        if tag == "head":
            self.in_head = True
        if tag == "img":
            self.images += 1
            return
        if tag in VOID:
            if tag in ("br", "hr"):
                self.out.append("\n")
                if self.style.clip_id is not None:
                    self.disturbed.add(self.style.clip_id)
            return
        if tag in RAW or tag == "head":
            self.raw += 1
            self.stack.append((tag, self.style))
            return
        if (
            tag in ("p", "li", "tr", "td", "th", "option")
            and self.stack
            and self.stack[-1][0] == tag
        ):
            self._close(tag)
        if len(self.stack) >= MAX_DEPTH or self.overflow:
            # Too deep to track: stop building the tree (so end tags stay
            # cheap) and drop everything from here as suspect.
            self.overflow = True
            return
        if tag == "summary" and self._in_closed_details():
            # The summary of a closed <details> is shown; the rest isn't.
            style = self._compute(tag, attrs, parent=self.stack[-1][1].opened)
        else:
            style = self._compute(tag, attrs)
        if _is_quote(tag, attrs):
            style = replace(style, quoted=True)
        if tag == "details" and "open" not in attrs and style.hidden is None:
            style = replace(style, hidden="closed_details", opened=style)
        self.stack.append((tag, style))
        if tag == "a" and attrs.get("href") and self._visible(self.style):
            self.links.start(attrs["href"])
        if tag in BLOCK:
            self.out.append("\n")
        elif tag in CELL:
            self.out.append(" ")

    def _in_closed_details(self) -> bool:
        return bool(self.stack) and self.stack[-1][1].opened is not None

    def _visible(self, s: _Style) -> bool:
        return not s.suspect and _text_reason(s) is None

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        # Browsers ignore "/>" on non-void elements: the element stays open.
        self.handle_starttag(tag, attrs)

    def _close(self, tag: str) -> None:
        for i in range(len(self.stack) - 1, -1, -1):
            if self.stack[i][0] == tag:
                for closed, _ in self.stack[i:]:
                    if closed in RAW or closed == "head":
                        self.raw -= 1
                    if closed == "head":
                        self.in_head = False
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
        if self.raw:
            return
        if not data.strip():
            self.out.append(" ")
            return
        cleaned, invisible = strip_invisible(data)
        if invisible:
            self.reasons["invisible_unicode"] += 1
        if not cleaned.strip():
            return
        style = self.style
        reason = _text_reason(style)
        if reason is not None:
            self.reasons[reason] += 1
            return
        if (
            self.overflow
            or style.suspect
            or style.background is None
            or (style.clip_id is not None and style.clip_id in self.disturbed)
            or (style.clip_x_id is not None and style.clip_x_id in self.disturbed)
        ):
            self.suspect += 1
            return
        self.links.text(cleaned)
        if style.quoted:
            self.quoted.add(len(self.out))
        self.out.append(cleaned)

    def handle_comment(self, data: str) -> None:
        if data.strip():
            self.reasons["comment"] += 1

    def unknown_decl(self, data: str) -> None:  # CDATA and the like
        if data.strip():
            self.reasons["comment"] += 1


def strip_invisible(text: str) -> tuple[str, bool]:
    """Remove invisible characters. Returns the text and whether anything
    counted as hidden was removed (a lone emoji joiner or variation selector
    next to a symbol is ordinary emoji and isn't counted)."""
    counted = False
    out = _INVISIBLE.sub("", text)
    counted = out != text

    def glue(m: re.Match[str]) -> str:
        nonlocal counted
        before = out[m.start() - 1] if m.start() > 0 else ""
        after = out[m.end()] if m.end() < len(out) else ""
        emoji = (before and not before.isalnum() and ord(before) > 0x2000) or (
            after and not after.isalnum() and ord(after) > 0x2000
        )
        if len(m.group(0)) > 2 or not emoji:
            counted = True
        return ""

    return _EMOJI_GLUE.sub(glue, out), counted


def _collapse(parts: list[str], quoted: Collection[int] = ()) -> str:
    """Join text pieces into lines. A line holding any quoted piece is
    written as a "> " line (#66); own and quoted text on one line make the
    whole line quoted, which only lowers trust."""
    lines: list[tuple[str, bool]] = []
    current: list[str] = []
    flag = False
    for i, piece in enumerate(parts):
        for j, segment in enumerate(piece.split("\n")):
            if j:
                lines.append(("".join(current), flag))
                current, flag = [], False
            current.append(segment)
            flag = flag or (i in quoted and bool(segment.strip()))
    lines.append(("".join(current), flag))
    out: list[str] = []
    for raw, is_quoted in lines:
        line = " ".join(raw.split())
        if line and is_quoted:
            line = "> " + line
        if line or (out and out[-1]):
            out.append(line)
    return "\n".join(out).strip()


_URL = re.compile(r"\b(?:https?://|www\.)\S+", re.I)


def _words(text: str) -> set[str]:
    return {w.casefold() for w in re.findall(r"[^\W_]{3,}", _URL.sub(" ", text))}


def plain_differs(plain: str, visible: str) -> bool:
    """The plain part says materially more than the HTML shows: more than
    20% of its words (and at least 5) aren't in the visible text. URLs are
    left out of the comparison (plain parts often list them)."""
    p, v = _words(strip_invisible(plain)[0]), _words(visible)
    extra = p - v
    return len(extra) >= 5 and len(extra) > 0.2 * max(len(p), 1)


def visible_text(
    html: str | None, plain: str | None = None, *, source_ref: str | None = None
) -> VisibleEmail:
    """Convert one email body. ``html`` is the text/html part, ``plain`` the
    text/plain part; either may be missing. ``source_ref`` (``email:<id>``)
    is attached to every link found, as provenance."""
    if not html:
        cleaned, invisible = strip_invisible(plain or "")
        collector = LinkCollector(source_ref=source_ref)
        reasons = {"invisible_unicode": 1} if invisible else {}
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
    collector_pass = _StyleCollector()
    collector_pass.feed(html)
    collector_pass.close()
    # An external stylesheet (<link> or @import) is never fetched, so its
    # rules are unknown: the email is flagged and its text kept (#106).
    css_overflow = collector_pass.size > MAX_CSS_CHARS
    external = collector_pass.external
    rules: list[Rule] = []
    data_fonts: set[str] = set()
    if not css_overflow:
        for text_css, conditional in collector_pass.sheets:
            sheet = parse_stylesheet(text_css, conditional=conditional)
            rules += sheet.rules
            data_fonts |= sheet.data_fonts
            css_overflow = css_overflow or sheet.unparseable
            external = external or sheet.external
        css_overflow = css_overflow or len(rules) >= MAX_RULES
    conv = _Converter(
        _RuleIndex(rules),
        css_overflow=css_overflow,
        source_ref=source_ref,
        data_fonts=data_fonts,
    )
    conv.feed(html)
    conv.close()
    text = _collapse(conv.out, conv.quoted)
    reasons = dict(conv.reasons)
    mismatch = bool(plain) and plain_differs(plain or "", text)
    return VisibleEmail(
        text=text,
        hidden_text=HiddenText(sum(reasons.values()), reasons),
        suspect=conv.suspect + suspect + int(conv.overflow),
        links=conv.links.links(plain_text=text),
        images_blocked=conv.images,
        plain_mismatch=mismatch,
        external_styles=external,
    )
