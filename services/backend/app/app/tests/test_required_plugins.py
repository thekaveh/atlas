"""Plugins that declare `required: true` in plugin.yml (#2290).

A required plugin that does not load makes `load_plugins` raise, so the Backend
stops instead of running with fewer routes.
"""
import subprocess
import sys

import pytest


@pytest.fixture(autouse=True)
def _forget_reqplugin():
    """The package name is reused across tests; drop any cached import."""
    yield
    sys.modules.pop("reqplugin", None)


def _raising_plugin(root, *, required: bool):
    pkg = root / "reqplugin"
    pkg.mkdir()
    (pkg / "__init__.py").write_text("raise RuntimeError('boom at import')\n")
    flag = "required: true\n" if required else ""
    (pkg / "plugin.yml").write_text(
        f"plugin_manifest_version: 1\nname: reqplugin\nroute_prefix: /reqplugin\n{flag}", encoding="utf-8"
    )


def test_required_plugin_that_fails_import_stops_load_plugins(tmp_path, monkeypatch):
    """#2290: a required plugin that does not load stops Backend startup."""
    from fastapi import FastAPI
    import plugin_seam

    _raising_plugin(tmp_path, required=True)
    monkeypatch.setenv("BACKEND_PLUGINS_DIR", str(tmp_path))
    with pytest.raises(plugin_seam.RequiredPluginError, match="reqplugin"):
        plugin_seam.load_plugins(FastAPI())


def test_non_required_plugin_failure_is_still_skipped(tmp_path, monkeypatch):
    from fastapi import FastAPI
    import plugin_seam

    _raising_plugin(tmp_path, required=False)
    monkeypatch.setenv("BACKEND_PLUGINS_DIR", str(tmp_path))
    inventory = plugin_seam.load_plugins(FastAPI())
    assert [(e["name"], e["status"], e["required"]) for e in inventory] == [("reqplugin", "error", False)]


def test_required_plugin_in_root_with_failed_shared_requirements_stops_load_plugins(tmp_path, monkeypatch):
    from fastapi import FastAPI
    import plugin_seam

    _raising_plugin(tmp_path, required=True)
    monkeypatch.setenv("BACKEND_PLUGINS_DIR", str(tmp_path))

    def failed(directory, _installed):
        error = subprocess.CalledProcessError(1, ["pip"], output="", stderr="pip failed")
        raise plugin_seam.PluginRequirementsInstallError(directory / "requirements.txt", error)

    monkeypatch.setattr(plugin_seam, "_install_requirements", failed)
    with pytest.raises(plugin_seam.RequiredPluginError, match="reqplugin"):
        plugin_seam.load_plugins(FastAPI())
