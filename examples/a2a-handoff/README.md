# A2A handoff example

A disposable adapter that proves one authenticated agent-to-agent handoff over
[A2A](https://a2a-protocol.org/latest/specification/) 1.0 (#1223). It serves one
bounded task, `summarize`: the first three sentences of the input text, with no
model call. The result of the evaluation is in
[`docs/research/evaluations/a2a-handoff.md`](../../docs/research/evaluations/a2a-handoff.md).

This is an example, not a service. It is not in `docker-compose.yml`, not behind
Kong, and not wired into any Atlas default.

## 1. What it does

| Surface | Behaviour |
|---|---|
| `GET /.well-known/agent-card.json` | Public card. Lists `summarize`. Declares a `bearer` HTTP security scheme and `capabilities.extendedAgentCard: true`. |
| `GetExtendedAgentCard` (JSON-RPC) | Without a token: the public card. With a valid token: the extended card, which also lists the private skill `internal-audit`. |
| `SendMessage` | Needs a valid bearer token. Completes with a `summary` artifact, or ends `TASK_STATE_FAILED` if the work raises. |
| `GetTask` | Owner-checked. Another token gets `TaskNotFoundError` (`-32001`, `TASK_NOT_FOUND`). |
| `CancelTask` | Ends a working task in `TASK_STATE_CANCELED`. |

Any other JSON-RPC call without a valid token gets HTTP 401. A token that is
presented but unknown is refused the same way, even for the extended card.

Each token maps to an owner (a hash of the token, never the token itself). A
task is visible only to the owner that created it.

### 1.1. Test hook

Input that starts with `hold` parks the task in `TASK_STATE_WORKING` until it is
cancelled. The tests and the manual check use it to prove cancellation. The
example has no other way to hold a task.

## 2. Configuration

| Variable | Default | Meaning |
|---|---|---|
| `A2A_HANDOFF_TOKEN` | required | The one bearer token the adapter accepts. |
| `A2A_HANDOFF_HOST` | `127.0.0.1` | Bind address. |
| `A2A_HANDOFF_PORT` | `8765` | Bind port. |

## 3. Run it

Use a virtual environment outside the repository. The SDK pin is in
`requirements.txt`.

```bash
uv venv ~/.venvs/a2a-handoff
VIRTUAL_ENV=~/.venvs/a2a-handoff uv pip install -r examples/a2a-handoff/requirements.txt
```

Start the adapter:

```bash
A2A_HANDOFF_TOKEN=change-me python examples/a2a-handoff/adapter.py
```

Clone the official reference server to a temporary directory, outside this
repository, and start it. It serves on port 9999 and runs in the same virtual
environment:

```bash
CLONE="$(mktemp -d)/a2a-samples"
git clone --depth 1 https://github.com/a2aproject/a2a-samples "$CLONE"
cd "$CLONE/samples/python/agents/helloworld" && python __main__.py
```

Run the handoff client against both endpoints. It prints each final state and the
median round trip against a local call:

```bash
python examples/a2a-handoff/client.py \
  --adapter-url http://127.0.0.1:8765/ --adapter-token change-me \
  --helloworld-url http://127.0.0.1:9999/ --repeats 30
```

## 4. Test it

The tests skip when `a2a-sdk` is missing. Run them in the same virtual
environment. The bootstrapper `conftest.py` imports the bootstrapper package, so
install it into that environment too:

```bash
VIRTUAL_ENV=~/.venvs/a2a-handoff uv pip install -q ./bootstrapper
python -m pytest bootstrapper/tests/test_a2a_handoff_example.py -q
```

The `DeprecationWarning` about legacy A2A tracing comes from the SDK itself.

## 5. Limits

- The task store is in memory and single-process. Tasks are lost on restart.
- The reference server answers with its own fixed text. The handoff check is
  that both endpoints reach `TASK_STATE_COMPLETED`, not that their outputs match.
- Push notifications and streaming are out of scope.
- No model call, no tool permissions, no federation. Product use needs its own
  decision, owner, and review.
