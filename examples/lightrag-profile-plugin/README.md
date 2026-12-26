# LightRAG query profiles as chat models

This reference plugin serves each LightRAG query profile that sets `litellm_alias` as a chat model. LiteLLM sends the alias to the Backend, and the plugin asks LightRAG with that profile's settings. It follows the contract in [Consumer manifest §12](../../docs/reference/consumer-manifest.md#12-lightrag_query_profiles). Copy `rag_profiles/` into your own plugin folder.

**`auth: open` leaves `/chat` without authentication.** Generated alias rows send a dummy key, so no other mode works. Keep `HOST_BIND_IP` at its loopback default.

Declare the plugin, the overlay and the profile in your manifest:

```yaml
# atlas.consumer.yml
name: my-project
backend_plugins: [./plugins]            # holds rag_profiles/
compose_overlays: [compose/backend.yml]
lightrag_query_profiles:
  version: 1
  profiles:
    - name: my-project-graph
      mode: mix
      litellm_alias: my-graph           # the model name in Open WebUI
```

```yaml
# compose/backend.yml
services:
  backend:
    volumes:
      - ${BACKEND_PLUGINS_DIR}:/app/plugins:ro
    environment:
      BACKEND_PLUGINS_DIR: /app/plugins
      PROFILE_PLUGIN_CONSUMER: my-project   # the manifest's `name`
```

| Variable | Meaning |
|---|---|
| `PROFILE_PLUGIN_CONSUMER` | Your consumer name. The plugin answers 404 for the profiles of other consumers. |
| `LIGHTRAG_QUERY_PROFILES_FILE` | The profile registry. Atlas sets it. |

- The plugin sends only the last user message. LightRAG gets no chat history.
- A streamed reply arrives in one piece, after LightRAG has finished.
- Token counts read 0, because LightRAG does not return them.
