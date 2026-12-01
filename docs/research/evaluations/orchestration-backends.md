# Orchestration backends: desk evaluation (#1061)

Status: desk research only. No comparison matrix and no decision. The issue is open, blocked on a deployment requirement (criterion 1). Snapshot: `develop` at `1dc548ea`, 2026-11-30.

## 1. Question and blocker

Question: does Atlas need a non-Compose orchestrator (Docker Swarm, K3s or Kubernetes, Amazon ECS), and which one, measured against a stated deployment requirement.

Blocker: the issue has no deployment requirement. Its first acceptance criterion requires a comment that names the workload and who needs it before the comparison starts. Without that, there is no workload to compare against. This document records inputs only.

## 2. Verified inventory

The ticket's counts came from broad patterns. These counts use anchored patterns on the tree at the snapshot.

| Item | Ticket | Verified | Method |
|---|---|---|---|
| `include:` fragment entries in `docker-compose.yml` | 51 | 52 | Anchored `- services/<name>/compose.yml` lines |
| Fragments with a host-gateway `extra_hosts` entry | 16 | 19 | `- "host.docker.internal:` in `services/*/compose.yml` |
| Fragments reserving GPUs | 3 | 3 | `capabilities: [gpu]` (chatterbox, docling, parakeet) |
| Manifests declaring a `*-localhost` source id | 17 | 14 | `id: <name>-localhost` in `services/*/service.yml` |
| Track entries in `bootstrapper/tracks.yml` | 7 | 7 | `- key:` lines, from line 28 |

The ticket's `localhost:` grep matched URLs and notes, not source ids, so its count of 17 is not used.

## 3. What a non-Compose backend must translate

- **`include:` merge.** Fifty-two fragments are merged by Compose's native `include:`. `docker stack deploy` does not read it.
- **Host-gateway access.** Nineteen fragments reach the host through `host.docker.internal`.
- **GPU placement.** Three fragments reserve NVIDIA devices under `deploy.resources`.
- **Host-process SOURCE variants.** Fourteen manifests can bind a container to a host process. A scheduler that places containers on any node has no equivalent.

## 4. Sourced capability reference

These are inputs for a future comparison. They are not a ranking. Cells not listed here are unverified and must not be read as absent or present.

### 4.1. Docker Swarm (`docker stack deploy`)

- Reads Compose file version 3.0 and later. A version 2.4 file fails with an unsupported-version error. The Compose Specification format is not what it reads. Source: Docker stack deploy reference, `docs.docker.com/reference/cli/docker/stack/deploy`, and Docker forum thread 134606.
- Skips keys it does not recognise and prints `Ignoring unsupported options`. The documented example is `links`. This is the silent-drop risk that criterion 3 asks the spike to rule out. Source: same reference.
- Does not build images. A build would run only on the node where the command runs. Source: same reference.
- **Unverified:** whether `extra_hosts`, `devices` and `deploy.resources` are honoured. The search did not return a page that settles it. Settle it by deploying and reading the warnings.

### 4.2. K3s

- High availability with embedded etcd needs three or more server nodes. Quorum is `(n/2)+1`. Source: SUSE-hosted K3s documentation, `documentation.suse.com/cloudnative/k3s/latest/en/datastore/ha-embedded.html`.
- **Unverified:** the official procedure for replacing a permanently failed server and removing a dead etcd member. The search returned no official page for it.

### 4.3. Amazon ECS

- GPU on EC2 capacity: a `resourceRequirements` entry of type `GPU` on the container, with `ECS_ENABLE_GPU_SUPPORT` set on the agent. Source: `docs.aws.amazon.com/AmazonECS/latest/developerguide/ecs-gpu-specifying`.
- Fractional GPU scheduling does not work on Fargate. Source: same page.
- **Unverified:** whether Fargate runs full (non-fractional) GPU tasks. The search did not settle it.

### 4.4. Amazon EKS and ECS on Fargate

Not researched in this pass. Every cell is unverified.

## 5. Acceptance status

| Criterion | Status | What is needed |
|---|---|---|
| 1. Deployment requirement on the issue | Not met | Owner comment naming the workload and who needs it |
| 2. Matrix with a filled cell per intersection | Not started; gated on 1 | Criterion 1 |
| 3. Spike survives a deliberate node loss | Not met | A live cluster and hardware, owner-provided |
| 4. Compose stays supported | Met by the full bootstrapper suite on the branch | None |
| 5. Decision names a demand threshold | Not met | Criteria 1 to 3 |
| 6. Dated documentation URL per cell | Partly met for the cells in section 4 | Search results carry no publication dates; re-read each source at execution |

## 6. Recommendation

No decision. Without a requirement, the only supported runtime is Compose, as stated in `README.md` ("one Docker Compose stack"). Revisit when the owner records a requirement on the issue.
