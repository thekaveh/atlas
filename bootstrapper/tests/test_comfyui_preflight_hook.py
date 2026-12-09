"""#2107: the derived ComfyUI image restores tracked custom_nodes files before the update.

Without the hook, a volume holding another core's bytes for those files makes the
AI-Dock checkout fail. The hook restores only tracked custom_nodes paths and never
untracked custom nodes. #2272: the tests also source the hook against a temporary
git repository, because a quoted multi-path argument once made the restore a no-op.
"""

import os
from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parents[2]
BUILD = ROOT / "services" / "comfyui" / "build"
GIT = ("git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false")


def test_dockerfile_installs_the_preflight_hook_before_the_update_runs():
    dockerfile = (BUILD / "Dockerfile").read_text(encoding="utf-8")
    assert "COPY atlas-preflight-custom-nodes.sh /opt/ai-dock/bin/preflight.d/05-atlas-custom-nodes.sh" in dockerfile


def test_hook_restores_only_tracked_custom_nodes_paths():
    hook = (BUILD / "atlas-preflight-custom-nodes.sh").read_text(encoding="utf-8")
    assert "ATLAS_COMFYUI_DIR:-/opt/ComfyUI" in hook
    assert "checkout -- custom_nodes" in hook
    assert "rm -rf" not in hook
    assert "clean" not in hook


def _run_hook(repo: Path) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["bash", "-c", f'source "{BUILD / "atlas-preflight-custom-nodes.sh"}"; echo rc=$?'],
        env={**os.environ, "ATLAS_COMFYUI_DIR": str(repo)},
        capture_output=True, text=True,
    )


def _dirty_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "ComfyUI"
    nodes = repo / "custom_nodes"
    nodes.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    for name in ("a.py", "b.py"):
        (nodes / name).write_text(f"{name} at HEAD\n", encoding="utf-8")
    subprocess.run([*GIT, "-C", str(repo), "add", "custom_nodes"], check=True)
    subprocess.run([*GIT, "-C", str(repo), "commit", "-q", "-m", "core"], check=True)
    for name in ("a.py", "b.py"):
        (nodes / name).write_text("another core's bytes\n", encoding="utf-8")
    (nodes / "c.py").write_text("an untracked custom node\n", encoding="utf-8")
    return repo


def test_hook_restores_every_tracked_file_and_keeps_untracked_nodes(tmp_path):
    repo = _dirty_repo(tmp_path)
    result = _run_hook(repo)

    nodes = repo / "custom_nodes"
    assert [(nodes / n).read_text(encoding="utf-8") for n in ("a.py", "b.py")] == ["a.py at HEAD\n", "b.py at HEAD\n"]
    assert (nodes / "c.py").read_text(encoding="utf-8") == "an untracked custom node\n"
    assert "rc=0" in result.stdout and "Restoring" in result.stdout


def test_a_failed_restore_warns_with_gits_exit_code_and_returns_zero(tmp_path):
    repo = _dirty_repo(tmp_path)
    (repo / ".git" / "index.lock").write_text("", encoding="utf-8")
    result = _run_hook(repo)

    assert "rc=0" in result.stdout
    assert "Warning: restoring" in result.stderr
    assert any(char.isdigit() for char in result.stderr.split("git exit", 1)[1])


def test_a_directory_without_git_is_left_alone(tmp_path):
    result = _run_hook(tmp_path)

    assert result.stdout == "rc=0\n" and result.stderr == ""
