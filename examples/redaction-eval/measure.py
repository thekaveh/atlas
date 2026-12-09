"""Measure a redaction engine on the versioned synthetic fixture (#1214).

    python examples/redaction-eval/measure.py --engine rules
    uv run --no-project --with presidio-analyzer --with presidio-anonymizer \\
        python examples/redaction-eval/measure.py --engine presidio

A detection is correct when it overlaps an expected span of the same type. It
prints found, false positives and misses per type. Presidio's entity names are
mapped onto the fixture's types; its other entities count under ``OTHER``.
"""
from __future__ import annotations

import argparse
from collections import Counter
import json
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
FIXTURE = HERE / "fixtures" / "v1.json"
PRESIDIO_TYPES = {"EMAIL_ADDRESS": "EMAIL", "PHONE_NUMBER": "PHONE", "PERSON": "PERSON"}


def rules_engine():
    sys.path.insert(0, str(HERE))
    import redact

    return lambda text: [(start, end, kind) for start, end, kind in redact.find_spans(text)]


def presidio_engine():
    from presidio_analyzer import AnalyzerEngine

    analyzer = AnalyzerEngine()
    return lambda text: [
        (result.start, result.end, PRESIDIO_TYPES.get(result.entity_type, "OTHER"))
        for result in analyzer.analyze(text=text, language="en")
    ]


def expected_spans(item: dict) -> list[tuple[int, int, str]]:
    spans = []
    for span in item["spans"]:
        start = item["text"].index(span["value"])
        spans.append((start, start + len(span["value"]), span["type"]))
    return spans


def _overlaps(span: tuple[int, int, str], others: list[tuple[int, int, str]]) -> bool:
    start, end, kind = span
    return any(k == kind and s < end and start < e for s, e, k in others)


def score(items: list[dict], detect) -> dict[str, Counter]:
    """Per type: ``found`` expected spans, ``false_positive`` and ``miss`` counts."""
    table: dict[str, Counter] = {}
    for item in items:
        expected, detected = expected_spans(item), detect(item["text"])
        for span in expected:
            table.setdefault(span[2], Counter())["found" if _overlaps(span, detected) else "miss"] += 1
        for span in detected:
            if not _overlaps(span, expected):
                table.setdefault(span[2], Counter())["false_positive"] += 1
    return table


def render(table: dict[str, Counter], engine: str) -> str:
    lines = [f"engine: {engine}", "type      expected  found  false_positive  miss"]
    for kind in sorted(table):
        row = table[kind]
        expected = row["found"] + row["miss"]
        lines.append(f"{kind:<9} {expected:>8}  {row['found']:>5}  {row['false_positive']:>14}  {row['miss']:>4}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--engine", choices=("rules", "presidio"), default="rules")
    parser.add_argument("--fixture", type=Path, default=FIXTURE)
    args = parser.parse_args(argv)
    items = json.loads(args.fixture.read_text(encoding="utf-8"))["items"]
    detect = rules_engine() if args.engine == "rules" else presidio_engine()
    print(render(score(items, detect), args.engine))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
