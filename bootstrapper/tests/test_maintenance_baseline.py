from __future__ import annotations

import ast
from copy import deepcopy
from datetime import date, timedelta
import json
import subprocess
import sys
from pathlib import Path

import pytest
from radon.complexity import cc_rank, cc_visit
from radon.raw import analyze


ROOT = Path(__file__).resolve().parents[2]
EXPECTED_BASELINE_SNAPSHOT = {
    "radon_grade_c_or_worse": 427,
    "radon_grade_e_or_worse": 23,
    "functions_over_60_physical_lines": 252,
    "functions_over_100_physical_lines": 85,
    "functions_over_4_parameters": 156,
    "modules_over_600_logical_lines": 21,
    # #1220 adds five optional recipe assets, one behavioral test and one guide.
    # #1381 adds two Airflow init helpers and one start.py key-file test.
    # All code ceilings stay fixed.
    # #2038 attributes six files from #601, #1486 and #1905 and two split test modules.
    # #2107 attributes five files from #1888, #1905 and #2107 (#2104, #2102, #2114, #2121).
    # #2108 attributes the static stage 2 pin test.
    # #2111 attributes the Speaches pin-cache script and its test.
    # #2111 (license gate) attributes the speech weight catalogue.
    # #2108 (ComfyUI Python 3.11) attributes the audited 3.11 lock.
    # #2108 (residual venvs) attributes the four audited AI-Dock venv locks.
    # #2148 (speech gate) attributes the twenty-two speech-gate additions.
    # #2107 audit repair pass attributes the new test and helper modules (see refresh_notes_2026_11_26_audit_repairs).
    # #1825 attributes the GoTrue legacy tracker copy and its migration list (see refresh_notes_2026_11_27_gotrue_tracker).
    # Startup stop (incident 2026-11-28) attributes two additions (see refresh_notes_2026_11_28_startup_stop).
    # #1383 attributes the consumer-cap contract test module (see refresh_notes_2026_11_30_media_cap_scope).
    # #1061 attributes the orchestration-backends research document (see refresh_notes_2026_11_30_issue_1061).
    # #1065 attributes the run-provenance research document (see refresh_notes_2026_11_30_issue_1065).
    # #1214 attributes the cloud-egress redaction research document (see refresh_notes_2026_11_30_issue_1214).
    # #1222 attributes the MCP Apps research document (see refresh_notes_2026_11_30_issue_1222).
    # #1223 attributes the A2A handoff research document (see refresh_notes_2026_11_30_issue_1223).
    # #2211 attributes three new mixin modules (see refresh_notes_2026_12_02_issue_2211).
    # #2336 attributes the orjson interim-exception test module (see refresh_notes_2026_12_13_issue_2336).
    # #682 attributes the consumer LiteLLM key mixin and its test module (see refresh_notes_2026_12_04_issue_682).
    # #937 attributes the Unsloth desk evaluation (see refresh_notes_2026_12_04_issue_937).
    # #1040 attributes the TTL-free lease module (see refresh_notes_2026_12_issue_1040).
    # #1062 attributes the federation contract, its fixtures and its test (see refresh_notes_2026_12_14_issue_1062).
    # #1199 attributes the wizard draft module and its tests (see refresh_notes_2026_12_14_issue_1199).
    # #1223 attributes the A2A handoff example (see refresh_notes_2026_12_15_issue_1223).
    # #1033 attributes the storage restore script and its test module (see refresh_notes_2026_12_14_issue_1033).
    # #2411 attributes the reviewed-platform drift test module (see refresh_notes_2026_12_20_issue_2411).
    # #1407 attributes the direct-port CORS test module (see refresh_notes_2026_12_23_issue_1407).
    # #2280 attributes the TrueForge failed-mint test module (see refresh_notes_2026_12_23_issue_2280).
    # #1377 attributes OpenClaw's LiteLLM key script (see refresh_notes_2026_12_23_issue_1377).
    # #2287 attributes the live RAG record eviction and reaper tests (see refresh_notes_2026_12_23_issue_2287).
    # #1380 attributes the n8n owner hash script and its test module (see refresh_notes_2026_12_23_issue_1380).
    # #2254 attributes the consumer webhook probe module (see refresh_notes_2026_12_23_issue_2254).
    # #2274 attributes the real-wget resume test module (see refresh_notes_2026_12_23_issue_2274).
    # #2437 attributes the local-model price rules and their tests (see refresh_notes_2026_12_24_issue_2437).
    # #1372 attributes the Open WebUI image seed script and its tests (see refresh_notes_2026_12_24_issue_1372).
    # #1177 attributes the shared list of local images (see refresh_notes_2026_12_24_issue_1177).
    # #2111 attributes the GPU image CA test module (see refresh_notes_2026_12_24_issue_2111).
    # #1371 attributes the public-address test module (see refresh_notes_2026_12_24_issue_1371).
    # #2164 attributes the gateway_routes parser and its tests (see refresh_notes_2026_12_24_issue_2164).
    # #1211 attributes the local-llm-attach family, its doctor check and tests (see refresh_notes_2026_12_24_issue_1211).
    # #1043 attributes the shared post-up steps and their tests (see refresh_notes_2026_12_24_issue_1043).
    # #2291 attributes the launch event sink and its tests (see refresh_notes_2026_12_24_issue_2291).
    # #1035 attributes the bind-exposure check and its tests (see refresh_notes_2026_12_24_issue_1035).
    # #2285 attributes the prod-profile runbook (see refresh_notes_2026_12_24_issue_2285).
    # #2286 attributes the port authentication data and its test (see refresh_notes_2026_12_24_issue_2286).
    # #2292 attributes app_factory.py and its lifecycle test, and lowers radon_grade_c_or_worse by one (see refresh_notes_2026_12_26_issue_2292).
    "tracked_files": 1870,
    "v0.1.0_tracked_files": 667,
}
EXPECTED_EXTENDED_PYTHON_SNAPSHOT = {
    "radon_grade_c_or_worse": 62,
    "radon_grade_e_or_worse": 3,
    "functions_over_60_physical_lines": 30,
    "functions_over_100_physical_lines": 9,
    "functions_over_4_parameters": 40,
    "modules_over_600_logical_lines": 1,
}
_COMPLEXITY_METRICS = (
    "radon_grade_c_or_worse",
    "functions_over_60_physical_lines",
    "functions_over_100_physical_lines",
    "radon_grade_e_or_worse",
    "functions_over_4_parameters",
    "modules_over_600_logical_lines",
)


