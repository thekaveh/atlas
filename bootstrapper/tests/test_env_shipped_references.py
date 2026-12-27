"""A shipped `${...}` reference is silent; a changed one warns once per file version (#2457)."""

from pathlib import Path

from utils import atomic_write


def test_unchanged_shipped_reference_prints_no_warning(capsys):
    """The shipped REDIS_URL line is an Atlas default, not user input. A start
    read `.env` about 20 times and printed the same warning each time (#2457)."""
    template = (Path(__file__).resolve().parents[2] / ".env.example").read_text(encoding="utf-8")
    line = next(item for item in template.splitlines() if item.startswith("REDIS_URL="))
    key, value = atomic_write.decode_env_assignment(line, origin="shipped .env.example:1")
    assert key == "REDIS_URL" and "${" in value
    assert capsys.readouterr().err == ""


def test_changed_reference_warns_once_per_file_version(tmp_path, capsys):
    """A `${...}` value the user changed still warns, once for each version of
    its file, not once per read (#2457)."""
    env = tmp_path / ".env"
    line = "REDIS_URL=redis://:${OTHER}@redis:6379/0\n"
    env.write_text(line, encoding="utf-8")
    origin = f"{env}:1"
    for _ in range(3):
        assert atomic_write.decode_env_assignment(line, origin=origin)[1].endswith("@redis:6379/0")
    err = capsys.readouterr().err
    assert err.count("Atlas preserves this reference") == 1, err

    # A new version of the file (here a longer one) is reported again.
    env.write_text(line + "# edited\n", encoding="utf-8")
    for _ in range(3):
        atomic_write.decode_env_assignment(line, origin=origin)
    err = capsys.readouterr().err
    assert err.count("Atlas preserves this reference") == 1, err
