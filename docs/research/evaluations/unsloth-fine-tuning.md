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

Each claim gives the source and what it shows. The search did not return a release tag or a release date for any of the four claims, so the tag and date are recorded as "not verified".

| Claim | Source | Release tag | Date | Finding |
|---|---|---|---|---|
| A. macOS training is supported | [Unsloth Studio docs](https://unsloth.ai/docs/new/studio.md) | not verified | not verified | The current docs list training on Mac next to MLX and GGUF inference. Older cached copies say Mac support is "coming soon", so they are stale. |
| B. Docker image platforms (`unsloth/unsloth`) | [Docker Hub namespace](https://hub.docker.com/u/unsloth) | not verified | not verified | The official tag list was not reached. A third-party Blackwell build says arm64 is still planned. Confirm with `docker buildx imagetools inspect unsloth/unsloth`. |
| C. Default bind is `127.0.0.1`; tools are on by default | [Studio security page](https://unsloth.ai/docs/new/studio/security.md) and the [project README](https://github.com/unslothai/unsloth) | not verified | not verified | Studio binds to loopback by default. Tools are on by default and run as the OS user. `--secure` and `--cloudflare` add a public path. |
| D. Licence split: Apache-2.0 core, AGPL-3.0 Studio | [DeepWiki summary](https://deepwiki.com/unslothai/unsloth) and the French docs FAQ | not verified | not verified | Two secondary sources agree. The official `LICENSE` files were not read, and mirrors disagree on repo metadata. |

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
