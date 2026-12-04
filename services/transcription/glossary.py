import re
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class GlossaryTerm:
    term: str
    variants: Sequence[str]


class Glossary:
    """Approved spellings. Only listed variants are replaced, so no other word can change."""

    def __init__(self, terms: Sequence[GlossaryTerm]) -> None:
        self._terms = [entry.term for entry in terms]
        self._spelling = {key(variant): entry.term for entry in terms for variant in entry.variants}
        # Longest first, so "back end team" wins over "back end".
        variants = sorted(self._spelling, key=len, reverse=True)
        alternatives = "|".join(r"\s+".join(map(re.escape, v.split())) for v in variants)
        self._pattern = re.compile(alternatives, re.IGNORECASE) if variants else None

    @property
    def hotwords(self) -> str | None:
        return " ".join(self._terms) or None

    def normalize(self, text: str) -> str | None:
        """The text with approved spellings, or None if nothing changed."""
        if self._pattern is None:
            return None

        def spell(match: re.Match[str]) -> str:
            before = text[match.start() - 1] if match.start() else " "
            after = text[match.end()] if match.end() < len(text) else " "
            if is_word_part(before) or is_word_part(after):
                return match[0]
            return self._spelling.get(key(match[0]), match[0])

        result = self._pattern.sub(spell, text)
        return result if result != text else None


def key(text: str) -> str:
    return " ".join(text.casefold().split())


def is_word_part(char: str) -> bool:
    """Regex \\w misses combining marks, such as Devanagari vowel signs."""
    return char.isalnum() or char == "_" or unicodedata.category(char).startswith("M")
