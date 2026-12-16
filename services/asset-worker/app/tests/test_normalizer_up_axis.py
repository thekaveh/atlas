"""#524: orientation policy — up_axis keep|auto|x|y|z, default keep.

The old behavior remapped the LARGEST-extent axis to +Y unconditionally, so a
spec-correct +Y-up model that is wider than tall (most props) was silently
rotated onto its side. Default is now `keep` (trust incoming orientation;
scale/center/ground only) and `auto` is a genuine minimum-AABB-volume search
over small pitch/roll with a dead-band — never an axis swap by extent.
"""

from __future__ import annotations

import math
import struct

import pytest

from asset_worker.models import PostprocessParams, normalization_metadata
from asset_worker.normalizer import _build_glb, _parse_glb, normalize_glb


def _box_positions(w: float, h: float, d: float, *, tilt_z_deg: float = 0.0):
    """8 corners of a w×h×d box centered on origin, optionally rolled about Z."""
    xs, ys, zs = w / 2, h / 2, d / 2
    corners = [
        (sx * xs, sy * ys, sz * zs)
        for sx in (-1, 1)
        for sy in (-1, 1)
        for sz in (-1, 1)
    ]
    if tilt_z_deg:
        a = math.radians(tilt_z_deg)
        c, s = math.cos(a), math.sin(a)
        corners = [(x * c - y * s, x * s + y * c, z) for x, y, z in corners]
    return corners


def _glb_from_positions(positions) -> bytes:
    blob = b"".join(struct.pack("<fff", *p) for p in positions)
    doc = {
        "asset": {"version": "2.0"},
        "buffers": [{"byteLength": len(blob)}],
        "bufferViews": [{"buffer": 0, "byteOffset": 0, "byteLength": len(blob)}],
        "accessors": [
            {
                "bufferView": 0,
                "componentType": 5126,
                "count": len(positions),
                "type": "VEC3",
            }
        ],
        "meshes": [{"primitives": [{"attributes": {"POSITION": 0}}]}],
    }
    return _build_glb(doc, blob)


def _dims_of(glb: bytes):
    doc, bin_chunk = _parse_glb(glb)
    count = doc["accessors"][0]["count"]
    pts = [struct.unpack_from("<fff", bin_chunk, i * 12) for i in range(count)]
    mins = [min(p[i] for p in pts) for i in range(3)]
    maxs = [max(p[i] for p in pts) for i in range(3)]
    return [maxs[i] - mins[i] for i in range(3)], mins


def _roundtrip(tmp_path, positions, **params):
    src = tmp_path / "in.glb"
    dst = tmp_path / "out.glb"
    src.write_bytes(_glb_from_positions(positions))
    normalize_glb(src, dst, PostprocessParams(**params))
    return _dims_of(dst.read_bytes())


# ── AC: the regression box — Y-up, wider than tall (2×1×2) ─────────────────
def test_keep_preserves_y_up_for_wide_box(tmp_path):
    """Default `keep`: vertical extent derives from the INPUT's Y extent, not
    its max extent — the castle/rock tip-over cannot recur."""
    dims, mins = _roundtrip(
        tmp_path, _box_positions(2, 1, 2), target_height_m=3.0
    )
    # scale = 3.0 / input Y extent (1) → output [6, 3, 6]
    assert abs(dims[1] - 3.0) < 1e-4
    assert abs(dims[0] - 6.0) < 1e-4 and abs(dims[2] - 6.0) < 1e-4
    assert abs(mins[1]) < 1e-4  # grounded at y=0


def test_auto_does_not_rotate_wide_but_upright_box(tmp_path):
    """AC: `auto` must not rotate a model already within a few degrees of
    Y-up, even when it is wider than tall."""
    dims, _ = _roundtrip(
        tmp_path, _box_positions(2, 1, 2), up_axis="auto", target_height_m=3.0
    )
    assert abs(dims[1] - 3.0) < 1e-4  # Y stayed the height axis


