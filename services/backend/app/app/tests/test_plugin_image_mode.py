"""BACKEND_CODE_MODE=image loads the plugins that the image holds (#1042)."""

from __future__ import annotations

import logging
import subprocess

import pytest
from fastapi import FastAPI

import plugin_seam
from tests.test_plugin_seam import _plugin_pkg


def test_image_mode_loads_the_baked_plugins_without_pip(tmp_path, monkeypatch, caplog):
    """A consumer overlay may still set BACKEND_PLUGINS_DIR to its own bind."""
    baked, bound = tmp_path / "baked", tmp_path / "bound"
    for root, name in ((baked, "baked_plugin"), (bound, "bound_plugin")):
        _plugin_pkg(root, name, f"/__{name}__")
        (root / "requirements.txt").write_text("demo==1\n")
        (root / name / "requirements.txt").write_text("demo==1\n")
    monkeypatch.setattr(plugin_seam, "_BAKED_PLUGINS_DIR", baked)
    monkeypatch.setenv("BACKEND_CODE_MODE", "image")
    monkeypatch.setenv("BACKEND_PLUGINS_DIR", str(bound))
    monkeypatch.setattr(subprocess, "run", lambda *_args, **_kwargs: pytest.fail("pip ran in image mode"))
    app = FastAPI()

    with caplog.at_level(logging.INFO, logger="uvicorn.error"):
        plugin_seam.load_plugins(app)

    paths = {route.path for route in app.router.routes}
    assert "/__baked_plugin__" in paths
    assert "/__bound_plugin__" not in paths
    assert "requirements are part of the image" in caplog.text
    assert "plugin seam: installing" not in caplog.text
