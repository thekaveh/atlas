# Isolated local tool execution: microsandbox (#1215)

Status: measured on one Mac, 2026-12-25. microsandbox is beta software.

## 1. Question

Can microsandbox run agent-generated code on a developer's machine without access to the host's files, credentials and network? A NO-GO also completes the evaluation. Atlas enables no code tool in either case.

## 2. Results

Setup: microsandbox 0.8.7 (release archive, checksum verified), macOS 27.0.1, Apple M2 Ultra, guest image `python:3.12-alpine`, 512 MB and 1 CPU. The host held a decoy credential file, a decoy environment variable and a listener on `127.0.0.1`. The script is `examples/sandbox-eval/hostile_fixture.py`, mounted read-only.

| Attempt | `--no-net` | Default network |
|---|---|---|
| Read the host credential file, directly or through `/proc/1/root` | Blocked | Blocked |
| Read the host's home folders | Blocked | Blocked |
| Read the host's environment variable | Blocked | Blocked |
| Connect to the host's loopback listener, by address, gateway or name | Blocked | Blocked |
| Metadata address `169.254.169.254` | Blocked | Blocked |
| Internet and DNS | Blocked | **Open** |
| Docker socket | Not present | Not present |
| Write to the read-only mount | Blocked | Blocked |

The host listener received no connection.

| Limit | Result |
|---|---|
| Memory: use 2 GB in a 512 MB sandbox | The sandbox ends with exit code 255 and no message |
| Time: `--timeout 5s` | The command ends after 6.4 s |
| Time: `--max-duration 5s` | The sandbox ends after 7.0 s |
| Processes: `--rlimit nproc=64` as root | **No effect: 500 processes started.** Linux does not apply this limit to root. |
| Processes: the same with `-u 65534` | Blocked after 63 processes |
| CPU | Limited to the one virtual CPU. Not measured under load. |

| Overhead | Value |
|---|---|
| Start, run `true`, stop | 4.5 to 8.7 s on a busy host; about 1.5 s for the first fixture runs |
| Memory of an idle sandbox | 55 MB |
| State on disk | A stopped sandbox stays until it is removed |

**Teardown.** An unrelated sandbox and the mounted folder were unchanged after all runs. Removing a single sandbox with `msb rm` is "Not run", so its effect on others is not proven.

**A false alarm.** With `--no-net`, a proxy inside the sandbox accepts every connection on port 80 and answers `403 network_policy_denied`. A test that only connects reports an escape. The script therefore reads the answer.

## 3. Supported hosts and residual limits

- **Tested:** macOS on Apple silicon. Upstream also lists Linux with KVM and Windows; neither was tested.
- **Network is open by default.** Always pass `--no-net`, then allow single targets with `--net-rule`.
- **Run as a normal user** (`-u`), or a fork bomb is limited only by the sandbox's memory.
- **Not tested:** attacks on the virtual machine monitor, side channels, writable mounts, disk-filling and snapshots.
- **Paths:** the state folder must be short. A long `MSB_HOME` fails, because macOS limits socket paths to 104 bytes.
- **TrueForge:** its pinned settings API accepts Daytona only, so microsandbox needs an adapter that does not exist. Docker Sandboxes were not evaluated.

## 4. Recommendation

**GO as the candidate for the portable tier, with conditions.** Every attempt on host credentials and denied network targets was blocked. Atlas must not enable a code tool until:

1. an adapter always sets `--no-net`, a normal user, memory and a maximum duration;
2. the same script passes on Linux with KVM;
3. the removal of one sandbox beside others is tested.
