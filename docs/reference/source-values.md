# 10.2. SOURCE Values

## 1. Generated Source Matrix

| SOURCE | Service | Default | Values |
| --- | --- | --- | --- |
| AIRFLOW_SOURCE | airflow | disabled | container, disabled |
| ASSET_BAKER_SOURCE | asset-baker | disabled | container-cpu, disabled |
| ASSET_WORKER_SOURCE | asset-worker | disabled | container, disabled |
| BACKEND_SOURCE | backend | container | container |
| BACKUP_SOURCE | backup | disabled | container, disabled |
| BLENDER_MCP_SOURCE | blender-mcp | disabled | localhost, managed-localhost, managed-localhost-official, disabled |
| CELERY_SOURCE | celery | disabled | container, disabled |
| CLOUD_OPENAI_SOURCE | cloud-providers | disabled | enabled, disabled |
| CLOUD_ANTHROPIC_SOURCE | cloud-providers | disabled | enabled, disabled |
| CLOUD_OPENROUTER_SOURCE | cloud-providers | disabled | enabled, disabled |
| CLOUDFLARED_SOURCE | cloudflared | disabled | container, disabled |
| COMFYUI_SOURCE | comfyui | container-cpu | container-cpu, container-gpu, localhost, managed-localhost-mps, disabled |
| COMFYUI_INIT_SOURCE | comfyui | container | container, disabled |
| CRAWL4AI_SOURCE | crawl4ai | disabled | container, disabled |
| DOC_PROCESSOR_SOURCE | docling | disabled | disabled, docling-localhost, docling-container-gpu |
| FAL_SOURCE | fal | disabled | enabled, disabled |
| GRAFANA_SOURCE | grafana | disabled | container, disabled |
| HERMES_SOURCE | hermes | container | container, localhost, disabled |
| HERMES_INIT_SOURCE | hermes | container | container, disabled |
| ICEBERG_REST_SOURCE | iceberg-rest | disabled | container, disabled |
| JENKINS_SOURCE | jenkins | disabled | container, disabled |
| JUPYTERHUB_SOURCE | jupyterhub | container | container, disabled |
| KONG_API_GATEWAY_SOURCE | kong | container | container |
| LABEL_STUDIO_SOURCE | label-studio | disabled | container, disabled |
| LANGFUSE_SOURCE | langfuse | disabled | container, disabled |
| LIGHTRAG_SOURCE | lightrag | disabled | container, localhost, disabled |
| LITELLM_SOURCE | litellm | container | container |
| LLM_GRAPH_BUILDER_SOURCE | llm-graph-builder | disabled | container, disabled |
| LOCAL_DEEP_RESEARCHER_SOURCE | local-deep-researcher | container | container, disabled |
| LOCAL_LLM_ATTACH_SOURCE | local-llm-attach | disabled | localhost, disabled |
| LOKI_SOURCE | loki | disabled | container, disabled |
| MCP_SERVERS_SOURCE | mcp-servers | disabled | container, disabled |
| MINIO_SOURCE | minio | container | container, disabled |
| MINIO_INIT_SOURCE | minio | container | container, disabled |
| MLFLOW_SOURCE | mlflow | disabled | container, disabled |
| N8N_SOURCE | n8n | container | container, disabled |
| N8N_INIT_SOURCE | n8n | container | container, disabled |
| NEO4J_GRAPH_DB_SOURCE | neo4j | container | container, localhost, disabled |
| LLM_PROVIDER_SOURCE | ollama | ollama-container-cpu | ollama-container-cpu, ollama-container-gpu, ollama-localhost, none |
| OPEN_WEB_UI_SOURCE | open-webui | container | container, disabled |
| OPENCLAW_SOURCE | openclaw | disabled | disabled, container, localhost |
| OPENCLAW_INIT_SOURCE | openclaw | container | container, disabled |
| OTEL_COLLECTOR_SOURCE | otel-collector | disabled | container, disabled |
| STT_PROVIDER_SOURCE | parakeet | speaches-container-cpu | speaches-container-cpu, speaches-container-gpu, parakeet-container-gpu, parakeet-localhost, whisper-cpp-localhost, disabled |
| PROMETHEUS_SOURCE | prometheus | disabled | container, disabled |
| RAY_SOURCE | ray | disabled | ray-container-cpu, ray-container-gpu, disabled |
| REDIS_SOURCE | redis | container | container |
| REDPANDA_SOURCE | redpanda | disabled | container, disabled |
| SEARXNG_SOURCE | searxng | container | container, disabled |
| SPARK_SOURCE | spark | disabled | container, disabled |
| SPEECH_GATE_SOURCE | speech-gate | container | container, disabled |
| SUPABASE_DB_SOURCE | supabase | container | container |
| SUPABASE_DB_INIT_SOURCE | supabase | container | container |
| SUPABASE_META_SOURCE | supabase | container | container, disabled |
| SUPABASE_STORAGE_SOURCE | supabase | container | container, disabled |
| SUPABASE_AUTH_SOURCE | supabase | container | container, disabled |
| SUPABASE_API_SOURCE | supabase | container | container, disabled |
| SUPABASE_REALTIME_SOURCE | supabase | container | container, disabled |
| SUPABASE_STUDIO_SOURCE | supabase | container | container, disabled |
| SUPAVISOR_SOURCE | supavisor | disabled | container, disabled |
| TEI_RERANKER_SOURCE | tei-reranker | disabled | container-cpu, container-gpu, localhost, disabled |
| TEMPO_SOURCE | tempo | disabled | container, disabled |
| TIKA_SOURCE | tika | disabled | container, tika-localhost, disabled |
| TRINO_SOURCE | trino | disabled | container, disabled |
| TRUEFORGE_SOURCE | trueforge | disabled | container, disabled |
| TTS_PROVIDER_SOURCE | tts-provider | speaches-container-cpu | speaches-container-cpu, speaches-container-gpu, chatterbox-container-gpu, chatterbox-localhost, disabled |
| VERBA_SOURCE | verba | disabled | container, disabled |
| VLLM_METAL_SOURCE | vllm-metal | disabled | managed-localhost, disabled |
| WEAVIATE_SOURCE | weaviate | container | container, localhost, disabled |
| WEAVIATE_INIT_SOURCE | weaviate | container | container, disabled |
| MULTI2VEC_CLIP_SOURCE | weaviate | container-cpu | container-cpu, container-gpu, disabled |
| ZEPPELIN_SOURCE | zeppelin | disabled | container, disabled |