def test_auto_uprights_a_tilted_box(tmp_path):
    """`auto` is a real min-AABB-volume search: a box rolled 15° about Z comes
    back (near-)axis-aligned, so the AABB tightens back to the true dims."""
    dims, _ = _roundtrip(
        tmp_path,
        _box_positions(2, 1, 2, tilt_z_deg=15.0),
        up_axis="auto",
    )
    # Un-tilted, no scaling target → dims return to ~[2, 1, 2].
    assert abs(dims[0] - 2.0) < 0.05
    assert abs(dims[1] - 1.0) < 0.05
    assert abs(dims[2] - 2.0) < 0.05


def test_keep_leaves_tilt_alone(tmp_path):
    """`keep` performs no reorientation at all — a tilted input stays tilted
    (its AABB stays inflated)."""
    dims, _ = _roundtrip(tmp_path, _box_positions(2, 1, 2, tilt_z_deg=15.0))
    assert dims[1] > 1.4  # 15° roll inflates the Y extent well past 1


def test_explicit_axis_remap(tmp_path):
    """`x`/`z` explicitly rotate that axis to +Y (opt-in)."""
    dims_x, _ = _roundtrip(tmp_path, _box_positions(5, 1, 2), up_axis="x")
    assert abs(dims_x[1] - 5.0) < 1e-4  # X became the height axis
    dims_z, _ = _roundtrip(tmp_path, _box_positions(2, 1, 5), up_axis="z")
    assert abs(dims_z[1] - 5.0) < 1e-4  # Z became the height axis


def test_explicit_axis_remap_is_a_rotation_not_a_mirror():
    # A coordinate swap has determinant -1: the asset came out mirrored with
    # inside-out faces.
    from asset_worker.normalizer import _orient_positions

    for axis in ("x", "z"):
        e1, e2, e3 = _orient_positions(
            [(1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0)],
            PostprocessParams(up_axis=axis),
        )
        det = (
            e1[0] * (e2[1] * e3[2] - e2[2] * e3[1])
            - e1[1] * (e2[0] * e3[2] - e2[2] * e3[0])
            + e1[2] * (e2[0] * e3[1] - e2[1] * e3[0])
        )
        assert det == 1.0, axis


# ── golden fixtures: tall + squat assets round-trip under the default ──────
def test_golden_tall_and_squat_preserve_orientation_under_default(tmp_path):
    tall_dims, _ = _roundtrip(tmp_path, _box_positions(1, 3, 1))
    assert [round(d, 4) for d in tall_dims] == [1.0, 3.0, 1.0]
    squat_dims, _ = _roundtrip(tmp_path, _box_positions(3, 1, 3))
    assert [round(d, 4) for d in squat_dims] == [3.0, 1.0, 3.0]


# ── AC: honest metadata ─────────────────────────────────────────────────────
def test_metadata_reports_actual_algorithm():
    assert normalization_metadata(PostprocessParams())["method"] == "keep"
    assert (
        normalization_metadata(PostprocessParams(up_axis="auto"))["method"]
        == "min-aabb-volume"
    )
    assert (
        normalization_metadata(PostprocessParams(up_axis="z"))["method"] == "axis:z"
    )
    assert normalization_metadata(PostprocessParams())["up_axis"] == "keep"


def test_parse_glb_returns_none_on_corrupt_json_chunk() -> None:
    import struct

    from asset_worker.normalizer import _parse_glb

    body = b"{ not valid json "
    while len(body) % 4:
        body += b" "
    chunk = struct.pack("<II", len(body), 0x4E4F534A) + body  # JSON chunk
    data = struct.pack("<III", 0x46546C67, 2, 12 + len(chunk)) + chunk  # glTF v2 magic

    # Valid magic + version but a corrupt JSON chunk: must return None
    # (→ copy-through → gltf-transform authoritative 422), not raise.
    assert _parse_glb(data) is None


