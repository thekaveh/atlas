"""Show which chunks and sources LightRAG used for a question.

Run it as described in docs/operations/reusing-atlas.md (section 6.11).
It uses only the standard library and calls only LightRAG's read-only query
routes. A value that LightRAG does not return is recorded as "unavailable".
"""

import argparse
import json
import os
import sys
import urllib.error
import urllib.request

SCHEMA = "atlas.rag-evidence/1"
UNAVAILABLE = "unavailable"
DATA_PATH = "/query/data"
PROMPT_PATH = "/query"
MODES = ("local", "global", "hybrid", "naive", "mix")  # "bypass" retrieves nothing
DEFAULTS = {"mode": "mix", "top_k": 10, "chunk_top_k": 5, "enable_rerank": False}


class EvidenceError(RuntimeError):
    """The query failed; the message is safe to print."""


def http_client(base_url, key=None, timeout=300):
    """``call(path, body) -> (status | None, payload)``; None when unreachable."""

    def call(path, body):
        headers = {"Content-Type": "application/json"}
        if key:
            headers["X-API-Key"] = key
        request = urllib.request.Request(base_url.rstrip("/") + path, json.dumps(body).encode(), headers)
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return response.status, _json(response.read())
        except urllib.error.HTTPError as exc:
            return exc.code, {}
        except OSError:
            return None, {}

    return call


def _json(raw):
    try:
        value = json.loads(raw or b"{}")
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def _post(call, path, body):
    status, payload = call(path, body)
    if status is None:
        raise EvidenceError("LightRAG is unreachable")
    if status != 200:
        raise EvidenceError(f"LightRAG answered HTTP {status} on {path}")
    return payload


# ─── Record ──────────────────────────────────────────────────────────


def normalize_chunks(payload):
    """LightRAG's chunks in retrieval order, each with its source or "unavailable"."""
    data = payload.get("data") or {}
    sources = {ref["reference_id"]: ref.get("file_path") for ref in data.get("references") or []
               if ref.get("reference_id")}
    return [_chunk_record(rank, chunk, sources) for rank, chunk in enumerate(data.get("chunks") or [], start=1)]


def _chunk_record(rank, chunk, sources):
    return {
        "rank": rank,
        "reference_id": chunk.get("reference_id") or UNAVAILABLE,
        "chunk_id": chunk.get("chunk_id") or UNAVAILABLE,
        "source": sources.get(chunk.get("reference_id")) or UNAVAILABLE,
        "content": chunk.get("content") or "",
        "score": UNAVAILABLE,
        "score_origin": UNAVAILABLE,
        "page": UNAVAILABLE,
    }


def bound(chunks, limits):
    """Apply the output limits. ``limits`` has max_chunks and max_chars."""
    kept = [{**chunk, "content": chunk["content"][: limits.max_chars]} for chunk in chunks[: limits.max_chunks]]
    cut = len(chunks) > len(kept) or any(len(c["content"]) > limits.max_chars for c in chunks[: len(kept)])
    return kept, cut


def retrieve(call, query, settings):
    payload = _post(call, DATA_PATH, {"query": query, **settings})
    if payload.get("status") != "success":
        raise EvidenceError(f"LightRAG found nothing to explain: {payload.get('message') or 'no message'}")
    return normalize_chunks(payload)


def explain(call, query, settings, limits):
    """The evidence record for one query under one group of settings."""
    chunks = retrieve(call, query, settings)
    kept, cut = bound(chunks, limits)
    record = {"schema": SCHEMA, "query": query, "settings": settings,
              "retrieved_chunks": len(chunks), "truncated": cut, "chunks": kept}
    if limits.final_prompt:
        answer = _post(call, PROMPT_PATH, {"query": query, **settings, "only_need_prompt": True})
        record["final_prompt"] = answer.get("response") or UNAVAILABLE
    return record


def _key(chunk):
    return chunk["chunk_id"] if chunk["chunk_id"] != UNAVAILABLE else (chunk["source"], chunk["content"])


def _compared(chunk, rank_a, rank_b):
    row = {name: value for name, value in chunk.items() if name != "rank"}
    change = rank_a - rank_b if rank_a and rank_b else None
    return {**row, "rank_a": rank_a, "rank_b": rank_b, "change": change}


