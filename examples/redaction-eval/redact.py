"""Rules-based redaction for the #1214 evaluation, standard library only.

It finds emails, phone numbers and common API-key formats, and replaces each
with its type in angle brackets. It has no name recognizer, so people's names
pass through; measure.py reports that as misses rather than hiding it.
"""
from __future__ import annotations

from collections import Counter
import re

# Checked in this order; a later pattern never matches inside an earlier span.
PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("API_KEY", re.compile(
        r"\b(?:sk-[A-Za-z0-9_-]{16,}|AKIA[0-9A-Z]{16}|gh[pousr]_[A-Za-z0-9]{36}"
        r"|xox[abprs]-[A-Za-z0-9-]{10,})\b"
    )),
    ("EMAIL", re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")),
    ("PHONE", re.compile(
        r"(?<![\w.])(?:\+\d{1,3}[ .-]?)?(?:\(\d{2,4}\)|\d{2,4})(?:[ .-]\d{2,4}){2,3}(?![\w])"
    )),
)


def find_spans(text: str) -> list[tuple[int, int, str]]:
    """Non-overlapping ``(start, end, type)`` spans, sorted by start."""
    spans: list[tuple[int, int, str]] = []
    for kind, pattern in PATTERNS:
        for match in pattern.finditer(text):
            start, end = match.span()
            if not any(start < taken_end and taken_start < end for taken_start, taken_end, _ in spans):
                spans.append((start, end, kind))
    return sorted(spans)


def redact(text: str) -> tuple[str, Counter]:
    """The text with each span replaced by ``<TYPE>``, and a count per type."""
    counts: Counter = Counter()
    pieces, cursor = [], 0
    for start, end, kind in find_spans(text):
        pieces += [text[cursor:start], f"<{kind}>"]
        counts[kind] += 1
        cursor = end
    pieces.append(text[cursor:])
    return "".join(pieces), counts