def test_normalize_bounds_declared_count_to_the_buffer(tmp_path) -> None:
    """A tiny file claiming a huge vertex count must not spin the worker."""
    import time

    positions = _box_positions(1.0, 2.0, 1.0)
    glb = bytearray(_glb_from_positions(positions))
    doc, bin_chunk = _parse_glb(bytes(glb))
    doc["accessors"][0]["count"] = 10**12
    src = tmp_path / "in.glb"
    out = tmp_path / "out.glb"
    src.write_bytes(_build_glb(doc, bin_chunk))

    started = time.monotonic()
    normalize_glb(src, out, PostprocessParams(target_height_m=1.0))
    assert time.monotonic() - started < 5
    assert out.exists()


def test_normalize_copies_through_dangling_accessor_indices(tmp_path) -> None:
    positions = _box_positions(1.0, 1.0, 1.0)
    doc, bin_chunk = _parse_glb(_glb_from_positions(positions))
    doc["meshes"][0]["primitives"][0]["attributes"]["POSITION"] = 7
    src = tmp_path / "in.glb"
    out = tmp_path / "out.glb"
    src.write_bytes(_build_glb(doc, bin_chunk))

    normalize_glb(src, out, PostprocessParams(target_height_m=1.0))
    assert out.read_bytes() == src.read_bytes()


@pytest.mark.parametrize("invalid_fields", [
    {"meshes": [None]},
    {"meshes": {"mesh": {}}},
    {"meshes": [{"primitives": [None]}]},
    {"meshes": [{"primitives": {"primitive": {}}}]},
    {"meshes": [{"primitives": [{"attributes": [0]}]}]},
    {"accessors": {"0": {}}},
    {"bufferViews": {"0": {}}},
])
def test_normalize_copies_through_malformed_geometry_metadata(tmp_path, invalid_fields):
    doc, binary = _parse_glb(_glb_from_positions([(1.0, 2.0, 3.0)]))
    payload = _build_glb(doc | invalid_fields, binary)
    src, dst = tmp_path / "input.glb", tmp_path / "output.glb"
    src.write_bytes(payload)

    normalize_glb(src, dst, PostprocessParams())

    assert dst.read_bytes() == payload


@pytest.mark.parametrize("group,field", [
    ("accessors", "count"),
    ("accessors", "byteOffset"),
    ("bufferViews", "byteStride"),
])
def test_normalize_copies_through_overflowing_numeric_metadata(tmp_path, group, field):
    import json

    doc, binary = _parse_glb(_glb_from_positions([(1.0, 2.0, 3.0)]))
    doc[group][0][field] = "overflow-number"
    # A legal JSON number that overflows the decoder's binary float. glTF's
    # integer-field validator owns rejection; normalization must not crash.
    body = json.dumps(doc).replace('"overflow-number"', "1e309").encode()
    body += b" " * (-len(body) % 4)
    payload = struct.pack("<III", 0x46546C67, 2, 28 + len(body) + len(binary))
    payload += struct.pack("<II", len(body), 0x4E4F534A) + body
    payload += struct.pack("<II", len(binary), 0x004E4942) + binary
    src, dst = tmp_path / "input.glb", tmp_path / "output.glb"
    src.write_bytes(payload)

    normalize_glb(src, dst, PostprocessParams())

    assert dst.read_bytes() == payload


def test_normalizer_does_not_rebuild_duplicate_json_chunks(tmp_path):
    import json
    from asset_worker.normalizer import JSON_CHUNK

    geometry = _glb_from_positions(_box_positions(2, 1, 2))
    benign = json.dumps({"asset": {"version": "2.0"}}).encode()
    benign += b" " * (-len(benign) % 4)
    chunks = struct.pack("<II", len(benign), JSON_CHUNK) + benign + geometry[12:]
    malformed = struct.pack("<III", 0x46546C67, 2, 12 + len(chunks)) + chunks
    source, output = tmp_path / "in.glb", tmp_path / "out.glb"
    source.write_bytes(malformed)

    normalize_glb(source, output, PostprocessParams(target_height_m=3))

    assert output.read_bytes() == malformed


