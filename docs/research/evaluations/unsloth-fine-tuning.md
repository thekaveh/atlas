# Unsloth as a fine-tuning service: desk evaluation (#937)

Status: desk research only. No service manifest, no container, no machine run. Every hardware, prototype and #1058-dependent check is "Not run". Snapshot: `develop` at `a686b1b6`, 2026-12-14.

## 1. Question

Should Atlas add Unsloth as a fine-tuning service, disabled by default, with `localhost`, `managed-localhost` and `container-gpu` sources? The answer is GO, NO-GO or DEFER.

## 2. Answers to the five open decisions

The archived study lists five open decisions at `docs/superpowers/specs/2026-08-11-unsloth-service-feasibility.md:164-170`. Its own text says nothing landed from it. The answers below are desk defaults, and each one names its evidence.

1. **Admission control.** Phase 0 admission control (#1058) is a prerequisite for any training run. Evidence: #1058 is still open, and the study's §8 phasing puts admission first. Only the reservation-refusal check needs #1058 at run time; the desk answer does not.
2. **Who owns the job.** Studio owns the job, not Atlas. Evidence: the security page for Studio, which describes Studio as the process that runs training and serves the UI (see §3, row C).
3. **Tools.** Tools stay off. Evidence: the security page says web search, Python and terminal execution are on by default and run as the operating system user. Without `--disable-tools`, a reachable Studio hands code execution to anyone with its API key (see §3, row C).
4. **`container-gpu`.** No `container-gpu` source until a consumer has the hardware. Evidence: the study's §8 Phase 4 places the GPU container last. Atlas has no GPU training consumer declared in a track today.
5. **Track membership.** `ml-eng` only. Evidence: `bootstrapper/tracks.yml:52` lists the training tooling there and no fine-tuning service (see §3, row B).

## 3. Upstream facts re-checked

Re-checked on 2026-12-25 against the release [`v0.1.942-beta`](https://github.com/unslothai/unsloth/releases/tag/v0.1.942-beta), published 2026-12-24 (commit `597479b3`). Every link names that tag, so the text cannot change under it. Nothing was installed or run.

| Claim | Source | Release tag | Date | Finding |
|---|---|---|---|---|
| A. macOS training is supported | [README, line 86](https://github.com/unslothai/unsloth/blob/v0.1.942-beta/README.md?plain=1#L86) and [line 89](https://github.com/unslothai/unsloth/blob/v0.1.942-beta/README.md?plain=1#L89) | [`v0.1.942-beta`](https://github.com/unslothai/unsloth/releases/tag/v0.1.942-beta) | 2026-12-24 | The README lists macOS as a supported platform and names MLX among the models it can "run and train". It gives no memory need or speed for training on a Mac. |
| B. Docker image platforms (`unsloth/unsloth`) | [Docker Hub tags](https://hub.docker.com/r/unsloth/unsloth/tags) | `v0.1.942-beta`, index `sha256:9edfdc02…84de` | 2026-12-24 | The index holds `linux/amd64` and `linux/arm64`. So does `latest`. The earlier note that arm64 was still planned was wrong. |
| C. Default bind is `127.0.0.1`; tools are on by default | [`unsloth_cli/commands/studio.py`, line 1914](https://github.com/unslothai/unsloth/blob/v0.1.942-beta/unsloth_cli/commands/studio.py#L1914), [`studio/backend/run.py`, line 2626](https://github.com/unslothai/unsloth/blob/v0.1.942-beta/studio/backend/run.py#L2626) and [README, line 213](https://github.com/unslothai/unsloth/blob/v0.1.942-beta/README.md?plain=1#L213) | [`v0.1.942-beta`](https://github.com/unslothai/unsloth/releases/tag/v0.1.942-beta) | 2026-12-24 | Both the command and the server default to host `127.0.0.1`. The README says "Server-side tools are on by default" and names `--disable-tools`. `--secure` and `--cloudflare` add a public path. The README's `docker run` example publishes the port on every address. |
| D. Licence split: Apache-2.0 core, AGPL-3.0 Studio | [README, line 428](https://github.com/unslothai/unsloth/blob/v0.1.942-beta/README.md?plain=1#L428), whole files [`LICENSE`](https://github.com/unslothai/unsloth/blob/v0.1.942-beta/LICENSE) and [`studio/LICENSE.AGPL-3.0`](https://github.com/unslothai/unsloth/blob/v0.1.942-beta/studio/LICENSE.AGPL-3.0) | [`v0.1.942-beta`](https://github.com/unslothai/unsloth/releases/tag/v0.1.942-beta) | 2026-12-24 | Confirmed from the licence files. The core package is Apache-2.0. Unsloth Studio and Unsloth Desktop are AGPL-3.0. |

`UNSLOTH_STUDIO_DISABLE_PUBLIC_CHECK` is not a security setting. It skips a reachability probe on wildcard binds, and that probe contacts `ifconfig.me` and `check-host.net`. The security page documents this.

## 4. Posture a future service needs

- Loopback bind only. No Kong route, because a route would publish host code execution.
- Tools disabled (`--disable-tools`).
- No `--secure` and no `--cloudflare`. Atlas already owns a tunnel (`services/cloudflared/service.yml`), so a second egress path would be unreviewed.
- `UNSLOTH_STUDIO_DISABLE_PUBLIC_CHECK=1`, so no outbound probe runs.
- The admin password comes from `KeyGenerator` (`bootstrapper/utils/key_generator.py:42`) through an environment variable, never a literal.

## 5. Stop behaviour for an in-flight job

`./stop.sh` never terminates a managed host from a project-scoped stop. `report_managed_hosts_left_running` (`bootstrapper/stop.py:415`) only reports it and points the operator at the explicit opt-in (#655). Studio is a host process, so it should follow that pattern: report it as running and do not stop it. This is a design reading of the code, not a test. No job was started to confirm it.

## 6. Acceptance status

| Check | Status | Missing prerequisite |
|---|---|---|
| Train, export and reload on one named machine | Not run | A named machine (owner step 1). |
| Held-out comparison with the #1196 harness | Not run | A trained model to compare. |
| Refusal while a #1058 reservation exists | Not run | #1058 admission control. |
| GGUF served through Ollama or vLLM Metal and answered through LiteLLM | Not run | A trained GGUF model and a running backend. |

## 7. Unverified items carried from the study

These four items from the archived study remain unverified:

- MLflow autologging.
- Real training memory.
- Disabling the container's Jupyter.
- A non-interactive Studio API key for LiteLLM.

## 8. Recommendation

**DEFER.** The desk study finds no reason for NO-GO, since the security posture is manageable on loopback with tools off. It cannot support GO. Three things are missing: a named hardware machine, admission control (#1058), and a measured run. Revisit after #1058 lands and a machine is named.
