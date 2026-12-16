"""Words for the memory keyword index (ADR 0046).

A word is a run of letters, combining marks and digits in any script, so
Devanagari and Telugu words keep their vowel signs (owner decision D4:
English, Hindi and Telugu, in their own scripts or in Latin letters).
Words are NFKC-normalised and case-folded; very common English words are
dropped. Only keyed hashes of these words are stored
(:func:`jarvis_core.db.sealed.term_hash`), never the words.
"""

from __future__ import annotations

import unicodedata

MAX_WORD = 64
MAX_WORDS = 200

# Common English words that match almost every memory. Short on purpose:
# a missed stop word only costs a weaker ranking, a wrong one loses a match.
STOP_WORDS = frozenset(
    [
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "but",
        "by",
        "do",
        "does",
        "for",
        "from",
        "had",
        "has",
        "have",
        "he",
        "her",
        "his",
        "i",
        "if",
        "in",
        "into",
        "is",
        "it",
        "its",
        "me",
        "my",
        "of",
        "on",
        "or",
        "our",
        "she",
        "so",
        "than",
        "that",
        "the",
        "their",
        "them",
        "then",
        "there",
        "these",
        "they",
        "this",
        "to",
        "too",
        "us",
        "was",
        "we",
        "were",
        "what",
        "when",
        "which",
        "who",
        "will",
        "with",
        "you",
        "your",
    ]
)


def _word_char(ch: str) -> bool:
    return unicodedata.category(ch)[0] in "LMN"


def words(text: str) -> list[str]:
    """The distinct index words in ``text``, in order of first use."""
    clean = unicodedata.normalize("NFKC", text).casefold()
    found: dict[str, None] = {}
    current: list[str] = []
    for ch in [*clean, " "]:
        if _word_char(ch):
            current.append(ch)
            continue
        if current:
            word = "".join(current)[:MAX_WORD]
            current = []
            if len(word) > 1 and word not in STOP_WORDS:
                found.setdefault(word, None)
                if len(found) >= MAX_WORDS:
                    break
    return list(found)
