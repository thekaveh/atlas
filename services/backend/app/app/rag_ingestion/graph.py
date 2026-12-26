"""The LightRAG phases of a RAG ingestion job: upload, drain and delete (#1366).

LightRAG has one pipeline for all profiles, so the drain waits for this run's
documents, not for an idle pipeline. The ingestion store keeps the document ids
that each profile uploaded; nothing else in LightRAG is ever deleted.
"""
from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

import httpx

from .clients import GraphUpload, LightRagClient, is_duplicate_row
from .models import (
    TRANSIENT_EXCEPTIONS,
    IngestionCancelled,
    IngestionError,
    IngestionExecutionLeaseLost,
    PhaseFatal,
    describe_exc,
    http_error_details,
    is_graph_target,
)
from .profiles import LoadedProfile


@dataclass
class _GraphRun:
    """One attempt's work on the profile's LightRAG documents."""

    target: str
    # What the store holds for this profile; see IngestionStore.graph_documents.
    documents: Dict[str, Dict[str, Dict[str, Any]]]
    uploads: List[GraphUpload] = field(default_factory=list)
    unfinished: List[GraphUpload] = field(default_factory=list)
    processed: set = field(default_factory=set)  # sources
    deleted: set = field(default_factory=set)  # document ids
    delete_started: bool = False
    ids_looked_up: bool = False

    def ids(self, upload: GraphUpload) -> Dict[str, Optional[str]]:
        return self.documents[upload.source][upload.file_source]["ids"]

    def stale(self) -> Dict[str, Dict[str, Any]]:
        """File source -> stored version, for the versions to delete."""
        return {
            file_source: version for versions in self.documents.values()
            for file_source, version in versions.items() if version.get("stale")
        }

    def drop_stale(self) -> None:
        kept = {
            source: {name: v for name, v in versions.items() if not v.get("stale")}
            for source, versions in self.documents.items()
        }
        self.documents = {source: versions for source, versions in kept.items() if versions}


@dataclass
class _GraphPoll:
    """The LightRAG polls of one drain, under one deadline. Without
    ``required`` (``wait_for_extraction: false``) each step gets one try."""

    timeout: int
    required: bool
    deadline: float = 0.0
    polls: int = 0
    transient: int = 0

    def __post_init__(self) -> None:
        self.deadline = time.monotonic() + self.timeout


