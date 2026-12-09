from __future__ import annotations

import asyncio
import json
from collections import OrderedDict
import inspect
import logging
import os
from typing import Annotated, Any, Callable, Dict, List, Literal, Optional

from pydantic import BaseModel, Field

logger = logging.getLogger(__name__)


MetricName = Literal[
    "faithfulness",
    "answer_relevancy",
    "context_precision",
    "context_recall",
]

# Central per-metric evidence requirements: (needs_retrieved_contexts,
# needs_reference). A metric is evaluable for a record only when the record
# carries the evidence the metric needs; otherwise it is reported as
# not_evaluable (a None score) rather than failing the request (#597).
# answer_relevancy needs only question + answer; the context metrics need
# retrieved contexts (and context_precision/recall also need ground_truth).
_METRIC_REQUIREMENTS: Dict[MetricName, tuple[bool, bool]] = {
    "answer_relevancy": (False, False),
    "faithfulness": (True, False),
    "context_precision": (True, True),
    "context_recall": (True, True),
}


class RagEvaluationError(RuntimeError):
    pass


class RagEvaluationUpstreamError(RagEvaluationError):
    """The live evaluator (LiteLLM-backed Ragas run) failed: a server-side
    fault, not a bad request. Subclasses RagEvaluationError for the same
    reason as the dependency error below (#1354)."""


# 4xx statuses that report the backend's own credentials or limits, not the
# caller's request: an upstream failure like a 5xx.
_EVALUATOR_UPSTREAM_STATUSES = {401, 403, 408, 429}


def _evaluator_status(exc: BaseException):
    """The HTTP status behind ``exc``, looking through retry wrappers
    (instructor's InstructorRetryException keeps it on the cause)."""
    for _ in range(5):
        status_code = getattr(exc, "status_code", None)
        if isinstance(status_code, int):
            return status_code
        nested = getattr(exc, "last_exception", None) or exc.__cause__
        if nested is None:
            return None
        exc = nested
    return None


def _evaluation_error(exc: Exception) -> RagEvaluationError:
    """A 4xx from the evaluator (an unknown caller-chosen model, say) is the
    caller's error; anything else is an upstream failure (#1354). The
    caller's error carries a fixed message: the upstream text can name
    internal hosts and keys. The cause is logged."""
    status_code = _evaluator_status(exc)
    if isinstance(status_code, int) and 400 <= status_code < 500 and status_code not in _EVALUATOR_UPSTREAM_STATUSES:
        logger.warning("Ragas evaluator rejected the request: %s: %s", type(exc).__name__, exc)
        return RagEvaluationError(
            f"The evaluator rejected the request (HTTP {status_code}); check the evaluator model name"
        )
    return RagEvaluationUpstreamError(str(exc))


class RagEvaluationDependencyError(RagEvaluationError):
    """A missing/broken ragas dependency — a server-side outage (→ 503), not a
    client error. It MUST subclass RagEvaluationError (like the sibling
    ChunkingDependencyError/RerankAdapterDependencyError do): the service wraps
    the runner in ``except RagEvaluationError: raise`` / ``except Exception:
    raise RagEvaluationError(...)``, so a sibling type would be re-wrapped and
    lose its identity, making the route's 503 branch dead code (it would 400 a
    dependency outage). As a subclass it survives the wrapper and the route's
    ``except RagEvaluationDependencyError`` (checked first) maps it to 503."""
    pass


class RagEvaluationRecord(BaseModel):
    question: str = Field(min_length=1, max_length=8000)
    answer: str = Field(min_length=1, max_length=16000)
    # contexts may be empty: answer_relevancy needs only question+answer, so a
    # contextless record (e.g. a graph-RAG answer with no exposed text chunks)
    # is still valid — context-requiring metrics are reported not_evaluable (#597).
    contexts: List[Annotated[str, Field(max_length=32_000)]] = Field(
        min_length=0, max_length=50,
        description=(
            "Retrieved passages. May be empty. `faithfulness`, `context_precision` "
            "and `context_recall` need at least one."
        ),
    )
    ground_truth: Optional[str] = Field(
        default=None, max_length=16000,
        description=(
            "Reference answer. `context_precision` and `context_recall` need it. "
            "Without it those metrics score null."
        ),
    )
    metadata: Dict[str, Any] = Field(default_factory=dict)


class RagEvaluationRequest(BaseModel):
    records: List[RagEvaluationRecord] = Field(min_length=1, max_length=100)
    metrics: List[MetricName] = Field(
        default_factory=lambda: ["faithfulness", "answer_relevancy"]
    )
    evaluator_model: Optional[str] = Field(default=None, max_length=256)
    embeddings_model: Optional[str] = Field(default=None, max_length=256)
    raise_exceptions: bool = False