def _baseline_python_files() -> list[Path]:
    files = [
        *ROOT.joinpath("bootstrapper").rglob("*.py"),
        *ROOT.joinpath("services/backend/app/app").rglob("*.py"),
    ]
    # Filter the REPO-RELATIVE path. ROOT is absolute, so filtering path.parts
    # tests the whole filesystem prefix: a checkout under any dot-directory --
    # including .claude/worktrees/<name>, the worktree location this repo
    # documents -- matches on every file and empties the list, leaving every
    # ceiling assertion below to pass against zero files. _extended_python_files
    # already filters relatively; match it.
    return [
        path
        for path in files
        if not any(
            part.startswith(".") for part in path.relative_to(ROOT).parts
        )
    ]


def _extended_python_files() -> list[Path]:
    """Cover every other tracked Python surface without raising core ceilings.

    Untracked, non-ignored files count too, as in the tracked-file count, so
    a new module is measured before it is staged rather than after.
    """
    tracked = subprocess.run(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard", "--", "*.py"],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.splitlines()
    core = {path.resolve() for path in _baseline_python_files()}
    return [
        ROOT / relative
        for relative in tracked
        if (ROOT / relative).resolve() not in core
        and not any(part.startswith(".") for part in Path(relative).parts)
    ]


def _all_maintained_python_files() -> list[Path]:
    return [*_baseline_python_files(), *_extended_python_files()]


def _function_nodes(
    source: str, path: Path
) -> list[ast.FunctionDef | ast.AsyncFunctionDef]:
    tree = ast.parse(source, filename=str(path))
    return [
        node
        for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    ]


def _parameter_count(node: ast.FunctionDef | ast.AsyncFunctionDef) -> int:
    return (
        len(node.args.posonlyargs)
        + len(node.args.args)
        + len(node.args.kwonlyargs)
        + (node.args.vararg is not None)
        + (node.args.kwarg is not None)
    )


def _file_complexity_counts(source: str, path: Path) -> tuple[int, int, int, int, int, int]:
    """Return all symbol and module counts owned by the maintenance ledger."""
    # Radon class blocks aggregate their methods and would double-count the
    # symbol-level baseline; functions and methods are the owned units.
    blocks = [block for block in cc_visit(source) if block.letter != "C"]
    c_or_worse = sum(block.complexity >= 11 for block in blocks)
    # E-grade was asserted only against the ledger, never recomputed, so a
    # regression into the E band could not be detected at all.
    e_or_worse = sum(cc_rank(block.complexity) in ("E", "F") for block in blocks)
    function_nodes = _function_nodes(source, path)
    lengths = [
        node.end_lineno - node.lineno + 1
        for node in function_nodes
        if node.end_lineno is not None
    ]
    return (
        c_or_worse,
        sum(length > 60 for length in lengths),
        sum(length > 100 for length in lengths),
        e_or_worse,
        sum(_parameter_count(node) > 4 for node in function_nodes),
        int(analyze(source).lloc > 600),
    )


def _current_complexity_counts() -> tuple[int, int, int, int, int, int, int]:
    totals = [0, 0, 0, 0, 0, 0]
    for path in _baseline_python_files():
        counts = _file_complexity_counts(path.read_text(encoding="utf-8"), path)
        totals = [a + b for a, b in zip(totals, counts)]
    # Include untracked, non-ignored additions so a dirty maintenance worktree
    # cannot appear below the ceiling only to exceed it after the next commit.
    worktree_files = int(
        subprocess.run(
            ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
            cwd=ROOT,
            check=True,
            capture_output=True,
        ).stdout.count(b"\0")
    )
    return (*totals, worktree_files)


def _complexity_counts(paths: list[Path]) -> tuple[int, int, int, int, int, int]:
    totals = [0, 0, 0, 0, 0, 0]
    for path in paths:
        counts = _file_complexity_counts(path.read_text(encoding="utf-8"), path)
        totals = [current + count for current, count in zip(totals, counts)]
    return tuple(totals)


def _complexity_ledger() -> dict:
    baseline = json.loads((ROOT / ".maintenance.json").read_text(encoding="utf-8"))
    return baseline["complexity"]


def _e_or_worse_symbols(paths: list[Path]) -> set[tuple[str, str, int]]:
    symbols: set[tuple[str, str, int]] = set()
    for path in paths:
        for block in cc_visit(path.read_text(encoding="utf-8")):
            if block.letter != "C" and cc_rank(block.complexity) in ("E", "F"):
                symbols.add(
                    (path.relative_to(ROOT).as_posix(), block.fullname, block.complexity)
                )
    return symbols


def _reviewed_e_or_worse_symbols(complexity: dict) -> set[tuple[str, str, int]]:
    reviewed: set[tuple[str, str, int]] = set()
    for item in complexity["accepted_e_or_worse_symbols"]:
        assert item["rationale"].strip()
        path = ROOT / item["path"]
        assert path.is_file()
        _assert_complexity_signal(item, path.read_text(encoding="utf-8"), path)
        identity = (item["path"], item["symbol"], item["cyclomatic_complexity"])
        assert identity not in reviewed, f"duplicate E/F disposition: {identity}"
        reviewed.add(identity)
    return reviewed


def _assert_e_or_worse_symbols_reviewed(complexity: dict) -> None:
    current = _e_or_worse_symbols(_all_maintained_python_files())
    assert current == _reviewed_e_or_worse_symbols(complexity)


def _assert_complexity_signal(item: dict, source: str, path: Path) -> None:
    matches = [
        block
        for block in cc_visit(source)
        if block.letter != "C" and block.fullname == item["symbol"]
    ]
    assert len(matches) == 1, f"cannot uniquely resolve {item['symbol']} in {path}"
    assert matches[0].complexity == item["cyclomatic_complexity"]


def _assert_length_signal(item: dict, source: str, path: Path) -> None:
    matches = [
        node
        for node in _function_nodes(source, path)
        if node.name == item["symbol"]
    ]
    assert len(matches) == 1, f"cannot uniquely resolve {item['symbol']} in {path}"
    assert matches[0].end_lineno is not None
    assert (
        matches[0].end_lineno - matches[0].lineno + 1
        == item["function_effective_lines"]
    )


def _assert_accepted_signal_grounded(item: dict) -> None:
    path = ROOT / item["path"]
    assert item["rationale"].strip()
    assert path.is_file()
    source = path.read_text(encoding="utf-8")
    if "cyclomatic_complexity" in item:
        _assert_complexity_signal(item, source, path)
    else:
        assert "function_effective_lines" in item, (
            f"accepted signal has no supported metric: {item}"
        )
        _assert_length_signal(item, source, path)


def _assert_complexity_baseline_owned(
    complexity: dict, *, today: date | None = None
) -> None:
    # A today-valued default binds once at import, so a suite running across UTC
    # midnight compares a stale "today" with fixtures built from the current one
    # and the expiry boundary stops rejecting.
    if today is None:
        today = date.today()
    assert complexity["owner"] == "Atlas maintainers"
    assert date.fromisoformat(complexity["review_by"]) >= today
    regression_policy = complexity["regression_policy"]
    assert "Do not increase" in regression_policy
    assert "reviewed commit-range attribution" in regression_policy
    assert "every new Radon E/F symbol" in regression_policy
    assert complexity["baseline_snapshot"] == EXPECTED_BASELINE_SNAPSHOT
    assert (
        complexity["extended_python_baseline_snapshot"]
        == EXPECTED_EXTENDED_PYTHON_SNAPSHOT
    )


def _assert_counts_bounded(counts: tuple[int, ...], allowed: dict) -> None:
    for count, metric in zip(counts, _COMPLEXITY_METRICS):
        assert count <= allowed[metric], f"{metric}: {count} > {allowed[metric]}"


def test_complexity_baseline_is_owned_and_reviewed() -> None:
    _assert_complexity_baseline_owned(_complexity_ledger())


def test_every_maintenance_ceiling_is_immutable_without_review() -> None:
    original = _complexity_ledger()
    for key in EXPECTED_BASELINE_SNAPSHOT:
        mutated = deepcopy(original)
        mutated["baseline_snapshot"][key] += 1
        with pytest.raises(AssertionError):
            _assert_complexity_baseline_owned(mutated)
    for key in EXPECTED_EXTENDED_PYTHON_SNAPSHOT:
        mutated = deepcopy(original)
        mutated["extended_python_baseline_snapshot"][key] += 1
        with pytest.raises(AssertionError):
            _assert_complexity_baseline_owned(mutated)


def test_expired_maintenance_review_deadline_fails() -> None:
    mutated = deepcopy(_complexity_ledger())
    today = date.today()
    mutated["review_by"] = (today - timedelta(days=1)).isoformat()
    with pytest.raises(AssertionError):
        _assert_complexity_baseline_owned(mutated, today=today)


def test_file_line_caps_hold() -> None:
    """The split files may not grow past the caps recorded at the post-split size (#2211)."""
    caps = json.loads((ROOT / ".maintenance.json").read_text(encoding="utf-8"))["complexity"]["file_line_caps"]
    for relative, cap in caps.items():
        lines = len((ROOT / relative).read_text(encoding="utf-8").splitlines())
        assert lines <= cap, f"{relative}: {lines} lines > cap {cap}"


def test_complexity_baseline_is_recomputed_and_regression_bounded() -> None:
    complexity = _complexity_ledger()
    current = _current_complexity_counts()
    allowed = complexity["baseline_snapshot"]
    _assert_counts_bounded(current[:6], allowed)
    assert current[6] <= allowed["tracked_files"]

    extended = _complexity_counts(_extended_python_files())
    extended_allowed = complexity["extended_python_baseline_snapshot"]
    _assert_counts_bounded(extended, extended_allowed)


def test_extended_python_scope_covers_non_core_repository_code() -> None:
    relative = {path.relative_to(ROOT).as_posix() for path in _extended_python_files()}
    assert "scripts/container_security.py" in relative
    assert "services/asset-baker/app/asset_baker/api.py" in relative
    assert "services/parakeet/provider/gpu/transcribe.py" in relative
    assert not {path.resolve() for path in _baseline_python_files()} & {
        path.resolve() for path in _extended_python_files()
    }


def test_complexity_dispositions_are_grounded() -> None:
    complexity = _complexity_ledger()
    assert len(complexity["accepted_signal_groups"]) >= 3
    for item in complexity["accepted_signals"]:
        _assert_accepted_signal_grounded(item)


def test_every_e_or_worse_symbol_is_individually_reviewed() -> None:
    _assert_e_or_worse_symbols_reviewed(_complexity_ledger())


def test_equal_size_e_or_worse_identity_swap_is_rejected() -> None:
    mutated = deepcopy(_complexity_ledger())
    removed = mutated["accepted_e_or_worse_symbols"].pop()
    mutated["accepted_e_or_worse_symbols"].append(
        {
            **removed,
            "symbol": "unreviewed_replacement_with_same_aggregate_count",
        }
    )
    with pytest.raises(AssertionError):
        _assert_e_or_worse_symbols_reviewed(mutated)


def test_confirmed_dead_private_helpers_remain_removed() -> None:
    wizard = (
        ROOT
        / "bootstrapper"
        / "ui"
        / "textual"
        / "screens"
        / "wizard_screen.py"
    ).read_text(encoding="utf-8")
    validator = (
        ROOT / "bootstrapper" / "services" / "source_validator.py"
    ).read_text(encoding="utf-8")

    assert "def _run_command(" not in wizard
    assert "def suggest_valid_source(" not in validator
    assert "def prune_system(" not in (
        ROOT / "bootstrapper" / "core" / "docker_manager.py"
    ).read_text(encoding="utf-8")
def test_baseline_file_discovery_ignores_the_checkout_prefix(
    tmp_path, monkeypatch,
) -> None:
    """Discovery must filter the repo-relative path, not the absolute one.

    This repository documents .claude/worktrees/<name> as the worktree
    location. Filtering the absolute path matches ".claude" on every file, so
    the discovery returns nothing and every ceiling assertion in this module
    passes against zero files -- the gate reports green while measuring
    nothing.
    """
    checkout = tmp_path / ".claude" / "worktrees" / "probe"
    (checkout / "bootstrapper").mkdir(parents=True)
    (checkout / "bootstrapper" / "module.py").write_text("x = 1\n")
    app = checkout / "services/backend/app/app"
    app.mkdir(parents=True)
    (app / "main.py").write_text("y = 2\n")
    # A genuinely hidden directory inside the repo must still be excluded.
    (checkout / "bootstrapper" / ".venv").mkdir()
    (checkout / "bootstrapper" / ".venv" / "vendored.py").write_text("z = 3\n")

    monkeypatch.setattr(sys.modules[__name__], "ROOT", checkout)

    found = {path.name for path in _baseline_python_files()}

    assert found == {"module.py", "main.py"}
