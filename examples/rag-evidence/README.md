# RAG evidence viewer

Follow [Reusing Atlas §6.11](../../docs/operations/reusing-atlas.md#611-explaining-a-rag-answer-examplesrag-evidence) to see which chunks and sources LightRAG used for a question, and to compare two retrieval settings.

This consumer-owned starter uses only the Python standard library. It reads LightRAG's `POST /query/data` route and changes nothing. `fixtures/` holds two sample responses for the offline tests.
