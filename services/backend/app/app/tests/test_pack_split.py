"""The core Backend build leaves out exactly the four heavy packs (#1041)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import pack_smoke

APP_DIR = Path(__file__).resolve().parents[1]
HEAVY_PACKS = {"ragas==0.4.4", "scikit-learn>=1.9.0", "transformers>=5.25.0", "ray[client]==2.56.0"}


def _requirements(name: str) -> list[str]:
    lines = (APP_DIR / name).read_text(encoding="utf-8").splitlines()
    return [line.split("#", 1)[0].strip() for line in lines if line.split("#", 1)[0].strip()]


def _stub_imports(monkeypatch, *, missing: set[str]) -> None:
    def fake_import(name: str):
        if name in missing:
            raise ModuleNotFoundError(f"No module named {name!r}", name=name)

    monkeypatch.setattr(pack_smoke.importlib, "import_module", fake_import)


def test_core_requirements_are_the_full_set_minus_the_four_packs() -> None:
    full, core = _requirements("requirements.txt"), _requirements("requirements-core.txt")

    assert HEAVY_PACKS <= set(full)
    assert core == [line for line in full if line not in HEAVY_PACKS]


def test_core_lock_holds_no_pack_and_moves_no_version() -> None:
    full = _requirements("requirements-locked.txt")
    core = _requirements("requirements-core-locked.txt")

    assert core == [pin for pin in full if pin in set(core)]
    assert not {"ragas", "ray", "scikit-learn", "transformers"} & {pin.split("==")[0] for pin in core}


def test_smoke_prints_each_pack_as_absent_when_its_modules_are_missing(monkeypatch, capsys) -> None:
    _stub_imports(monkeypatch, missing={"ray", "ragas", "transformers", "sklearn"})

    assert pack_smoke.main([]) == 0
    assert json.loads(capsys.readouterr().out) == {"ray": "absent", "eval": "absent", "ml": "absent"}


@pytest.mark.parametrize(
    ("missing", "arguments", "status"),
    [
        (set(), ["--require", "ray,eval,ml"], 0),
        ({"ray"}, ["--require", "ray,eval,ml"], 1),
        ({"ray", "ragas", "transformers", "sklearn"}, ["--forbid", "ray,eval,ml"], 0),
        ({"ray", "ragas", "transformers"}, ["--forbid", "ray,eval,ml"], 1),
        ({"ray", "ragas", "transformers"}, ["--require", "ml"], 1),
        ({"ray"}, ["--require", "eval,ml", "--forbid", "ray"], 0),
    ],
    ids=[
        "full-passes", "full-misses-ray", "core-passes",
        "half-a-pack-is-not-absent", "half-a-pack-is-not-present", "both-flags",
    ],
)
def test_smoke_exit_status_follows_the_expected_packs(monkeypatch, missing, arguments, status) -> None:
    _stub_imports(monkeypatch, missing=missing)

    assert pack_smoke.main(arguments) == status


def test_smoke_does_not_report_a_broken_pack_as_absent(monkeypatch) -> None:
    def broken_import(name: str):
        raise ModuleNotFoundError("No module named 'pandas'", name="pandas")

    monkeypatch.setattr(pack_smoke.importlib, "import_module", broken_import)

    with pytest.raises(ModuleNotFoundError, match="pandas"):
        pack_smoke.main(["--forbid", "ray"])


def test_smoke_rejects_an_unknown_pack() -> None:
    with pytest.raises(SystemExit) as info:
        pack_smoke.main(["--require", "rya"])

    assert info.value.code == 2
