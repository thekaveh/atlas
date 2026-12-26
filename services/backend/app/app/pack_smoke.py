"""Report which optional dependency packs this Backend image holds (#1041).

``python -m pack_smoke`` prints the state of each pack as JSON.
``--require`` and ``--forbid`` take pack names and exit 1 on a mismatch. A
pack with only some of its modules is ``partial`` and fails both checks.
"""

from __future__ import annotations

import argparse
import importlib
import json

PACKS = {"ray": ("ray",), "eval": ("ragas",), "ml": ("transformers", "sklearn")}


def _installed(module: str) -> bool:
    try:
        importlib.import_module(module)
    except ModuleNotFoundError as exc:
        # Another name means the pack is there but one of its dependencies is not.
        if exc.name != module:
            raise
        return False
    return True


def _pack_state(pack: str) -> str:
    installed = {_installed(module) for module in PACKS[pack]}
    if len(installed) > 1:
        return "partial"
    return "present" if installed.pop() else "absent"


def _pack_names(value: str) -> list[str]:
    names = [name.strip() for name in value.split(",") if name.strip()]
    unknown = sorted(set(names) - PACKS.keys())
    if unknown or not names:
        raise argparse.ArgumentTypeError(f"expected a list of {', '.join(PACKS)}; got {value!r}")
    return names


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="pack_smoke", description="Check the optional Backend packs.")
    parser.add_argument("--require", type=_pack_names, default=[], metavar="PACKS")
    parser.add_argument("--forbid", type=_pack_names, default=[], metavar="PACKS")
    options = parser.parse_args(argv)

    states = {pack: _pack_state(pack) for pack in PACKS}
    print(json.dumps(states))
    wrong = [pack for pack in options.require if states[pack] != "present"]
    wrong += [pack for pack in options.forbid if states[pack] != "absent"]
    return 1 if wrong else 0


if __name__ == "__main__":
    raise SystemExit(main())
