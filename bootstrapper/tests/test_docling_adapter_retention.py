"""#1792: a failed Docling adapter job frees its slot but keeps its status record
until the result TTL; cleanup_expired then removes it. The measured cost of the
retained records is in services/docling/README.md §1.1.

Kept apart from test_docling_adapter_cleanup.py, which is at the 600-logical-line cap.
"""

from tests.test_docling_adapter_cleanup import _load_app_module, _run_async


@_run_async
async def test_failed_jobs_free_slots_but_keep_records_until_ttl(monkeypatch, tmp_path):
    """#1792: a failed job frees its slot once cleanup succeeds, but its status
    record stays until the TTL; cleanup_expired then removes every record."""
    adapter_app = _load_app_module(monkeypatch)
    now = [100.0]
    registry = adapter_app.JobRegistry(
        root=tmp_path, max_jobs=1, result_ttl_seconds=5, clock=lambda: now[0]
    )

    async def worker(_path, _name):
        raise RuntimeError("conversion failed")

    for index in range(3):
        reservation = await registry.reserve()
        assert reservation is not None
        upload = tmp_path / f"upload-{index}.pdf"
        upload.write_bytes(b"upload")
        task_id = await registry.start(
            reservation, upload_path=upload, upload_name=upload.name, worker=worker
        )
        await registry._jobs[task_id].task

    assert len(registry._jobs) == 3 and registry._occupied == 0
    now[0] += 6
    await registry.cleanup_expired()
    assert len(registry._jobs) == 0