class RagEvaluationResult(BaseModel):
    record_index: int
    scores: Dict[str, Optional[float]] = Field(
        description=(
            "Score per requested metric. A metric the record cannot support, or a "
            "metric that failed, is null. Failed metrics are named in metadata.metric_errors."
        ),
    )
    metadata: Dict[str, Any] = Field(default_factory=dict)


class RagEvaluationResponse(BaseModel):
    metrics: List[MetricName]
    record_count: int
    evaluator_model: str
    embeddings_model: Optional[str]
    results: List[RagEvaluationResult]
    metadata: Dict[str, Any] = Field(default_factory=dict)


Runner = Callable[[list[dict[str, Any]], list[str], dict[str, Any]], list[dict[str, Any]]]


def _unique_metrics(metrics: list[MetricName]) -> list[MetricName]:
    unique: list[MetricName] = []
    for metric in metrics:
        if metric not in unique:
            unique.append(metric)
    return unique


def _litellm_base_url() -> str:
    value = (
        os.getenv("LITELLM_BASE_URL")
        or os.getenv("OPENAI_API_BASE")
        or os.getenv("OPENAI_BASE_URL")
        or "http://litellm:4000"
    ).rstrip("/")
    if not value.endswith("/v1"):
        value = f"{value}/v1"
    return value


def _evaluation_config(request: RagEvaluationRequest) -> dict[str, Any]:
    evaluator_model = (
        request.evaluator_model
        or os.getenv("RAGAS_EVALUATOR_MODEL")
        or os.getenv("LITELLM_DEFAULT_MODEL")
        or ""
    ).strip()
    if not evaluator_model:
        raise ValueError(
            "RAGAS_EVALUATOR_MODEL or LITELLM_DEFAULT_MODEL must be set for RAG evaluation"
        )

    embeddings_model = (
        request.embeddings_model
        or os.getenv("RAGAS_EMBEDDINGS_MODEL")
        or os.getenv("LITELLM_EMBEDDING_MODEL")
        or ""
    ).strip() or None

    return {
        "llm_base_url": _litellm_base_url(),
        "llm_api_key": os.getenv("LITELLM_API_KEY") or os.getenv("OPENAI_API_KEY") or "",
        "evaluator_model": evaluator_model,
        "embeddings_model": embeddings_model,
        "raise_exceptions": request.raise_exceptions,
    }


def _runner_records(records: list[RagEvaluationRecord]) -> list[dict[str, Any]]:
    return [
        {
            "user_input": record.question,
            "response": record.answer,
            "retrieved_contexts": record.contexts,
            "reference": record.ground_truth,
        }
        for record in records
    ]


def _eligible_metrics(
    record: RagEvaluationRecord, metrics: list[MetricName]
) -> list[MetricName]:
    """Metrics a record can actually evaluate given its evidence.

    A metric whose evidence requirement the record doesn't meet is dropped
    (reported as ``not_evaluable`` / a ``None`` score by the caller) rather
    than failing the request — so a contextless graph-RAG answer can still be
    scored on ``answer_relevancy`` while ``faithfulness`` is not_evaluable.
    """
    has_context = bool(record.contexts)
    has_reference = bool(record.ground_truth)
    eligible: list[MetricName] = []
    for metric in metrics:
        needs_context, needs_reference = _METRIC_REQUIREMENTS[metric]
        if needs_context and not has_context:
            continue
        if needs_reference and not has_reference:
            continue
        eligible.append(metric)
    return eligible


def _import_failure_name(exc: ImportError) -> str:
    """The module, and on Python 3.12+ the symbol, an import failed on (#2261).

    Never ``str(exc)``: it can hold a file path."""
    module = exc.name or "unknown module"
    symbol = getattr(exc, "name_from", None)  # Python 3.12 and later
    return f"{module}.{symbol}" if symbol else module


