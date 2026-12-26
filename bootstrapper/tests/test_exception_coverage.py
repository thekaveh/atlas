"""The weekly container-security workflow.

Its exception-coverage report attributes suppressed findings to rows (#1289), and
its local-image job reports every image that has findings (#1177).
"""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
import json
import os
import re
import subprocess

import pytest
import yaml

from scripts import exception_coverage as coverage

ROOT = Path(__file__).resolve().parents[2]
WEEKLY_WORKFLOW = ROOT / ".github/workflows/container-security.yml"
LOCAL_BUILD_CONTEXTS = ROOT / ".github/local-build-contexts.txt"


def _rows() -> tuple[coverage.Row, ...]:
    return (
        coverage.Row(0, "CVE-1", ("pkg:apk/alpine/libssl3@3.5.7-r0?arch=x86_64",), ()),
        coverage.Row(1, "CVE-1", (), ("opt/app/*.jar",)),
        coverage.Row(2, "CVE-2", (), ()),
        coverage.Row(3, "CVE-3", (), ()),
    )


def _finding(vid: str, purl: str = "", path: str = "", target: str = "img") -> dict:
    return {
        "Target": target,
        "ExperimentalModifiedFindings": [{
            "Type": "vulnerability", "Status": "ignored", "Source": ".trivyignore.yaml",
            "Finding": {
                "VulnerabilityID": vid, "PkgPath": path or None,
                "PkgIdentifier": {"PURL": purl},
            },
        }],
    }


def test_purl_rows_match_on_base_and_a_subset_of_qualifiers() -> None:
    row = "pkg:apk/alpine/libssl3@3.5.7-r0?arch=x86_64"
    assert coverage.purl_matches(row, row + "&distro=3.24.1")
    assert not coverage.purl_matches(row, "pkg:apk/alpine/libssl3@3.5.7-r0?arch=aarch64")
    assert not coverage.purl_matches(row, "pkg:apk/alpine/libssl3@3.5.8-r0?arch=x86_64")


def test_findings_are_attributed_to_the_rows_trivy_would_match() -> None:
    report = {"Results": [
        _finding("CVE-1", purl="pkg:apk/alpine/libssl3@3.5.7-r0?arch=x86_64&distro=3.24.1"),
        _finding("CVE-1", path="opt/app/lib.jar"),
        _finding("CVE-2", purl="pkg:golang/stdlib@v1.24.6"),
        _finding("CVE-9", purl="pkg:npm/x@1"),
    ]}

    used, unexplained = coverage.attribute(report, _rows())

    assert used == {0, 1, 2}
    assert unexplained == {"CVE-9:pkg:npm/x@1"}


def test_summary_names_each_rows_images_and_flags_unused_rows() -> None:
    lines = [
        "2026-10-01T00:00:00Z COVERAGE\tsvc/a\tlinux/amd64\t0,2\t-",
        "COVERAGE\tsvc/b\tlinux/arm64\t2\t-",
        "COVERAGE\tsvc/c\tlinux/amd64\tSCAN-FAILED\t-",
        "unrelated log line",
    ]
    report = coverage.summarize(
        (line[line.find(coverage.MARKER):] for line in lines if coverage.MARKER in line),
        _rows(),
    ).splitlines()

    assert report[0] == "scanned 2 image-platforms; 1 failed"
    assert "FAILED svc/c [linux/amd64]" in report
    assert "ROW 2\tCVE-2\t2\tsvc/a [linux/amd64]; svc/b [linux/arm64]" in report
    assert "ROW 1\tCVE-1\tUNUSED\t" in report


def test_the_committed_ignorefile_loads_as_rows() -> None:
    rows = coverage.load_rows(ROOT / ".trivyignore.yaml")
    assert rows and [row.index for row in rows] == list(range(len(rows)))


def test_coverage_dispatch_replaces_gating_with_reporting() -> None:
    workflow = (ROOT / ".github/workflows/container-security.yml").read_text()
    assert "coverage:\n        description:" in workflow
    assert "if: ${{ !inputs.coverage }}" in workflow
    assert "python -m scripts.exception_coverage --shard" in workflow
    assert "--local-image \"$image_tag\"" in workflow


