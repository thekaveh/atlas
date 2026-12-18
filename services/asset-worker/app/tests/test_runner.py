from __future__ import annotations

import subprocess

import pytest


def test_gltf_transform_runner_includes_normalization_and_optimization_flags(
    monkeypatch, tmp_path
) -> None:
    from asset_worker.models import PostprocessParams
    from asset_worker.runner import run_gltf_transform

    commands = []

    def fake_run(command, *, check, timeout):
        commands.append(command)
        assert check is True
        assert timeout == 300.0
        if command[1] == "optimize":
            tmp_path.joinpath("out.glb").write_bytes(b"optimized")
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(subprocess, "run", fake_run)
    monkeypatch.setattr("shutil.which", lambda name: f"/usr/bin/{name}")
    input_path = tmp_path / "in.glb"
    output_path = tmp_path / "out.glb"
    input_path.write_bytes(b"raw")

    run_gltf_transform(
        input_path,
        output_path,
        PostprocessParams(
            target_height_m=1.8,
            simplify_ratio=0.4,
            draco=True,
            meshopt=True,
            ktx2=True,
            collider_decimation=0.2,
        ),
    )

    rendered = [" ".join(command) for command in commands]
    assert any("inspect" in command for command in rendered)
    assert any("validate" in command for command in rendered)
    optimize = next(command for command in commands if command[1] == "optimize")
    assert "--instance" in optimize
    assert "--weld" in optimize
    assert "--simplify" in optimize
    assert "--simplify-ratio" in optimize
    assert "0.4" in optimize
    assert "--compress" in optimize
    assert "draco" in optimize
    assert "--texture-compress" in optimize
    assert "ktx2" in optimize
    assert output_path.exists()


def test_gltf_transform_runner_applies_timeout_to_every_subprocess(
    monkeypatch, tmp_path
) -> None:
    from asset_worker.models import PostprocessParams
    from asset_worker.runner import run_gltf_transform

    timeouts = []

    def fake_run(command, *, check, timeout):
        timeouts.append(timeout)
        if command[1] == "optimize":
            tmp_path.joinpath("out.glb").write_bytes(b"optimized")
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(subprocess, "run", fake_run)
    monkeypatch.setenv("ASSET_WORKER_TIMEOUT_SECONDS", "17")
    input_path = tmp_path / "in.glb"
    input_path.write_bytes(b"raw")

    run_gltf_transform(input_path, tmp_path / "out.glb", PostprocessParams())

    assert timeouts == [17.0, 17.0, 17.0]


def test_gltf_transform_runner_disables_upstream_defaults_when_not_requested(
    monkeypatch, tmp_path
) -> None:
    """gltf-transform 4.5 defaults --simplify true and --compress meshopt."""
    from asset_worker.models import PostprocessParams
    from asset_worker.runner import run_gltf_transform

    commands = []

    def fake_run(command, *, check, timeout):
        commands.append(command)
        if command[1] == "optimize":
            tmp_path.joinpath("out.glb").write_bytes(b"optimized")
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(subprocess, "run", fake_run)
    input_path = tmp_path / "in.glb"
    input_path.write_bytes(b"raw")

    run_gltf_transform(
        input_path,
        tmp_path / "out.glb",
        PostprocessParams(meshopt=False, collider_decimation=None),
    )

    optimize = next(command for command in commands if command[1] == "optimize")
    joined = " ".join(optimize)
    assert "--simplify false" in joined
    assert "--compress false" in joined
    assert "--texture-compress webp" in joined


def test_gltf_transform_runner_rejects_ktx2_without_ktx_software(
    monkeypatch, tmp_path
) -> None:
    import pytest

    from asset_worker.models import PostprocessParams
    from asset_worker.runner import GltfTransformError, run_gltf_transform

    def fake_run(command, *, check, timeout):
        raise AssertionError("no subprocess may run when ktx is missing")

    monkeypatch.setattr(subprocess, "run", fake_run)
    monkeypatch.setattr("shutil.which", lambda name: None)
    input_path = tmp_path / "in.glb"
    input_path.write_bytes(b"raw")

    with pytest.raises(GltfTransformError, match="KTX-Software"):
        run_gltf_transform(input_path, tmp_path / "out.glb", PostprocessParams(ktx2=True))


def _optimize_command(monkeypatch, tmp_path, **params):
    from asset_worker.models import PostprocessParams
    from asset_worker.runner import run_gltf_transform

    commands = []

    def fake_run(command, *, check, timeout):
        commands.append(command)
        if command[1] == "optimize":
            tmp_path.joinpath("out.glb").write_bytes(b"optimized")
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(subprocess, "run", fake_run)
    monkeypatch.setattr("shutil.which", lambda name: f"/usr/bin/{name}")
    input_path = tmp_path / "in.glb"
    input_path.write_bytes(b"raw")
    run_gltf_transform(input_path, tmp_path / "out.glb", PostprocessParams(**params))
    return next(command for command in commands if command[1] == "optimize")


def test_named_nodes_survive_optimize_by_default(monkeypatch, tmp_path) -> None:
    command = _optimize_command(monkeypatch, tmp_path)
    for flag in ("--flatten", "--join", "--instance"):
        assert command[command.index(flag) + 1] == "false", flag


def test_join_opt_in_enables_flatten_join_and_instancing(monkeypatch, tmp_path) -> None:
    command = _optimize_command(monkeypatch, tmp_path, join=True)
    for flag in ("--flatten", "--join", "--instance"):
        assert command[command.index(flag) + 1] == "true", flag


def _write_glb(path, names) -> None:
    import json
    import struct

    doc = json.dumps({"asset": {"version": "2.0"}, "nodes": [{"name": n} for n in names]}).encode()
    doc += b" " * (-len(doc) % 4)
    chunk = struct.pack("<II", len(doc), 0x4E4F534A) + doc
    path.write_bytes(struct.pack("<4sII", b"glTF", 2, 12 + len(chunk)) + chunk)


def _run_with_output_nodes(monkeypatch, tmp_path, output_names, required):
    from asset_worker.models import PostprocessParams
    from asset_worker.runner import run_gltf_transform

    def fake_run(command, *, check, timeout):
        if command[1] == "optimize":
            _write_glb(tmp_path / "out.glb", output_names)
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(subprocess, "run", fake_run)
    monkeypatch.setattr("shutil.which", lambda name: f"/usr/bin/{name}")
    input_path = tmp_path / "in.glb"
    input_path.write_bytes(b"raw")
    run_gltf_transform(input_path, tmp_path / "out.glb", PostprocessParams(required_nodes=required))


def test_required_nodes_present_in_output_succeed(monkeypatch, tmp_path) -> None:
    _run_with_output_nodes(monkeypatch, tmp_path, ["a", "b"], ["a", "b"])


def test_required_node_missing_from_output_fails(monkeypatch, tmp_path) -> None:
    from asset_worker.runner import GltfTransformError

    with pytest.raises(GltfTransformError, match=r"required nodes missing from the output: c$"):
        _run_with_output_nodes(monkeypatch, tmp_path, ["a", "b"], ["a", "c"])