class LightRagPhases:
    """Mixed into ``RagIngestionService``, which owns the store, the clients,
    the guards and the phase order."""

    @staticmethod
    def _graph_wait(profile: LoadedProfile) -> int:
        return sum(
            int(t.get("timeout_seconds", 3600)) for t in profile.graph_targets
            if t.get("wait_for_extraction", True)
        )

    async def _phase_lightrag_upload(self, record, profile, corpus, state):
        targets = profile.graph_targets
        if not targets:
            record.phase("lightrag_upload").status = "skipped"
            record.phase("lightrag_upload").note = "no graph_targets"
            return
        uploaded = 0
        for target in targets:
            if not self.deps.lightrag.available():
                self._target_unavailable(
                    record, "lightrag_upload", "lightrag", "lightrag",
                    target.get("on_unavailable", "skip"),
                )
                return
            docs = [{"text": d.text, "source": d.name} for d in state["docs"] if d.text.strip()]
            if state["files"] and not docs:
                # The vector cleanup refuses this case too: a corpus that no
                # parser can read is not an empty corpus.
                record.phase("lightrag_upload").note = "no readable document; LightRAG is unchanged"
                return
            graph = await self._open_graph(record, state, docs)
            try:
                graph.uploads = await self.deps.lightrag.upload(docs)
                uploaded += len(graph.uploads)
            except TRANSIENT_EXCEPTIONS:
                raise
            except Exception as exc:  # noqa: BLE001
                http_status, body = http_error_details(exc)
                raise PhaseFatal(
                    IngestionError(
                        phase="lightrag_upload", service="lightrag", message=str(exc),
                        http_status=http_status, body=body,
                    )
                )
        record.counts["documents_uploaded"] = uploaded
        record.phase("lightrag_upload").counts = {"uploaded": uploaded}

    async def _open_graph(self, record, state, docs: List[Dict[str, str]]) -> _GraphRun:
        """Reserve this profile in LightRAG and store what this run will upload.

        Stored before the upload: a crash then leaves no document that Atlas
        does not know. Other profiles see it too, and keep a shared document.
        """
        if "graph" in state:
            return state["graph"]
        target = next(t for t in record.publication_targets if is_graph_target(t))
        await self._claim_publications(record, state, [target])
        await self._mark_target(record, state, (target, False))
        stored = await asyncio.to_thread(self.store.graph_documents, target)
        graph = state["graph"] = _GraphRun(target, stored.get(target, {}))
        for file in state["files"]:  # back in the corpus: judged again after the drain
            for version in graph.documents.get(file.name, {}).values():
                version.pop("stale", None)
        for doc in docs:
            graph.documents.setdefault(doc["source"], {}).setdefault(
                LightRagClient.file_source(doc), {"ids": {}}
            )
        await self._save_graph(record, state)
        return graph

    async def _save_graph(self, record, state) -> None:
        graph = state["graph"]
        saved = await asyncio.to_thread(
            self.store.save_graph_documents, record.id, state["publication_claim"],
            (graph.target, graph.documents),
        )
        if not saved:
            raise IngestionExecutionLeaseLost(f"LightRAG guard lost for RAG ingestion {record.id}")

    def _drain_backoff_delay(self, consecutive_failures: int) -> float:
        """Bounded exponential backoff with full jitter (seconds) between
        consecutive transient LightRAG status failures. Full jitter (a
        uniform draw in ``[0, delay]``) avoids synchronized retry storms across
        concurrent ingestions."""
        import random

        base = max(0.0, self.deps.drain_backoff_base)
        cap = max(base, self.deps.drain_backoff_max)
        delay = min(base * (2 ** max(0, consecutive_failures - 1)), cap)
        return random.uniform(0.0, delay) if delay > 0 else 0.0

    async def _phase_drain(self, record, profile, corpus, state):
        """Wait for this run's documents, then delete the outdated ones."""
        graph = state.get("graph")
        wait = any(t.get("wait_for_extraction", True) for t in profile.graph_targets)
        drain = record.phase("drain")
        if graph is None or not wait:
            drain.status = "skipped"
            drain.note = "no drainable graph target"
        if graph is None:
            return
        for upload in graph.uploads:
            if upload.status == "processed" and graph.ids(upload):
                graph.processed.add(upload.source)
            else:
                graph.unfinished.append(upload)
        poll = _GraphPoll(self._graph_wait(profile), wait)
        complete = not self._outdated(state)
        if wait or not complete:
            # A new upload can turn out to be the text of a removed source under
            # another name, so nothing is deleted before every upload is settled.
            complete = await self._poll_lightrag(
                record, poll, ("extraction did not drain", lambda: self._uploads_settled(record, state)),
            ) and await self._delete_outdated(record, state, poll)
        if complete:
            await self._mark_target(record, state, (graph.target, True))
        self._describe_drain(record, graph, poll, complete)

    @staticmethod
    def _describe_drain(record, graph: _GraphRun, poll: _GraphPoll, complete: bool) -> None:
        drain = record.phase("drain")
        if poll.required:
            drain.note = "extraction drained"
            if poll.transient:
                drain.note += (
                    f" after {poll.transient} transient "
                    f"retr{'y' if poll.transient == 1 else 'ies'}"
                )
            # Drain evidence: how many status polls ran and how many were transient
            # retries, so an operator can see a poll race happened (#673 AC).
            drain.counts = {"status_polls": poll.polls, "transient_retries": poll.transient}
        if graph.deleted:
            record.counts["documents_deleted"] = len(graph.deleted)
            drain.note += f"; deleted {len(graph.deleted)} outdated document(s)"
        if not complete:
            drain.note += "; outdated documents remain, resubmit the profile to delete them"

    async def _poll_lightrag(self, record, poll: _GraphPoll, step: tuple[str, Any]) -> bool:
        """Repeat a step until it returns True, within the drain deadline."""
        failure, attempt = step
        consecutive = 0
        while True:
            transient: Optional[BaseException] = None
            try:
                poll.polls += 1
                if await attempt():
                    return True
                consecutive = 0
            except httpx.HTTPStatusError as exc:
                if not poll.required:
                    return False
                # Deterministic HTTP failure (401/403, validation, other
                # 4xx): never retried — fail immediately with bounded,
                # actionable detail (#673).
                status, body = http_error_details(exc)
                raise PhaseFatal(
                    IngestionError(
                        phase="drain", service="lightrag",
                        message=f"LightRAG request failed: {describe_exc(exc)}",
                        http_status=status, body=body,
                    )
                )
            except TRANSIENT_EXCEPTIONS as exc:
                # LightRAG can briefly stop answering during a long
                # extraction/merge. Retry within the drain deadline rather
                # than failing a healthy ingestion (#673).
                poll.transient += 1
                consecutive += 1
                transient = exc
            if time.monotonic() >= poll.deadline:
                if not poll.required:
                    return False
                raise PhaseFatal(self._drain_timeout(failure, poll, transient))
            # Cancellation stays responsive between every poll — including
            # while backing off after a transient failure — and the
            # execution-lease heartbeat runs in its own task, unaffected.
            await self._refresh_cancel(record)
            if record.cancel_requested:
                raise IngestionCancelled()
            await asyncio.sleep(
                self._drain_backoff_delay(consecutive) if transient else self.deps.poll_interval
            )

    @staticmethod
    def _drain_timeout(
        failure: str, poll: _GraphPoll, transient: Optional[BaseException],
    ) -> IngestionError:
        detail = f"{failure} within {poll.timeout}s"
        if transient is not None:
            detail += (
                f" (last LightRAG error after {poll.transient} "
                f"transient retr{'y' if poll.transient == 1 else 'ies'}: "
                f"{describe_exc(transient)})"
            )
        return IngestionError(phase="drain", service="lightrag", message=detail)

    async def _uploads_settled(self, record, state) -> bool:
        """Settle the uploads in order. LightRAG scans its whole document store
        for each status read, so a poll stops at the first unfinished one."""
        graph = state["graph"]
        listed: Dict[str, Dict[str, Any]] = {}
        if any(upload.track_id is None for upload in graph.unfinished):
            listed = await self.deps.lightrag.documents_by_source()
        while graph.unfinished:
            upload = graph.unfinished[0]
            row = (
                listed.get(upload.file_source) if upload.track_id is None
                else await self._tracked_row(upload)
            )
            if row is not None and is_duplicate_row(row) and upload.original_id is None:
                row = await self._follow_original(record, state, (upload, row))
            if not self._settle_upload(record, graph, (upload, row)):
                return False
            graph.unfinished.pop(0)
        return True

    async def _tracked_row(self, upload: GraphUpload) -> Optional[Dict[str, Any]]:
        for row in await self.deps.lightrag.tracked_documents(upload.track_id):
            if upload.original_id in (None, row["id"]):
                return row
        return None

    async def _follow_original(self, record, state, found: tuple) -> Dict[str, Any]:
        """LightRAG keeps one copy of a text and marks the second upload as a
        failed duplicate. Return the document that holds the text."""
        upload, marker = found
        graph = state["graph"]
        ids = graph.ids(upload)
        ids[marker["id"]] = marker["track_id"]
        upload.original_id = marker["metadata"]["original_doc_id"]
        upload.track_id = marker["metadata"]["original_track_id"]
        original = await self._tracked_row(upload)
        # Atlas may delete it later only when Atlas uploaded it.
        if original is not None and await self._is_ours(graph, original["file_path"]):
            # Stored before the second look: another profile that is about to
            # delete this document then sees that it is needed.
            ids[original["id"]] = original["track_id"]
            await self._save_graph(record, state)
            original = await self._tracked_row(upload)
        return original or {
            "status": "failed", "error_msg": f"its text duplicates {upload.original_id}, which "
            f"LightRAG no longer has; delete {marker['id']} there and ingest again",
        }

    @staticmethod
    def _settle_upload(record, graph: _GraphRun, found: tuple) -> bool:
        """Record the outcome of one upload; False while it is not terminal."""
        upload, row = found
        if row is None or row["status"] not in ("processed", "failed"):
            upload.track_id = upload.track_id or (row or {}).get("track_id")
            return False
        if upload.original_id is None:
            graph.ids(upload)[row["id"]] = row["track_id"]
        if row["status"] == "processed":
            graph.processed.add(upload.source)
        else:
            record.add_error(IngestionError(
                phase="drain", file=upload.source, service="lightrag",
                message=f"LightRAG did not extract this document: {row.get('error_msg')}"[:500],
            ))
        return True

    async def _profiles_documents(self, graph: _GraphRun) -> List[Dict[str, Any]]:
        """What every profile has in this LightRAG, with this run's own state."""
        stored = await asyncio.to_thread(self.store.graph_documents, graph.target)
        return list({**stored, graph.target: graph.documents}.values())

    async def _is_ours(self, graph: _GraphRun, file_source: str) -> bool:
        return any(
            file_source in versions
            for documents in await self._profiles_documents(graph) for versions in documents.values()
        )

    @staticmethod
    def _outdated(state) -> List[tuple[str, Dict[str, Any]]]:
        """(source, stored version) for each version the corpus no longer has.

        A source that failed in this run keeps every version.
        """
        graph = state["graph"]
        current = {upload.source: upload.file_source for upload in graph.uploads}
        failed = state.get("failed_sources", set())
        return [
            (source, version)
            for source, versions in graph.documents.items() if source not in failed
            for file_source, version in versions.items() if file_source != current.get(source)
        ]

    async def _delete_outdated(self, record, state, poll: _GraphPoll) -> bool:
        """Delete the documents of removed sources, and the old version of an
        edited source once its new version is processed. True when none is left."""
        graph = state["graph"]
        current = {upload.source for upload in graph.uploads}
        for source, version in self._outdated(state):
            if source not in current or source in graph.processed:
                version["stale"] = True
        # The marks are stored before the first delete. Two profiles that drop a
        # shared document together then both see it free, not both see it used.
        await self._save_graph(record, state)
        if not graph.stale():
            return True
        deleted = await self._poll_lightrag(
            record, poll, ("outdated documents were not deleted", lambda: self._stale_deleted(graph)),
        )
        if deleted:
            graph.drop_stale()
            await self._save_graph(record, state)
        return deleted

    async def _stale_deleted(self, graph: _GraphRun) -> bool:
        """One step of the delete, which LightRAG runs in the background and
        only while its whole pipeline is idle. True when nothing is left."""
        lightrag = self.deps.lightrag
        remaining = await self._deletable(graph)
        if not remaining:
            return True
        # Read before the documents: an idle pipeline that still has one after
        # an accepted delete means that LightRAG failed to delete it.
        busy = await lightrag.pipeline_busy()
        for document_id, track_id in list(remaining.items()):
            if any(row["id"] == document_id for row in await lightrag.tracked_documents(track_id)):
                break
            graph.deleted.add(document_id)
            del remaining[document_id]
        if not remaining or busy:
            return not remaining
        if graph.delete_started:
            raise PhaseFatal(IngestionError(
                phase="drain", service="lightrag",
                message=f"LightRAG accepted a delete but still has {', '.join(list(remaining)[:5])}; "
                        "see its log, then ingest again",
            ))
        graph.delete_started = await lightrag.delete_documents(list(remaining))
        return False

    async def _deletable(self, graph: _GraphRun) -> Dict[str, str]:
        """Document id -> track id for the stale documents that nothing needs.

        LightRAG keeps one copy of a document that several sources or profiles
        share, so the other profiles are read again before each request.
        """
        await self._look_up_stale_ids(graph)
        needed = {
            name
            for documents in await self._profiles_documents(graph) for versions in documents.values()
            for file_source, version in versions.items() if not version.get("stale")
            for name in (file_source, *version["ids"])
        }
        return {
            document_id: track_id
            for file_source, version in graph.stale().items() if file_source not in needed
            for document_id, track_id in version["ids"].items()
            if document_id not in needed | graph.deleted
        }

    async def _look_up_stale_ids(self, graph: _GraphRun) -> None:
        """Find the documents of a job that ended before it saw their ids. One
        that LightRAG does not list was never uploaded."""
        unknown = {name: version for name, version in graph.stale().items() if not version["ids"]}
        if not unknown or graph.ids_looked_up:
            return
        listed = await self.deps.lightrag.documents_by_source()
        for name in unknown.keys() & listed.keys():
            unknown[name]["ids"] = {listed[name]["id"]: listed[name]["track_id"]}
        graph.ids_looked_up = True