def test_open_findings_list_only_unsuppressed_high_and_critical() -> None:
    report = {"Results": [
        {
            "Target": "img",
            "Vulnerabilities": [
                {"VulnerabilityID": "CVE-1", "Severity": "HIGH", "PkgName": "jackson-databind",
                 "InstalledVersion": "2.21.2", "FixedVersion": "2.21.7",
                 "PkgPath": "opt/spark/jars/jackson-databind-2.21.2.jar"},
                {"VulnerabilityID": "CVE-2", "Severity": "MEDIUM", "PkgName": "x",
                 "InstalledVersion": "1"},
            ],
        },
        _finding("CVE-3", purl="pkg:npm/y@1"),
    ]}

    assert coverage.open_findings(report, "services/spark/build", "linux/amd64") == [
        "FINDING\tservices/spark/build\tlinux/amd64\tCVE-1\tjackson-databind\t2.21.2\t2.21.7"
        "\topt/spark/jars/jackson-databind-2.21.2.jar",
    ]


def test_finding_lines_do_not_disturb_the_row_summary() -> None:
    lines = [
        "COVERAGE\tsvc/a\tlinux/amd64\t2\t-",
        "FINDING\tsvc/a\tlinux/amd64\tCVE-9\tpkg\t1\t2\tsome/path",
    ]
    report = coverage.summarize(lines, _rows()).splitlines()

    assert report[0] == "scanned 1 image-platforms; 0 failed"
    assert "ROW 2\tCVE-2\t1\tsvc/a [linux/amd64]" in report

def _selected_policy_cli_probe(monkeypatch, tmp_path, ignore_form, mode):
    root = tmp_path / "repository"
    caller = tmp_path / "caller"
    root.mkdir()
    caller.mkdir()
    policy = "vulnerabilities:\n  - id: CVE-SELECTED\n  - id: CVE-UNUSED\n"
    default = root / ".trivyignore.yaml"
    default.write_text(policy.replace("CVE-SELECTED", "CVE-DEFAULT"))
    custom = caller / "custom policy.yaml"
    custom.write_text(policy)
    selected = default if ignore_form == "default" else custom
    state = SimpleNamespace(root=root, selected=selected, calls=[], failures=0)
    monkeypatch.setattr(coverage, "ROOT", root)
    monkeypatch.chdir(caller)
    monkeypatch.setattr(coverage, "load_image_scans", lambda _path: [
        SimpleNamespace(image="controlled-image:1", platform="linux/arm64"),
        SimpleNamespace(image="unselected-image:1", platform="linux/amd64"),
    ])

    def run(command, **kwargs):
        state.calls.append(command)
        supplied = command[command.index("--ignorefile") + 1]
        actual = Path(supplied)
        if not actual.is_absolute():
            actual = kwargs["cwd"] / actual
        assert actual.resolve() == selected.resolve(), "scanner selected a different policy"
        assert kwargs["cwd"] == root
        if len(state.calls) <= state.failures:
            return SimpleNamespace(returncode=1, stderr="controlled scan refusal")
        result = _finding("CVE-DEFAULT" if ignore_form == "default" else "CVE-SELECTED")
        result["ExperimentalModifiedFindings"][0]["Source"] = Path(supplied).as_posix()
        foreign = _finding("CVE-FOREIGN")
        foreign["ExperimentalModifiedFindings"][0]["Source"] = (
            caller / "other" / selected.name
        ).as_posix()
        result["ExperimentalModifiedFindings"] += foreign["ExperimentalModifiedFindings"]
        if ignore_form != "default":
            result["ExperimentalModifiedFindings"] += _finding("CVE-FOREIGN")["ExperimentalModifiedFindings"]
        result["Vulnerabilities"] = [
            {"VulnerabilityID": "CVE-OPEN", "Severity": "HIGH", "PkgName": "demo",
             "InstalledVersion": "1", "FixedVersion": "2"},
            {"VulnerabilityID": "CVE-MEDIUM", "Severity": "MEDIUM"},
        ]
        report = Path(command[command.index("--output") + 1])
        report.write_text(json.dumps({"Results": [result]}))
        return SimpleNamespace(returncode=0, stderr="")

    monkeypatch.setattr(coverage, "subprocess", SimpleNamespace(run=run))
    args = ["--local-image", "controlled-image:1", "--label", "controlled"] if mode == "local" else [
        "--shard", "0", "--shards", "2",
    ]
    args += ["--platform", "linux/arm64"]
    if ignore_form != "default":
        args += ["--ignorefile", str(custom) if ignore_form == "absolute" else custom.name]
    return args, state