def _metric_objects(metric_names: list[str], *, llm, embeddings):
    """Construct the requested Ragas metric instances for the pinned
    ``ragas==0.4.4`` runtime.

    The ``ragas.metrics.collections`` metrics are the *modern* metrics: they
    require an ``InstructorLLM`` (built via :func:`ragas.llms.llm_factory`),
    not the legacy ``LangchainLLMWrapper``, and they take the llm/embeddings
    at construction (a no-arg ``Metric()`` raises ``TypeError``). The class
    exported for answer-relevancy is ``AnswerRelevancy`` (``ResponseRelevancy``
    does not exist in 0.4.4 — it was the surface symptom of #596).
    """
    try:
        from ragas.metrics.collections import (
            AnswerRelevancy,
            ContextPrecision,
            ContextRecall,
            Faithfulness,
        )
    except ImportError as exc:
        raise RagEvaluationDependencyError(
            f"Ragas metric dependencies are missing or incompatible ({_import_failure_name(exc)}); "
            "install ragas==0.4.4 and langchain-community>=0.3.0,<0.4"
        ) from exc

    if "answer_relevancy" in metric_names and embeddings is None:
        raise ValueError(
            "answer_relevancy requires an embeddings model — set "
            "RAGAS_EMBEDDINGS_MODEL or LITELLM_EMBEDDING_MODEL"
        )

    def build(name: str):
        if name == "answer_relevancy":
            return AnswerRelevancy(llm=llm, embeddings=embeddings)
        if name == "faithfulness":
            return Faithfulness(llm=llm)
        if name == "context_precision":
            return ContextPrecision(llm=llm)
        if name == "context_recall":
            return ContextRecall(llm=llm)
        raise ValueError(f"Unknown Ragas metric: {name}")

    return [build(name) for name in metric_names]


async def _score_collection_metrics_async(
    records: list[dict[str, Any]], metric_objects: list[Any], *, raise_exceptions: bool
) -> list[dict[str, Any]]:
    """Run Ragas collection metrics through their modern batch API.

    ``ragas.metrics.collections`` objects are intentionally not instances of
    the legacy ``ragas.metrics.base.Metric`` protocol accepted by deprecated
    ``ragas.evaluate()``. Each collection metric instead exposes ``ascore`` and
    ``abatch_score``. Filter records to the concrete ``ascore`` signature so a
    metric never receives unrelated sample fields.
    """
    rows: list[dict[str, Any]] = [
        {"scores": {}, "metadata": {}} for _ in records
    ]
    for metric in metric_objects:
        name = str(getattr(metric, "name", "") or "")
        if not name:
            raise RagEvaluationError(
                f"Ragas collection metric {type(metric).__name__} has no name"
            )
        accepted = set(inspect.signature(metric.ascore).parameters)
        inputs = [
            {key: value for key, value in record.items() if key in accepted}
            for record in records
        ]
        try:
            results = await metric.abatch_score(inputs)
        except Exception as exc:
            if raise_exceptions:
                raise
            # The response names the failure type only: the message can carry
            # upstream hosts and provider error bodies. The cause is logged.
            logger.warning("Ragas metric %s failed: %s: %s", name, type(exc).__name__, exc)
            detail = type(exc).__name__
            for row in rows:
                row["scores"][name] = None
                row["metadata"].setdefault("metric_errors", {})[name] = detail
            continue
        if len(results) != len(records):
            raise RagEvaluationError(
                f"Ragas metric {name} returned {len(results)} result(s) "
                f"for {len(records)} record(s)"
            )
        for row, result in zip(rows, results):
            row["scores"][name] = getattr(result, "value", None)
            reason = getattr(result, "reason", None)
            if reason:
                row["metadata"].setdefault("metric_reasons", {})[name] = reason
    return rows


async def _run_ragas_evaluation_async(
    records: list[dict[str, Any]], metrics: list[str], config: dict[str, Any]
) -> list[dict[str, Any]]:
    try:
        from openai import AsyncOpenAI
        from ragas.embeddings import OpenAIEmbeddings
        from ragas.llms import llm_factory
    except ImportError as exc:
        raise RagEvaluationDependencyError(
            f"Ragas evaluation dependencies are missing or incompatible ({_import_failure_name(exc)}); "
            "install ragas==0.4.4"
        ) from exc

    # ragas 0.4.4's collections metrics require the modern InstructorLLM
    # abstraction. Build one from an OpenAI-compatible client pointed at the
    # LiteLLM gateway (the same base_url/key the legacy LangchainLLMWrapper
    # used); llm_factory wraps it into the InstructorLLM the metrics expect.
    # Keep the client, every metric call, and client shutdown on one event loop.
    # Calling each metric's synchronous ``batch_score`` wrapper would create a
    # separate loop per metric while sharing this async transport.
    async with AsyncOpenAI(
        api_key=config["llm_api_key"],
        base_url=config["llm_base_url"],
    ) as openai_client:
        llm = llm_factory(config["evaluator_model"], client=openai_client)
        embeddings = None
        if config.get("embeddings_model"):
            embeddings = OpenAIEmbeddings(
                client=openai_client,
                model=config["embeddings_model"],
            )

        return await _score_collection_metrics_async(
            records,
            _metric_objects(metrics, llm=llm, embeddings=embeddings),
            raise_exceptions=bool(config.get("raise_exceptions")),
        )


