# Agent-to-agent handoff: desk evaluation (#1223)

Status: desk research only. The ticket needs two independently implemented endpoints and a measured overhead. Neither exists. No adapter. Snapshot: `develop` at `1dc548ea`, 2026-11-30.

## 1. Question

Whether Atlas can complete one authenticated handoff of a bounded task to an external agent over A2A, with defined cancellation, interruption and artifact return.

## 2. Protocol facts (sourced)

The sources are secondary (vendor documentation, blogs and SDK code). Check the A2A specification before relying on a detail.

- **Agent Card.** The card is published at `/.well-known/agent-card.json` (AAIF A2A v1.0 builder guide). Older material uses `/.well-known/agent.json`, which suggests the path changed between versions.
- **Task states.** Common states are submitted, working, input-required, completed, failed, canceled and rejected. Some sources add auth-required. One source says a v1.0 task has nine states and that illegal transitions are named errors. No source gave an authoritative list of all nine, and one community diagram adds a TRANSFERRED state that other sources do not mention. It was not verified.
- **Events.** Each state transition emits a status-update event on the stream (AAIF guide, secondary).

## 3. Atlas facts (verified at the snapshot)

- No A2A reference exists in `services`, `bootstrapper` or `docs`. A word-boundary search for `a2a` returns nothing. Atlas exposes no agent card and has no task model for external handoff.
- The agent-adjacent services are `hermes`, `openclaw`, `trueforge` (an agent runtime with per-call approvals) and `mcp-servers`. None of them is documented as an A2A endpoint.

## 4. Acceptance status

| Criterion | Status | What is needed |
|---|---|---|
| 1. Two independently implemented endpoints complete the same handoff | Not run | A second, independent implementation. The desk cannot supply one. |
| 2. Unauthorised callers cannot discover private capabilities or fetch another task's artifact | Not run | An authentication design for the agent card and task store |
| 3. Interruption and cancellation have defined states; GO or NO-GO with measured overhead | Not run | The handoff prototype, plus a measurement |

The spec requires a named two-agent use case and explicit authentication before the experiment starts. The example in the ticket (a local document-summary job delegated to a lab machine) is an example, not a named owner decision.

## 5. Recommendation

No decision and no adapter. Two things are needed first: an owner-named two-agent use case, and a second independent endpoint. Without them the experiment cannot meet criterion 1.
