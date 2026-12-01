#!/usr/bin/env python3
"""Phase B research-schema validator.

Validates row files (docs/research/rows/<service>.md) and candidate files
(docs/research/candidates/<slug>.md) against the schemas defined in
docs/research/README.md. Evaluation documents
(docs/research/evaluations/<slug>.md) follow the shorter rule set in
_validate_evaluation.

Usage:
  python scripts/validate_research_schema.py <file>
  python scripts/validate_research_schema.py --all [--research-root PATH]

Exit codes:
  0 — all valid.
  1 — one or more validation errors (printed to stdout).
  2 — usage error.
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent

_ROW_SECTIONS = (
    "Missing-pair integrations",
    "Candidate new services",
    "Per-service feature gaps",
)

_CAND_SECTIONS = (
    "Headline",
    "Problem it solves",
    "Stack wiring sketch",
    "Effort",
    "Risks & open questions",
    "Upstream evidence",
)

_ROW_FRONTMATTER_KEYS = {"service", "category", "generated", "generator", "sources_consulted"}
_CAND_FRONTMATTER_KEYS = {
    "slug", "name", "type", "category-fit", "generated", "upstream", "license",
    "referenced-by", "lifecycle",
}

# Where a candidate stands (#1190). `proposed` is the only undecided value;
# every other one needs the `decided` date, and may name what superseded the
# proposal in `superseded-by` (an issue/PR URL or a repository path).
# Closed candidates are no longer candidates: derived indexes drop them, and
# their original proposal sections may sit under a historical heading.
_LIFECYCLES = ("proposed", "planned", "deferred", "rejected", "shipped")
_CLOSED_LIFECYCLES = frozenset({"rejected", "shipped"})

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
# README: row `category`, candidate `category-fit`, row `generator`, kebab-case `slug`.
_CATEGORIES = ("infra", "data", "llm", "media", "agents", "apps")
_ROW_GENERATORS = ("phase-b-subagent", "phase-b-controller", "phase-b-hand-edit")
_CANDIDATE_TYPE = "external-service"
_SLUG_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
_NO_FINDINGS = "_No high-confidence opportunities identified._"
_URL_RE = re.compile(r"https?://\S+")

_WORD_CAP = 800
_CANDIDATE_CAP = 5

_FRONTMATTER_RE = re.compile(r"^---\n(.*?)\n---\n(.*)$", re.DOTALL)


def _parse_frontmatter(text: str) -> tuple[dict, str] | None:
    m = _FRONTMATTER_RE.match(text)
    if not m:
        return None
    try:
        fm = yaml.safe_load(m.group(1)) or {}
    except (yaml.YAMLError, ValueError):  # ValueError: an impossible date
        return None
    if not isinstance(fm, dict):
        return None
    return fm, m.group(2)


def _unfilled(value: object) -> bool:
    """True for a template value the author never replaced, such as `<Display Name>`."""
    if isinstance(value, str):
        text = value.strip()
        return text in ("", "TBD", "TODO") or (text.startswith("<") and text.endswith(">"))
    return False


def _unfilled_errors(path: Path, fm: dict) -> list[str]:
    errors = []
    for key, value in fm.items():
        values = value if isinstance(value, list) else [value]
        if any(_unfilled(item) for item in values):
            errors.append(f"{path}: frontmatter `{key}` is an unfilled template placeholder")
    return errors


def _section_body(body: str, match: re.Match[str]) -> str:
    """The text under a matched heading, up to the next level-one or -two heading."""
    rest = body[match.end():]
    following = re.search(r"(?m)^#{1,2}\s", rest)
    return rest[: following.start()] if following else rest


def _section_match(body: str, title: str, *, nested: bool = False) -> re.Match[str] | None:
    level = "#{2,3}" if nested else "##"
    return re.search(
        rf"^{level}\s+(?:\d+(?:\.\d+)*\.\s+)?{re.escape(title)}\s*$",
        body,
        re.MULTILINE,
    )


def _lifecycle_errors(path: Path, fm: dict) -> list[str]:
    lifecycle = fm.get("lifecycle")
    if lifecycle not in _LIFECYCLES:
        return [f"{path}: frontmatter `lifecycle` must be one of {list(_LIFECYCLES)}"]
    errors: list[str] = []
    decided = fm.get("decided")
    if lifecycle != "proposed" and decided is None:
        errors.append(f"{path}: a {lifecycle} candidate needs `decided: YYYY-MM-DD`")
    elif decided is not None and not _DATE_RE.match(str(decided)):
        errors.append(f"{path}: frontmatter `decided` must be YYYY-MM-DD")
    superseded = fm.get("superseded-by")
    if superseded is not None and not (
        _URL_RE.match(str(superseded)) or _is_repo_file(str(superseded))
    ):
        errors.append(f"{path}: `superseded-by` must be an http(s) URL or an existing repo path")
    return errors


def _is_repo_file(value: str) -> bool:
    """A relative path that exists inside the repository."""
    if not value.strip() or Path(value).is_absolute():
        return False
    target = (REPO_ROOT / value).resolve()
    return target != REPO_ROOT and target.is_relative_to(REPO_ROOT) and target.exists()


def _validate_row(path: Path, text: str) -> list[str]:
    errors: list[str] = []
    parsed = _parse_frontmatter(text)
    if parsed is None:
        errors.append(f"{path}: missing or unparseable frontmatter")
        return errors
    fm, body = parsed

    missing = _ROW_FRONTMATTER_KEYS - set(fm)
    if missing:
        errors.append(f"{path}: frontmatter missing key(s): {sorted(missing)}")
    errors.extend(_unfilled_errors(path, fm))

    if "category" in fm and fm["category"] not in _CATEGORIES:
        errors.append(f"{path}: frontmatter `category` must be one of {list(_CATEGORIES)}")
    if "generator" in fm and fm["generator"] not in _ROW_GENERATORS:
        errors.append(f"{path}: frontmatter `generator` must be one of {list(_ROW_GENERATORS)}")

    if "generated" in fm and not _DATE_RE.match(str(fm.get("generated", ""))):
        errors.append(f"{path}: frontmatter `generated` must be YYYY-MM-DD")

    src = fm.get("sources_consulted")
    if not isinstance(src, list) or len(src) == 0:
        errors.append(f"{path}: frontmatter `sources_consulted` must be a non-empty list")

    last_idx = -1
    # Row sections are canonically numbered (## 1. …, ## 2. …, ## 3. …), so the
    # missing/out-of-order diagnostics report the section number — matching the
    # schema's on-disk form and letting callers find the right heading.
    for number, sec in enumerate(_ROW_SECTIONS, start=1):
        match = _section_match(body, sec)
        if match is None:
            errors.append(f"{path}: missing required section: ## {number}. {sec}")
            continue
        idx = match.start()
        if idx <= last_idx:
            errors.append(f"{path}: section out of order: ## {number}. {sec}")
        last_idx = idx
        if not _section_body(body, match).strip():
            errors.append(f"{path}: empty section ## {number}. {sec}; use the placeholder {_NO_FINDINGS}")

    word_count = len(body.split())
    if word_count > _WORD_CAP:
        errors.append(f"{path}: body exceeds {_WORD_CAP}-word cap ({word_count} words)")

    sec2 = _section_match(body, "Candidate new services")
    sec3 = _section_match(body, "Per-service feature gaps")
    sec2_start = sec2.start() if sec2 else -1
    sec3_start = sec3.start() if sec3 else -1
    if sec2_start != -1 and sec3_start > sec2_start:
        sec2_body = body[sec2_start:sec3_start]
        cand_refs = re.findall(r"\.\./candidates/[\w-]+\.md", sec2_body)
        if len(cand_refs) > _CANDIDATE_CAP:
            errors.append(f"{path}: section 2 has {len(cand_refs)} candidate refs (cap: {_CANDIDATE_CAP})")

    return errors


def _slug_errors(path: Path, fm: dict) -> list[str]:
    if "slug" not in fm:
        return []
    slug = fm["slug"]
    if not isinstance(slug, str) or not _SLUG_RE.match(slug):
        return [f"{path}: frontmatter `slug` must be kebab-case"]
    if path.parent.name == "candidates" and slug != path.stem:
        # The README names candidate files candidates/<slug>.md.
        return [f"{path}: frontmatter `slug` {slug!r} must match the file name {path.stem!r}"]
    return []


def _candidate_field_errors(path: Path, fm: dict) -> list[str]:
    """README rules for candidate frontmatter values: type, category-fit, slug, license."""
    errors: list[str] = _slug_errors(path, fm)
    if "type" in fm and fm["type"] != _CANDIDATE_TYPE:
        errors.append(f"{path}: frontmatter `type` must be `{_CANDIDATE_TYPE}`")
    if "category-fit" in fm and fm["category-fit"] not in _CATEGORIES:
        errors.append(f"{path}: frontmatter `category-fit` must be one of {list(_CATEGORIES)}")
    if "license" in fm and not (isinstance(fm["license"], str) and fm["license"].strip()):
        errors.append(f"{path}: frontmatter `license` must name an SPDX identifier or \"unknown\"")
    return errors


def _validate_candidate(path: Path, text: str) -> list[str]:
    errors: list[str] = []
    parsed = _parse_frontmatter(text)
    if parsed is None:
        errors.append(f"{path}: missing or unparseable frontmatter")
        return errors
    fm, body = parsed

    missing = _CAND_FRONTMATTER_KEYS - set(fm)
    if missing:
        errors.append(f"{path}: frontmatter missing key(s): {sorted(missing)}")
    errors.extend(_unfilled_errors(path, fm))

    errors.extend(_candidate_field_errors(path, fm))

    if "generated" in fm and not _DATE_RE.match(str(fm.get("generated", ""))):
        errors.append(f"{path}: frontmatter `generated` must be YYYY-MM-DD")

    up = str(fm.get("upstream", ""))
    if not _URL_RE.match(up):
        errors.append(f"{path}: frontmatter `upstream` must be an http(s) URL")

    rb = fm.get("referenced-by")
    if not isinstance(rb, list):
        errors.append(f"{path}: frontmatter `referenced-by` must be a list (may be empty)")

    if "lifecycle" in fm:
        errors.extend(_lifecycle_errors(path, fm))
    nested = fm.get("lifecycle") in _CLOSED_LIFECYCLES
    last_idx = -1
    for sec in _CAND_SECTIONS:
        match = _section_match(body, sec, nested=nested)
        if match is None:
            errors.append(f"{path}: missing required section: ## {sec}")
            continue
        idx = match.start()
        if idx <= last_idx:
            errors.append(f"{path}: section out of order: ## {sec}")
        last_idx = idx

    upstream_evidence = _section_match(body, "Upstream evidence", nested=nested)
    ue_start = upstream_evidence.start() if upstream_evidence else -1
    if ue_start != -1:
        # Skip past the heading line itself, then search for the next heading.
        header_end = body.find("\n", ue_start)
        search_from = header_end + 1 if header_end != -1 else ue_start + len("## Upstream evidence")
        ue_end = len(body)
        nxt = re.search(r"(?m)^#+ ", body[search_from:])
        if nxt:
            ue_end = search_from + nxt.start()
        ue_body = body[ue_start:ue_end]
        if not _URL_RE.search(ue_body):
            errors.append(f"{path}: Upstream evidence section must contain at least one URL")

    return errors


# Evaluation documents (docs/research/evaluations/) are not one-pagers. They need
# one level-one title, a Status line near the top, a Question section, a
# Recommendation section, and no template placeholders.
_EVAL_STATUS_RE = re.compile(r"^Status: \S")
_EVAL_QUESTION_RE = re.compile(r"^## (?:\d+(?:\.\d+)*\.\s+)?Question\b", re.MULTILINE)
_EVAL_RECOMMENDATION_RE = re.compile(
    r"^## (?:\d+(?:\.\d+)*\.\s+)?Recommendation\s*$", re.MULTILINE
)
_EVAL_PLACEHOLDER_RE = re.compile(r"\b(?:TBD|TODO|XXX)\b")


def _validate_evaluation(path: Path, text: str) -> list[str]:
    errors: list[str] = []
    lines = text.splitlines()
    if not lines or not lines[0].startswith("# "):
        errors.append(f"{path}: evaluation must open with a level-one title (`# ...`)")
    if not any(_EVAL_STATUS_RE.match(line) for line in lines[:10]):
        errors.append(f"{path}: evaluation needs a `Status:` line in its first ten lines")
    if not _EVAL_QUESTION_RE.search(text):
        errors.append(f"{path}: evaluation needs a `## Question` section")
    if not _EVAL_RECOMMENDATION_RE.search(text):
        errors.append(f"{path}: evaluation needs a `## Recommendation` section")
    for number, line in enumerate(lines, 1):
        match = _EVAL_PLACEHOLDER_RE.search(line)
        if match:
            errors.append(
                f"{path}:{number}: evaluation contains the placeholder `{match.group(0)}`"
            )
    return errors


def _validate_one(path: Path) -> list[str]:
    text = path.read_text(encoding="utf-8")
    if path.parent.name == "rows":
        return _validate_row(path, text)
    if path.parent.name == "candidates":
        return _validate_candidate(path, text)
    if path.parent.name == "evaluations":
        return _validate_evaluation(path, text)
    parsed = _parse_frontmatter(text)
    if parsed and "slug" in parsed[0]:
        return _validate_candidate(path, text)
    return _validate_row(path, text)


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser()
    grp = ap.add_mutually_exclusive_group(required=True)
    grp.add_argument("file", nargs="?", type=Path, help="One row, candidate or evaluation file.")
    grp.add_argument(
        "--all", action="store_true", help="Validate every row, candidate and evaluation file."
    )
    ap.add_argument("--research-root", type=Path, default=REPO_ROOT / "docs" / "research")
    args = ap.parse_args(argv)

    targets: list[Path] = []
    if args.all:
        for sub in ("rows", "candidates", "evaluations"):
            d = args.research_root / sub
            if d.is_dir():
                targets.extend(sorted(p for p in d.glob("*.md") if p.name not in ("README.md", ".gitkeep")))
        if not targets:
            # Empty-glob guard: a missing/renamed research root must fail
            # loudly, not exit 0 having validated nothing.
            print(
                f"error: --all found no row, candidate or evaluation files under {args.research_root}",
                file=sys.stderr,
            )
            return 2
    else:
        if not args.file.exists():
            print(f"error: file not found: {args.file}", file=sys.stderr)
            return 2
        targets = [args.file]

    all_errors: list[str] = []
    for p in targets:
        all_errors.extend(_validate_one(p))

    if all_errors:
        for e in all_errors:
            print(e)
        print(f"\n{len(all_errors)} error(s) across {len(targets)} file(s).")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