def _run_ragas_evaluation(
    records: list[dict[str, Any]], metrics: list[str], config: dict[str, Any]
) -> list[dict[str, Any]]:
    try:
        return asyncio.run(_run_ragas_evaluation_async(records, metrics, config))
    except RagEvaluationError:
        raise
    except Exception as exc:  # pragma: no cover - exercised only with live evaluator calls.
        raise _evaluation_error(exc) from exc


def _result_scores(
    row: dict[str, Any], metrics: list[MetricName], eligible: list[MetricName]
) -> dict[str, Optional[float]]:
    """Pull each requested metric's score from a runner row. Metrics that were
    not eligible for the record (not run) are ``None`` — ``not_evaluable``."""
    source = row.get("scores", row)
    eligible_set = set(eligible)
    scores: dict[str, Optional[float]] = {}
    for metric in metrics:
        if metric not in eligible_set:
            scores[metric] = None  # not_evaluable — record lacked the evidence
            continue
        value = source.get(metric)
        scores[metric] = None if value is None else float(value)
    return scores


#: Evidence-size bounds (#1167). Field-level caps bound each string, but 100
#: records x 50 contexts x 32k characters still multiplies to hundreds of
#: megabytes — these bound the whole batch and the free-form metadata, which
#: pydantic cannot size-limit structurally. Deterministic ValueError -> the
#: route's stable 400; constants, not env knobs.
RAG_EVAL_MAX_TOTAL_EVIDENCE_BYTES = 8 * 1024 * 1024
RAG_EVAL_MAX_RECORD_METADATA_BYTES = 64 * 1024


def _record_evidence_bytes(record: RagEvaluationRecord, index: int) -> int:
    metadata_bytes = len(
        json.dumps(record.metadata, ensure_ascii=False, default=str).encode("utf-8")
    )
    if metadata_bytes > RAG_EVAL_MAX_RECORD_METADATA_BYTES:
        raise ValueError(
            f"records[{index}].metadata exceeds "
            f"{RAG_EVAL_MAX_RECORD_METADATA_BYTES} bytes"
        )
    text_bytes = sum(
        len(value.encode("utf-8"))
        for value in (
            record.question,
            record.answer,
            record.ground_truth or "",
            *record.contexts,
        )
    )
    return text_bytes + metadata_bytes


def _validate_evidence_bounds(request: RagEvaluationRequest) -> None:
    total = 0
    for index, record in enumerate(request.records):
        total += _record_evidence_bytes(record, index)
        if total > RAG_EVAL_MAX_TOTAL_EVIDENCE_BYTES:
            raise ValueError(
                "evaluation request exceeds "
                f"{RAG_EVAL_MAX_TOTAL_EVIDENCE_BYTES} bytes of combined "
                f"evidence at records[{index}]"
            )


def evaluate_rag_records(
    request: RagEvaluationRequest,
    *,
    runner: Runner = _run_ragas_evaluation,
) -> RagEvaluationResponse:
    _validate_evidence_bounds(request)
    metrics = _unique_metrics(request.metrics)
    config = _evaluation_config(request)

    # Group records by their eligible-metric set so each group runs the runner
    # once with only the metrics its records can evaluate. A metric a record
    # can't support is reported as not_evaluable (None), not a request failure.
    groups: "OrderedDict[tuple[MetricName, ...], list[int]]" = OrderedDict()
    for index, record in enumerate(request.records):
        eligible = tuple(_eligible_metrics(record, metrics))
        groups.setdefault(eligible, []).append(index)

    raw_by_index: dict[int, dict[str, Any]] = {}
    eligible_by_index: dict[int, list[MetricName]] = {}
    for eligible_tuple, indices in groups.items():
        eligible = list(eligible_tuple)
        for i in indices:
            eligible_by_index[i] = eligible
        if not eligible:
            # No requested metric is evaluable for these records (e.g. only
            # context metrics requested but the record has no contexts).
            for i in indices:
                raw_by_index[i] = {}
            continue
        group_records = [request.records[i] for i in indices]
        group_rows = runner(_runner_records(group_records), eligible, config)
        for i, row in zip(indices, group_rows):
            raw_by_index[i] = row

    results = [
        RagEvaluationResult(
            record_index=index,
            scores=_result_scores(
                raw_by_index.get(index, {}), metrics, eligible_by_index[index]
            ),
            metadata=dict(raw_by_index.get(index, {}).get("metadata", {}) or {}),
        )
        for index in range(len(request.records))
    ]
    return RagEvaluationResponse(
        metrics=metrics,
        record_count=len(request.records),
        evaluator_model=config["evaluator_model"],
        embeddings_model=config.get("embeddings_model"),
        results=results,
        metadata={
            "runner": "ragas",
            "llm_base_url": config["llm_base_url"],
        },
    )
