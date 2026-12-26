"""The official Blender Foundation MCP add-on, as a managed source (#830).

``BLENDER_MCP_SOURCE=managed-localhost-official`` runs the add-on from
projects.blender.org/lab/blender_mcp in place of the community one. This module
holds what differs; ``blender_mcp_manager`` owns the shared lifecycle.

The add-on is a Blender extension with its own background server command, so
Atlas generates no launcher. Enabling an extension saves the user preferences,
so Blender runs with a profile of its own inside the state dir. The code is
GPL-3.0-or-later: Atlas downloads and runs it, and never copies it into the repo.
"""

from __future__ import annotations

import json
import os
import subprocess
import zipfile
from pathlib import Path

# Pinned release. Override via BLENDER_MCP_OFFICIAL_ADDON_URL / _SHA256; both
# must move together.
DEFAULT_ADDON_URL = (
    "https://projects.blender.org/lab/blender_mcp/releases/download/v1.0.3/mcp-1.0.3.zip"
)
DEFAULT_ADDON_SHA256 = "a7a9da816192502e5a0a202a396444e266b47d8fc4f74ad4698048bd43040707"
MIN_BLENDER = (5, 1)  # blender_version_min in the add-on's manifest

# The add-on knows only ``execute``, and a NUL byte ends each message.
HEALTH_REQUEST = json.dumps({
    "type": "execute",
    "code": "import bpy\nresult = {'object_count': len(bpy.context.scene.objects)}",
    "strict_json": True,
}).encode() + b"\0"


def profile_env(profile: Path) -> dict[str, str]:
    """The environment that keeps the extension and the preferences in
    ``profile``. A specific BLENDER_USER_* variable wins over
    BLENDER_USER_RESOURCES, so inherited ones are dropped."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("BLENDER_USER_")}
    return {**env, "BLENDER_USER_RESOURCES": str(profile)}


def installed(profile: Path, package: Path) -> bool:
    """Whether ``profile`` holds exactly the files of the ``package`` zip, and
    the preferences Blender saved when it enabled them."""
    if not (profile / "config" / "userpref.blend").exists():
        return False
    target = profile / "extensions" / "user_default" / "mcp"
    try:
        with zipfile.ZipFile(package) as archive:
            return all(
                (target / name).read_bytes() == archive.read(name)
                for name in archive.namelist() if not name.endswith("/")
            )
    except (OSError, zipfile.BadZipFile):
        return False


def install(binary: str, profile: Path, package: Path) -> str:
    """Have Blender install and enable ``package``; returns what it printed.
    It exits 0 even when it refuses, so check ``installed`` afterwards."""
    result = subprocess.run(  # noqa: S603 - fixed argv, no shell
        [binary, "--command", "extension", "install-file", "-r", "user_default", "-e", str(package)],
        env=profile_env(profile), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, errors="replace", timeout=120,
    )
    return result.stdout.strip()


def start_command(binary: str, bind: str, port: int) -> list[str]:
    """The background server. The add-on refuses to open its socket while
    Blender is offline, which is the default of a new profile."""
    return [
        binary, "--background", "--online-mode",
        "--command", "blender_mcp", "--host", bind, "--port", str(port),
    ]