def compare(call, query, pair, limits):
    """One query under two groups of settings, with each chunk's rank in both."""
    run_a, run_b = (retrieve(call, query, settings) for settings in pair)
    ranks_a, ranks_b = ({_key(chunk): chunk["rank"] for chunk in run} for run in (run_a, run_b))
    # A's order first, then the chunks that only B returned.
    chunks = run_a + [chunk for chunk in run_b if _key(chunk) not in ranks_a]
    kept, cut = bound(chunks, limits)
    keys = [_key(chunk) for chunk in chunks]
    rows = [_compared(chunk, ranks_a.get(key), ranks_b.get(key)) for key, chunk in zip(keys, kept)]
    record = {"schema": SCHEMA, "query": query, "settings": {"a": pair[0], "b": pair[1]},
              "retrieved_chunks": {"a": len(run_a), "b": len(run_b)}, "truncated": cut, "chunks": rows}
    if ranks_a == ranks_b and pair[0]["enable_rerank"] != pair[1]["enable_rerank"]:
        record["note"] = ("Both orders are equal. Either reranking changed nothing, or no reranker is active: "
                          "LightRAG then keeps the order and only logs a warning.")
    return record


# ─── Output ──────────────────────────────────────────────────────────


def _one_line(text):
    return " ".join(text.split())


def render(record):
    lines = [f"query: {record['query']}", f"settings: {json.dumps(record['settings'], sort_keys=True)}"]
    for chunk in record["chunks"]:
        if "rank" in chunk:
            head = f"{chunk['rank']}. [{chunk['reference_id']}] {chunk['source']}"
        else:
            change = {None: "only in one run", 0: "same"}.get(chunk["change"], f"{chunk['change'] or 0:+d}")
            head = f"A {chunk['rank_a'] or '-'}  B {chunk['rank_b'] or '-'}  ({change})  {chunk['source']}"
        lines += [f"{head}  score: {chunk['score']}  page: {chunk['page']}", f"   {_one_line(chunk['content'])}"]
    if not record["chunks"]:
        lines.append("LightRAG returned no chunks for this question")
    if record["truncated"]:
        lines.append("output truncated: raise --max-chunks or --max-chars to see the rest")
    if "note" in record:
        lines.append(record["note"])
    if "final_prompt" in record:
        lines += ["final prompt:", record["final_prompt"]]
    return "\n".join(lines)


def parse_setting(text):
    """``KEY=VAL`` for one of the four settings, as ``(key, value)``."""
    key, _, value = text.partition("=")
    if key == "mode" and value in MODES:
        return key, value
    if key in ("top_k", "chunk_top_k") and value.isdecimal() and int(value) > 0:
        return key, int(value)
    if key == "enable_rerank" and value in ("true", "false", "on", "off"):
        return key, value in ("true", "on")
    raise argparse.ArgumentTypeError(
        f"{text!r}: use mode=<{'|'.join(MODES)}>, top_k=N, chunk_top_k=N or enable_rerank=on|off")


def _positive(text):
    if not text.isdecimal() or int(text) < 1:
        raise argparse.ArgumentTypeError("use a whole number of 1 or more")
    return int(text)


def _parser():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    one = commands.add_parser("explain", help="show the evidence for one question")
    one.add_argument("--mode", choices=MODES, default=DEFAULTS["mode"])
    one.add_argument("--top-k", type=_positive, default=DEFAULTS["top_k"])
    one.add_argument("--chunk-top-k", type=_positive, default=DEFAULTS["chunk_top_k"])
    one.add_argument("--rerank", choices=("on", "off"), default="off")
    one.add_argument("--final-prompt", action="store_true", help="add the prompt LightRAG would send to the model")
    two = commands.add_parser("compare", help="compare one question under two settings")
    for name in ("--a", "--b"):
        two.add_argument(name, type=parse_setting, action="append", default=[], metavar="KEY=VAL")
    two.set_defaults(final_prompt=False)
    for command in (one, two):
        command.add_argument("query", help="a question of 3 characters or more")
        command.add_argument("--lightrag-url", default=os.environ.get("LIGHTRAG_URL"))
        command.add_argument("--max-chunks", type=_positive, default=20)
        command.add_argument("--max-chars", type=_positive, default=500)
        command.add_argument("--json", action="store_true", help="print the record as JSON")
    return parser


def main(argv=None, call=None):
    parser = _parser()
    args = parser.parse_args(argv)
    if len(args.query.strip()) < 3:
        parser.error("LightRAG needs a question of 3 characters or more")
    if call is None and not args.lightrag_url:
        parser.error("set LIGHTRAG_URL or pass --lightrag-url")
    call = call or http_client(args.lightrag_url, os.environ.get("LIGHTRAG_API_KEY"))
    try:
        if args.command == "compare":
            record = compare(call, args.query, [{**DEFAULTS, **dict(s)} for s in (args.a, args.b)], args)
        else:
            settings = {"mode": args.mode, "top_k": args.top_k, "chunk_top_k": args.chunk_top_k,
                        "enable_rerank": args.rerank == "on"}
            record = explain(call, args.query, settings, args)
    except EvidenceError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(record, indent=2, ensure_ascii=False) if args.json else render(record))
    return 0


if __name__ == "__main__":
    sys.exit(main())
