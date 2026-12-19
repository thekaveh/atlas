# Multi-stack federation contract (#1062)

Status: design only. No transport code, no enrollment tool, no credentials. Snapshot: `develop` at `478a718f`, 2026-12-14. The contract covers one federated unit: the `tei-reranker` capability.

## 1. Scope and decision

A second machine can join a stack only as a **capability worker**: a node that runs one capability and nothing else. The first unit is `tei-reranker` (`services/tei-reranker/`, source `container-cpu`). It needs no GPU, no database and no user interface. Its input is a query and a list of passages. Its output is a JSON score list, and the contract treats that list as an artifact.

The coordinating stack owns every job's state. The remote node owns only the running work. Database replication is forbidden: no federated node holds a copy of the stack's database, and no node writes to it.

Rejected:
- `docling` as the first unit. Its sources are `docling-container-gpu` and `docling-localhost`, so a private node would need a GPU.
- A second full stack. It forces database replication, which this contract forbids.

## 2. Capability record

Each node publishes one capability record. The fields are:

| Field | Type | Meaning |
|---|---|---|
| `contract_version` | string | Protocol version. This document defines `1`. |
| `node_id` | string | Stable identifier chosen at enrollment. |
| `capability` | string | The capability name, for example `tei-reranker`. |
| `capability_version` | string | Version of the capability the node runs. |
| `support_tier` | enum | One of `stable`, `experimental`, `community`, `unsupported`, as defined by `bootstrapper/schemas/service.schema.json`. |
| `lease_expires_at` | timestamp | The record is void after this time. |

The record advertises no credentials and no internal control port. A peer learns the capability and its version. It learns nothing about how to authenticate or where the node's management interface is.

## 3. Enrollment, revocation and lease expiry

1. Enrollment: an operator on the coordinating stack issues the node an identity and a lease. The node cannot enroll itself.
2. A node is accepted only while its enrollment is valid and its lease has not expired.
3. Revocation: the operator revokes an enrollment. A revoked node is rejected at once, whatever its lease says.
4. Lease expiry: a lease is renewed by the node. When `lease_expires_at` passes, the coordinating stack stops sending work to that node and rejects its results.
5. Discovery confers no authorization. A node that is visible on the network is not trusted for that reason alone.

## 4. Artifact reference

A result that a node returns is an artifact reference. Every reference has four required fields:

- `uri`: where the artifact is.
- `sha256`: the digest of the artifact content.
- `expires_at`: after this time the reference is void.
- `authorization`: the grant that allows the coordinating stack to fetch it.

A reference missing any of the four is rejected.

## 5. Rejection table

Each case has one result. A rejected case names its reason.

| Case | Result |
|---|---|
| unauthorized | rejected: unauthorized. No valid enrollment exists for the peer. |
| revoked | rejected: revoked. The enrollment was revoked. |
| expired | rejected: expired. The lease has passed `lease_expires_at`. |
| version-incompatible | rejected: version-incompatible. `contract_version` is not `1`. |

## 6. Timeout after a possible acceptance

A request can time out after the node has already accepted it. The coordinating stack must not retry blindly, because the node may already run the job.

```text
  [queued] --send--> [sent] --accepted-by-node--> [running] --result--> [done]
                       |                              |
                       +--timeout (acceptance unknown)|
                                  |                   |
                                  v                   v
                         [reconcile] --query job id--> [running] | [done] | [not-found]
                                                                    |
                                              [not-found] --> [queued] (safe to retry)
```

Reconciliation rule: after a timeout, the coordinating stack queries the remote job by its id before any retry. It retries only when the remote reports `not-found`. An accepted job is awaited, never resent.

## 7. Job-state ownership

- The coordinating stack is the single owner of every job's state. No other node writes to it.
- The remote node owns only the running work and its own results until they are fetched.
- Database replication is forbidden. A federated node never receives a copy of the stack's database, and never writes to it.

## 8. Open items

- The transport and its encryption are not specified here. A later ticket must define the authenticated, encrypted channel before any code ships.
- Enrollment and revocation tooling are not designed here.
- Whether `docling` can later become a unit depends on a non-GPU variant that does not exist yet.

## 9. Verification

The contract is checked by `bootstrapper/tests/test_federation_contract.py` against the fixtures in `bootstrapper/tests/fixtures/federation/cases.json`. The test parses the rejection table in this document and asserts that each fixture gives its expected result.
