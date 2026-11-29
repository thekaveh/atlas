"""Containers of one compose project, and the host ports they publish.

``docker compose down`` covers only the services of the active profiles, so a
profiled container can survive it and keep its published port. The stop sweep
and the start's port gate both work from the compose project label and the
``docker ps`` port column. Every call here is plain ``docker``, and nothing is
stopped or removed unless its project label matches.
"""

from __future__ import annotations

import re
import subprocess
from typing import Callable, Iterable, Optional

PROJECT_LABEL = "com.docker.compose.project"
# A published host port in `docker ps` output: "0.0.0.0:63519->8000/tcp",
# "[::]:63000-63002->8000-8002/tcp". Group 1 is the first port, group 2 the
# end of a range.
_PUBLISHED_HOST_PORT = re.compile(r":(\d+)(?:-(\d+))?->")


def docker_run(args: list[str], timeout: float = 30.0) -> tuple[int, str, str]:
    """Run ``docker <args>``; return (returncode, stdout, stderr).

    A docker binary that cannot run reports returncode -1 rather than raising,
    so callers decide what an unknown answer means.
    """
    try:
        proc = subprocess.run(
            ["docker", *args], capture_output=True, text=True, encoding="utf-8",
            errors="replace", timeout=timeout, check=False, stdin=subprocess.DEVNULL,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return -1, "", str(exc)
    return proc.returncode, proc.stdout, proc.stderr


def published_host_ports(ports_text: str) -> set[int]:
    """Host ports a `docker ps` Ports column publishes."""
    ports: set[int] = set()
    for first, last in _PUBLISHED_HOST_PORT.findall(ports_text):
        ports.update(range(int(first), int(last or first) + 1))
    return ports


def port_owner_problem(holders: set[str], project_ids: set[str]) -> str:
    """Why a port's publishers do not belong only to this project, or ''."""
    if not holders:
        return "held by something other than a running Docker container"
    if not holders <= project_ids:
        return "published by a container outside this project"
    return ""


def project_containers(
    project: str, *, running_only: bool = False
) -> Optional[list[tuple[str, str]]]:
    """(id, name) of every container with this project's compose label,
    stopped and profiled ones included unless ``running_only``. None when
    docker could not list them."""
    args = ['ps', '--no-trunc', '--filter', f'label={PROJECT_LABEL}={project}',
            '--format', '{{.ID}}\t{{.Names}}']
    if not running_only:
        args.insert(1, '-a')
    returncode, stdout, _stderr = docker_run(args)
    if returncode != 0:
        return None
    rows = [line.partition('\t') for line in stdout.splitlines()]
    return [(cid, name) for cid, _sep, name in rows if cid]


def remove_project_leftovers(project: str, emit: Callable[[str], None]) -> int:
    """Stop and remove this project's containers that ``down`` left behind.

    Only containers carrying this project's compose label are listed, so
    another project's or an unlabelled container is never touched. The final
    listing is the verdict: a container that still exists after the removal
    attempts fails the stop. Returns 0 when none remain, otherwise 1.
    """
    leftovers = project_containers(project)
    if leftovers is None:
        emit(
            f"❌ Could not list the containers of project {project} after "
            "docker compose down, so their removal is not confirmed. Check "
            "Docker, then run the stop again."
        )
        return 1
    if not leftovers:
        return 0

    names = ", ".join(name for _cid, name in leftovers)
    emit(
        f"    - {len(leftovers)} container(s) of project {project} survived "
        f"compose down (profiled services are outside its default scope): "
        f"{names}. Stopping and removing them."
    )
    failures = _stop_and_remove(leftovers)

    remaining = project_containers(project)
    if remaining is None:
        emit(
            f"❌ Could not re-list the containers of project {project} after "
            "removing its leftovers, so their removal is not confirmed."
        )
        return 1
    if remaining:
        _report_unremoved(project, remaining, failures, emit)
        return 1
    return 0


def _stop_and_remove(containers: list[tuple[str, str]]) -> list[str]:
    """Stop, then remove, each container; return the details of removals
    that failed. The caller's re-listing is the verdict, not these."""
    failures: list[str] = []
    for cid, name in containers:
        _rc, _out, stop_err = docker_run(['stop', cid], timeout=120)
        rc, _out, rm_err = docker_run(['rm', cid], timeout=60)
        if rc != 0:
            detail = (rm_err or stop_err).strip() or "docker rm failed"
            failures.append(f"{name}: {detail}")
    return failures


def _report_unremoved(
    project: str,
    remaining: list[tuple[str, str]],
    failures: list[str],
    emit: Callable[[str], None],
) -> None:
    left = ", ".join(name for _cid, name in remaining)
    emit(
        f"❌ {len(remaining)} container(s) of project {project} could not "
        f"be removed: {left}. The stack is partly stopped. Remove them "
        "with docker rm -f <id>, then run the stop again."
    )
    for failure in failures:
        emit(f"    {failure}")


def project_port_holders(project: str, ports: Iterable[int]) -> dict[int, str]:
    """Why each port cannot be attributed to this project's containers.

    Returns ``{port: reason}`` for every requested host port that is not
    published only by running containers of this project. An empty dict means
    a stop of this project frees every one of them. A port held by no
    container, by a container of another project, or with docker unable to say
    (ambiguous) is reported, so the caller aborts before stopping.
    """
    wanted = sorted({int(port) for port in ports})
    if not wanted:
        return {}
    mine = project_containers(project, running_only=True)
    publishers, detail = _running_host_port_publishers()
    if mine is None or publishers is None:
        detail = detail or "docker could not list the project's containers"
        return {
            port: f"unverifiable: docker could not list containers ({detail})"
            for port in wanted
        }
    mine_ids = {cid for cid, _name in mine}
    reasons: dict[int, str] = {}
    for port in wanted:
        problem = port_owner_problem(publishers.get(port, set()), mine_ids)
        if problem:
            reasons[port] = problem
    return reasons


def _running_host_port_publishers() -> tuple[Optional[dict[int, set[str]]], str]:
    """({host port: ids of running containers publishing it}, ""), or
    (None, reason) when docker cannot list the containers."""
    returncode, stdout, stderr = docker_run(
        ['ps', '--no-trunc', '--format', '{{.ID}}\t{{.Ports}}']
    )
    if returncode != 0:
        return None, stderr.strip() or "docker ps failed"
    publishers: dict[int, set[str]] = {}
    for line in stdout.splitlines():
        cid, _sep, ports_text = line.partition('\t')
        for port in published_host_ports(ports_text):
            publishers.setdefault(port, set()).add(cid)
    return publishers, ""