@pytest.mark.parametrize("case", [
    (policy, mode, failures)
    for policy in ("default", "absolute", "relative")
    for mode in ("local", "shard")
    for failures in (0, 2, 3)
])
def test_selected_policy_cli_uses_one_policy_through_scan_and_report(monkeypatch, tmp_path, capsys, case):
    policy, mode, failures = case
    args, state = _selected_policy_cli_probe(monkeypatch, tmp_path, policy, mode)
    state.failures = failures
    if failures == 2:
        args += ["--ignore-unfixed"]

    assert coverage.main(args) == 0

    captured = capsys.readouterr()
    label = "controlled" if mode == "local" else "controlled-image:1"
    expected = f"COVERAGE\t{label}\tlinux/arm64\t"
    if failures == 3:
        assert captured.out.splitlines() == [
            expected + "SCAN-FAILED\t-", "== COVERAGE summary (1 scans) ==",
            expected + "SCAN-FAILED\t-",
        ]
    else:
        finding = f"FINDING\t{label}\tlinux/arm64\tCVE-OPEN\tdemo\t1\t2\timg"
        hidden = f"SUPPRESSED\t{label}\tlinux/arm64\t0\t- @ img"
        assert captured.out.splitlines() == [
            expected + "0\t-", hidden, finding, "== COVERAGE summary (3 scans) ==",
            expected + "0\t-", hidden, finding,
        ]
    assert len(state.calls) == min(failures + 1, 3)
    assert captured.err.count("controlled scan refusal") == failures
    _assert_policy_scan_commands(state, mode, failures)


def _assert_policy_scan_commands(state, mode, failures):
    for command in state.calls:
        assert command[command.index("--image-src") + 1] == ("docker" if mode == "local" else "remote")
        assert ("--platform" in command) == (mode == "shard")
        if mode == "shard":
            assert command[command.index("--platform") + 1] == "linux/arm64"
        assert ("--ignore-unfixed" in command) == (failures == 2)


def test_selected_policy_summary_reads_custom_rows_without_scanning(monkeypatch, tmp_path, capsys):
    args, state = _selected_policy_cli_probe(monkeypatch, tmp_path, "relative", "local")
    log = tmp_path / "scan.log"
    log.write_text("timestamp COVERAGE\tcontrolled\tlinux/arm64\t0\t-\n")

    assert coverage.main(["--ignorefile", state.selected.name, "--summarize", str(log)]) == 0

    assert capsys.readouterr().out.splitlines() == [
        "scanned 1 image-platforms; 0 failed",
        "ROW 0\tCVE-SELECTED\t1\tcontrolled [linux/arm64]",
        "ROW 1\tCVE-UNUSED\tUNUSED\t",
    ]
    assert state.calls == []


def test_a_shard_outside_the_shard_count_is_an_argument_error(capsys):
    """--shard >= --shards selects no image; it must fail rather than exit 0 (E1-06)."""
    for argv in (["--shard", "2", "--shards", "2"], ["--shard", "0", "--shards", "0"],
                 ["--shard=-1", "--shards", "2"]):
        with pytest.raises(SystemExit) as exc:
            coverage.main(argv)
        assert exc.value.code == 2, argv
    assert "--shard must be in [0, --shards)" in capsys.readouterr().err


def test_suppressed_locations_name_each_rows_purl_and_path() -> None:
    rows = (coverage.Row(0, "CVE-9", (), ()),)
    report = {"Results": [_finding("CVE-9", purl="pkg:npm/x@1")]}

    assert coverage.suppressed_locations(report, rows) == {0: {"pkg:npm/x@1 @ img"}}


def test_summary_adds_locations_and_keeps_the_row_lines() -> None:
    lines = [
        "COVERAGE\tsvc/a\tlinux/amd64\t0,2\t-",
        "SUPPRESSED\tsvc/a\tlinux/amd64\t0\tpkg:apk/alpine/libssl3@3.5.7-r0 @ img",
        "COVERAGE\tsvc/b\tlinux/arm64\t2\t-",
    ]
    report = coverage.summarize(lines, _rows()).splitlines()

    assert "ROW 2\tCVE-2\t2\tsvc/a [linux/amd64]; svc/b [linux/arm64]" in report
    assert "ROW 1\tCVE-1\tUNUSED\t" in report
    assert report[-1] == "LOCATIONS\t0\tCVE-1\tsvc/a [linux/amd64]\tpkg:apk/alpine/libssl3@3.5.7-r0 @ img"