# ── supported scene contract (#1786): POSITION-only, local mesh space ───────
def _scene_glb(positions, normals=None, nodes=None) -> bytes:
    pos_blob = b"".join(struct.pack("<fff", *p) for p in positions)
    normal_blob = b"".join(struct.pack("<fff", *n) for n in normals or [])
    attributes = {"POSITION": 0}
    views = [{"buffer": 0, "byteOffset": 0, "byteLength": len(pos_blob)}]
    accessors = [{"bufferView": 0, "componentType": 5126, "count": len(positions), "type": "VEC3"}]
    if normals:
        views.append({"buffer": 0, "byteOffset": len(pos_blob), "byteLength": len(normal_blob)})
        accessors.append({"bufferView": 1, "componentType": 5126, "count": len(normals), "type": "VEC3"})
        attributes["NORMAL"] = 1
    doc = {
        "asset": {"version": "2.0"},
        "buffers": [{"byteLength": len(pos_blob) + len(normal_blob)}],
        "bufferViews": views,
        "accessors": accessors,
        "meshes": [{"primitives": [{"attributes": attributes}]}],
    }
    if nodes:
        doc["nodes"] = nodes
        doc["scenes"] = [{"nodes": list(range(len(nodes)))}]
    return _build_glb(doc, pos_blob + normal_blob)


def _normalize_scene(tmp_path, glb: bytes, **params):
    src, dst = tmp_path / "in.glb", tmp_path / "out.glb"
    src.write_bytes(glb)
    normalize_glb(src, dst, PostprocessParams(**params))
    return _parse_glb(dst.read_bytes())


def test_node_transforms_are_neither_applied_nor_changed(tmp_path):
    nodes = [{"mesh": 0, "scale": [10.0, 10.0, 10.0], "translation": [5.0, 0.0, 0.0]}]
    doc, bin_chunk = _normalize_scene(
        tmp_path, _scene_glb(_box_positions(2, 1, 2), nodes=nodes), target_height_m=3.0
    )
    assert doc["nodes"] == nodes
    ys = [struct.unpack_from("<fff", bin_chunk, i * 12)[1] for i in range(8)]
    assert round(max(ys) - min(ys), 4) == 3.0  # local mesh space, not world space


def test_normals_are_copied_unrotated_while_positions_are_remapped(tmp_path):
    normals = [(1.0, 0.0, 0.0)] * 8
    glb = _scene_glb(_box_positions(3, 1, 1), normals=normals)
    doc, bin_chunk = _normalize_scene(tmp_path, glb, up_axis="x")
    assert bytes(bin_chunk[96:]) == b"".join(struct.pack("<fff", *n) for n in normals)
    xs = [struct.unpack_from("<fff", bin_chunk, i * 12) for i in range(8)]
    assert round(max(p[1] for p in xs) - min(p[1] for p in xs), 4) == 3.0  # x became up


def test_shared_mesh_instances_see_one_set_of_normalized_positions(tmp_path):
    nodes = [{"mesh": 0, "translation": [0.0, 0.0, 0.0]}, {"mesh": 0, "translation": [4.0, 0.0, 0.0]}]
    doc, bin_chunk = _normalize_scene(
        tmp_path, _scene_glb(_box_positions(2, 1, 2), nodes=nodes), target_height_m=3.0
    )
    assert doc["nodes"] == nodes
    assert doc["accessors"][0]["count"] == 8
    ys = [struct.unpack_from("<fff", bin_chunk, i * 12)[1] for i in range(8)]
    assert (round(min(ys), 4), round(max(ys), 4)) == (0.0, 3.0)
