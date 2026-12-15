# Agent-to-agent handoff evaluation (#1223)

Status: evaluated. One bounded handoff proven between the Atlas adapter (`examples/a2a-handoff/`) and the official A2A reference server, both on A2A 1.0. Base: `develop` at `05d99600`, 2026-12-15.

Verdict: GO

The verdict covers the bounded prototype only: a deterministic `summarize` task with an authenticated handoff, cancellation, interruption and artifact return. It is not a product federation decision.

## 1. Question

Whether Atlas can complete one authenticated handoff of a bounded task to an external agent over A2A, with defined cancellation, interruption and artifact return.

## 2. Protocol facts

The desk sources were secondary (vendor documentation, blogs and SDK code). The facts below were then checked against the pinned SDK (`a2a-sdk` 1.4.0) and the two running servers.

- **Agent Card.** Published at `/.well-known/agent-card.json`. Both endpoints serve it there. Older material uses `/.well-known/agent.json`, so the path changed between versions.
- **Task states.** The SDK's `TaskState` enum has nine values: `UNSPECIFIED`, `SUBMITTED`, `WORKING`, `COMPLETED`, `FAILED`, `CANCELED`, `INPUT_REQUIRED`, `REJECTED` and `AUTH_REQUIRED`. The enum has no `TRANSFERRED` state, so the community diagram that adds one is not supported by the SDK.
- **Events.** Each state change arrives as a status-update event. The handler requires the `Task` object to be emitted before any status update. The adapter does this.
- **Extended card.** `GetExtendedAgentCard` returns the authenticated card. The SDK returns it to unauthenticated callers too, so the adapter must filter it by caller (see section 5).

## 3. Atlas facts (verified at the base)

- No A2A reference existed in `services`, `bootstrapper` or `docs` before this change. Atlas exposed no agent card and had no task model for external handoff.
- The agent-adjacent services are `hermes`, `openclaw`, `trueforge` (an agent runtime with per-call approvals) and `mcp-servers`. None is documented as an A2A endpoint. The adapter is not wired into any of them, into `docker-compose.yml`, or into Kong.

## 4. Endpoints under test

| Role | Name | Version | Source |
|---|---|---|---|
| Atlas adapter | Atlas A2A handoff example | card `0.1.0`, protocol `1.0`, SDK `a2a-sdk` 1.4.0 | `examples/a2a-handoff/adapter.py` |
| Reference server | Hello World Agent | card `0.0.1`, protocol `1.0`, SDK `a2a-sdk` 1.4.0 | `a2aproject/a2a-samples` at `81e5f1b`, `samples/python/agents/helloworld` |

The two endpoints are separate implementations. The reference server is the project's own sample, not Atlas code.

## 5. Acceptance status

| Criterion | Status | Evidence |
|---|---|---|
| 1. Two independently implemented endpoints complete the same handoff | Met | Both reach `TASK_STATE_COMPLETED` on the same `SendMessage` text. Client output, 30 repeats: `adapter: TASK_STATE_COMPLETED`, `helloworld: TASK_STATE_COMPLETED`. The reference server returns its own fixed text, so the check is completion, not output match. |
| 2. Unauthorised callers cannot discover private capabilities or fetch another task's artifact | Met | `SendMessage` without a valid token returns HTTP 401, and so does an unknown token. An unauthenticated `GetExtendedAgentCard` lists only `summarize`. Another token's `GetTask` returns `TaskNotFoundError` (`-32001`). Tests: `test_unauthorized_discovery_shows_only_the_public_skill`, `test_another_owner_cannot_fetch_the_artifact`, `test_a_call_without_a_valid_token_is_refused`. |
| 3. Interruption and cancellation have defined states; GO or NO-GO with measured overhead | Met | A cancelled working task ends `TASK_STATE_CANCELED`. Work that raises ends `TASK_STATE_FAILED`. Overhead is in section 6. Tests: `test_cancel_ends_a_held_task_in_canceled`, `test_an_interrupted_task_ends_in_failed`. |

The adapter's `hold` input (a test hook) parks a task until it is cancelled. It exists only to exercise cancellation.

## 6. Measured overhead

Command: `python examples/a2a-handoff/client.py --repeats 30`, run on macOS over loopback. Each request opens its own HTTP connection.

| Path | Median round trip |
|---|---|
| Atlas adapter, `SendMessage` to `TASK_STATE_COMPLETED` | 13.0 ms |
| Reference server, `SendMessage` to `TASK_STATE_COMPLETED` | 13.0 ms |
| Local `summarize()` call | 1.5 µs |

The local call is the work alone. It is not the same operation as a handoff, so the figure bounds the protocol cost. Loopback has no network latency and no TLS, so the real cost across a network is higher.

## 7. Verdict

Verdict: GO, for the bounded prototype. Conditions:

- The task store is in memory and single-process. Tasks do not survive a restart.
- The SDK emits a legacy-tracing `DeprecationWarning` on import.
- The `hold` hook is example-only.
- Product use needs an owner, a named use case beyond this example, persistence, and a permission design (#1208). None of these is decided here.

## 8. Recommendation

Keep `examples/a2a-handoff/` as a reference example. Do not add it to the default stack, Compose, or Kong. Any product use starts as a new ticket that names the owner and use case, chooses the task store, and reviews the permission model first.