def test_time_prefixed_suppressed_lines_reach_the_summary(tmp_path, capsys) -> None:
    rows_file = tmp_path / "rows.yaml"
    rows_file.write_text("vulnerabilities:\n  - id: CVE-9\n", encoding="utf-8")
    log = tmp_path / "scan.log"
    log.write_text(
        "2026-12-08T00:00:00Z COVERAGE\tdemo\tlinux/amd64\t0\t-\n"
        "2026-12-08T00:00:01Z SUPPRESSED\tdemo\tlinux/amd64\t0\tpkg:npm/x@1 @ img\n",
        encoding="utf-8",
    )

    assert coverage.main(["--summarize", str(log), "--ignorefile", str(rows_file)]) == 0

    assert "LOCATIONS\t0\tCVE-9\tdemo [linux/amd64]\tpkg:npm/x@1 @ img" in capsys.readouterr().out.splitlines()


def test_local_build_contexts_file_holds_one_unique_spec_per_line() -> None:
    text = LOCAL_BUILD_CONTEXTS.read_text(encoding="utf-8")
    specs = text.splitlines()

    # `mapfile` turns a blank or comment line into a build spec.
    assert text.endswith("\n")
    assert specs
    assert [spec for spec in specs if not re.fullmatch(r"services/[^|\s]+\|[^|\s]+(\|[A-Z_]+=[^|\s]+)?", spec)] == []
    assert len(set(specs)) == len(specs)


_NEEDS_BASH_4 = pytest.mark.skipif(
    subprocess.run(["bash", "-c", "type mapfile"], capture_output=True).returncode != 0,
    reason="the workflow needs bash 4 or later",
)


def _run_scheduled_build_step(tmp_path: Path, trivy_status: int) -> tuple[int, str, list[str]]:
    """Run the weekly build-and-scan step with stubbed docker and trivy.

    Trivy returns ``trivy_status`` for the first image only.
    """
    step = next(
        step
        for step in yaml.safe_load(WEEKLY_WORKFLOW.read_text(encoding="utf-8"))["jobs"]["local-images"]["steps"]
        if step.get("name") == "Build and scan every CI-supported local runtime image"
    )
    stubs, builds = tmp_path / "bin", tmp_path / "builds"
    stubs.mkdir()
    (stubs / "docker").write_text(
        '#!/bin/sh\n[ "$1 $2" = "buildx build" ] && echo "$*" >> "$BUILDS"\nexit 0\n'
    )
    (stubs / "trivy").write_text(
        "#!/bin/sh\n"
        'case "$*" in *"--exit-code 3"*"runtime-0-amd64"*) exit "$TRIVY_STATUS" ;; esac\n'
    )
    for stub in stubs.iterdir():
        stub.chmod(0o755)
    result = subprocess.run(
        ["bash", "-c", step["run"]],
        cwd=ROOT, capture_output=True, text=True, timeout=120,
        env={
            "PATH": f"{stubs}:{os.environ['PATH']}", "BUILDS": str(builds),
            "TRIVY_STATUS": str(trivy_status), "COVERAGE": "false",
            "GITHUB_SHA": "sha", "GITHUB_WORKSPACE": str(ROOT),
        },
    )
    return result.returncode, result.stdout, builds.read_text().splitlines()


@_NEEDS_BASH_4
def test_weekly_scan_builds_every_image_after_one_has_findings(tmp_path: Path) -> None:
    status, output, builds = _run_scheduled_build_step(tmp_path, trivy_status=3)

    specs = LOCAL_BUILD_CONTEXTS.read_text(encoding="utf-8").splitlines()
    # Every context builds on both platforms, except the amd64-only asset-baker.
    assert len(builds) == 2 * len(specs) - 1
    built = {re.search(r" -f (\S+) ", build).group(1) for build in builds}
    assert len(built) == len({tuple(spec.split("|")[:2]) for spec in specs})
    assert [path for path in built if not (ROOT / path).is_file()] == []
    assert status == 1
    first = specs[0].split("|")[0]
    assert f"### Local-image findings in 1 image(s)\n- {first} (amd64)\n" in output


@_NEEDS_BASH_4
def test_weekly_scan_builds_the_core_backend_on_both_platforms(tmp_path: Path) -> None:
    _, _, builds = _run_scheduled_build_step(tmp_path, trivy_status=0)

    core = [build for build in builds if " --build-arg " in build]
    assert [re.search(r" --platform (\S+) --build-arg (\S+) ", build).groups() for build in core] == [
        ("linux/amd64", "BACKEND_PACKS=core"), ("linux/arm64", "BACKEND_PACKS=core")
    ]
    assert all(build.endswith(" services/backend/app/") for build in core)


@_NEEDS_BASH_4
def test_weekly_scan_stops_when_trivy_itself_fails(tmp_path: Path) -> None:
    status, output, builds = _run_scheduled_build_step(tmp_path, trivy_status=1)

    assert (status, len(builds)) == (1, 1)
    assert "title=Trivy failed" in output
