"""#2111: the Parakeet and Docling GPU images must not trust the emSign ECC G3 root.

Both images build on a GPU base that Atlas does not upgrade, so each Dockerfile
disables the root in the system store and fails the build if it stays enabled.
CI does not build these images; these tests pin the steps and run the shell check.
"""

from pathlib import Path
import re
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[2]
PARAKEET = ROOT / "services/parakeet/provider/gpu/Dockerfile"
DOCLING = ROOT / "services/docling/provider/gpu/Dockerfile"
G3 = "mozilla/emSign_ECC_Root_CA_-_G3.crt"


def _run_step(dockerfile: Path, marker: str) -> str:
    """The shell command of the one RUN instruction that contains ``marker``."""
    text = re.sub(r"\\\n", "", dockerfile.read_text(encoding="utf-8"))
    steps = [line[4:] for line in text.splitlines() if line.startswith("RUN ") and marker in line]
    assert len(steps) == 1
    return steps[0]


@pytest.mark.parametrize("dockerfile", [PARAKEET, DOCLING], ids=["parakeet", "docling"])
def test_gpu_images_disable_g3_after_installing_ca_certificates(dockerfile: Path) -> None:
    text = dockerfile.read_text(encoding="utf-8")

    assert f"!{G3}" in text
    assert "update-ca-certificates --fresh" in text
    assert f"! grep -q '^{G3}$'" in text
    assert text.index("    ca-certificates \\\n") < text.index("update-ca-certificates --fresh")
    assert text.index("update-ca-certificates --fresh") < text.index("RUN pip install")


@pytest.mark.parametrize("dockerfile", [PARAKEET, DOCLING], ids=["parakeet", "docling"])
@pytest.mark.parametrize(
    ("before", "after"),
    [
        (f"mozilla/Other.crt\n{G3}\n", f"mozilla/Other.crt\n!{G3}\n"),
        (f"mozilla/Other.crt\n!{G3}\n", f"mozilla/Other.crt\n!{G3}\n"),
        ("mozilla/Other.crt\n", "mozilla/Other.crt\n"),
    ],
    ids=["enabled", "already-disabled", "absent"],
)
def test_ca_step_accepts_every_state_of_the_base(
    tmp_path: Path, dockerfile: Path, before: str, after: str
) -> None:
    config = tmp_path / "ca-certificates.conf"
    config.write_text(before)
    step = _run_step(dockerfile, "update-ca-certificates --fresh")
    # GNU sed edits in place without a suffix argument; BSD sed needs one.
    step = step.replace("sed -i ", "sed -i.bak ").replace("/etc/ca-certificates.conf", str(config))
    step = step.replace("update-ca-certificates --fresh", "true")

    subprocess.run(["sh", "-ec", step], check=True)
    assert config.read_text() == after


def test_docling_replaces_the_conda_ca_bundle_after_the_locked_install() -> None:
    text = DOCLING.read_text(encoding="utf-8")

    assert 'cp "$(python -c \'import certifi; print(certifi.where())\')" /opt/conda/ssl/cacert.pem' in text
    assert 'grep -q "emSign ECC Root CA - G3" /opt/conda/ssl/cacert.pem' in text
    assert text.index("requirements-locked.txt") < text.index("/opt/conda/ssl/cacert.pem")
