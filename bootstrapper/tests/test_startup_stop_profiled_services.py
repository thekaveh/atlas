"""A start that stops the previous instance must not strand part of the stack.

Incident 2026-11-28: `./start.sh --no-tui --skip-hosts` on a live stack ran
`docker compose down --remove-orphans`, which does not reach profiled services.
atlas-speaches (profiles speaches-cpu and speaches-gpu) survived, kept its
published port, and the port re-check aborted the start after every other
container had already stopped.

These tests drive the real DockerManager and AtlasStarter against a fake Docker
daemon, so nothing reaches the host daemon.
"""
from __future__ import annotations

from core.docker_manager import DockerManager
from start import AtlasStarter

PROJECT_LABEL = "com.docker.compose.project"
LABEL_FILTER = f"label={PROJECT_LABEL}=atlas"

BACKEND = {"id": "be1", "name": "atlas-backend", "project": "atlas", "ports": (63000,)}
SPEACHES = {
    "id": "sp1", "name": "atlas-speaches", "project": "atlas",
    "profiled": True, "ports": (63519,),
}


class FakeDaemon:
    """Answers the `docker` verbs that stop_services and port attribution use.

    A container is a dict: id, name, project (None = no compose label), running,
    profiled (not started by a plain `compose down`), ports (host ports it
    publishes while running), volumes (named volumes it mounts) and refuse_rm
    (its removal fails). `volumes` is the set of project volumes that exist.
    """

    def __init__(self, containers):
        self.containers = {
            c["id"]: {
                "running": True, "profiled": False, "ports": (), "volumes": (), "refuse_rm": False, **c,
            }
            for c in containers
        }
        self.volumes: set[str] = set()
        self.calls: list[list[str]] = []

    def compose_down(self, project: str) -> None:
        """`compose down` removes the active services only: profiled ones survive."""
        for cid, container in list(self.containers.items()):
            if container["project"] == project and not container["profiled"]:
                del self.containers[cid]

    def __call__(self, args, timeout=30.0):
        self.calls.append(list(args))
        handler = {
            "ps": self._ps, "stop": self._stop, "rm": self._rm,
            "inspect": self._inspect, "volume": self._volume,
        }.get(args[0])
        if handler is None:
            raise AssertionError(f"unexpected docker call: {args}")
        return handler(args)

    def _stop(self, args):
        for cid in args[1:]:
            if cid in self.containers:
                self.containers[cid]["running"] = False
        return 0, "", ""

    def _rm(self, args):
        cid = args[1]
        container = self.containers.get(cid)
        if container is None:
            return 1, "", f"No such container: {cid}"
        if container["running"] or container["refuse_rm"]:
            return 1, "", f"Error response from daemon: cannot remove {container['name']}"
        del self.containers[cid]
        return 0, "", ""

    def _inspect(self, args):
        container = self.containers.get(args[-1])
        mounts = container["volumes"] if container else ()
        # Matches the Go template the sweep passes: each volume name, then a space.
        return 0, "".join(f"{name} " for name in mounts), ""

    def _volume(self, args):
        if args[1:2] != ["rm"]:
            raise AssertionError(f"unexpected docker call: {args}")
        name = args[2]
        mounted = any(name in c["volumes"] for c in self.containers.values())
        if mounted or name not in self.volumes:
            return 1, "", f"Error: volume {name} is in use or does not exist"
        self.volumes.discard(name)
        return 0, "", ""

    def _ps(self, args):
        fmt = args[args.index("--format") + 1] if "--format" in args else "{{.ID}}\t{{.Names}}"
        rows = [_row(container, fmt) for container in self._visible(args)]
        return 0, "\n".join(rows), ""

    def _visible(self, args):
        """Containers `docker ps` lists: running only unless -a, one label's project if filtered."""
        prefix = f"label={PROJECT_LABEL}="
        project = next((a[len(prefix):] for a in args if a.startswith(prefix)), None)
        return [
            container for container in self.containers.values()
            if ("-a" in args or container["running"])
            and (project is None or container["project"] == project)
        ]


def _row(container, fmt):
    if fmt == "{{.ID}}\t{{.Ports}}":
        ports = ", ".join(f"0.0.0.0:{p}->8000/tcp" for p in container["ports"])
        return f"{container['id']}\t{ports}"
    return f"{container['id']}\t{container['name']}"


def _manager(tmp_path, monkeypatch, containers, *, down_rc=0):
    """A real DockerManager for project `atlas`, wired to a FakeDaemon."""
    daemon = FakeDaemon(containers)
    manager = DockerManager(str(tmp_path))
    monkeypatch.setattr(manager.config_parser, "get_project_name", lambda: "atlas")
    monkeypatch.setattr("core.project_containers.docker_run", daemon)
    compose: list[list[str]] = []

    def fake_down(args, **_kwargs):
        compose.append(list(args))
        if down_rc == 0:
            daemon.compose_down("atlas")
        return down_rc

    monkeypatch.setattr(manager, "execute_compose_command", fake_down)
    return manager, daemon, compose


def _touched(daemon: FakeDaemon) -> set[str]:
    return {arg for call in daemon.calls if call[0] in ("stop", "rm") for arg in call[1:]}


def test_profiled_container_left_by_down_is_stopped_and_removed(tmp_path, monkeypatch):
    manager, daemon, compose = _manager(tmp_path, monkeypatch, [BACKEND, SPEACHES])

    assert manager.stop_services(remove_volumes=False, remove_orphans=True) == 0

    assert compose == [["down", "--remove-orphans"]]
    assert daemon.containers == {}
    # compose down removed the active backend; the sweep took only the profiled one.
    assert _touched(daemon) == {"sp1"}


def test_the_leftover_sweep_only_touches_this_projects_containers(tmp_path, monkeypatch):
    other = {"id": "ot1", "name": "other-speaches", "project": "other", "profiled": True}
    loose = {"id": "nl1", "name": "loose-tool", "project": None, "profiled": True}
    manager, daemon, _compose = _manager(
        tmp_path, monkeypatch, [BACKEND, SPEACHES, other, loose],
    )

    assert manager.stop_services(remove_volumes=False, remove_orphans=True) == 0

    assert set(daemon.containers) == {"ot1", "nl1"}
    assert _touched(daemon) == {"sp1"}
    assert any(LABEL_FILTER in call for call in daemon.calls if call[0] == "ps")


def test_leftover_that_cannot_be_removed_fails_the_stop(tmp_path, monkeypatch):
    stuck = {**SPEACHES, "refuse_rm": True}
    manager, daemon, _compose = _manager(tmp_path, monkeypatch, [BACKEND, stuck])
    messages: list[str] = []
    manager._on_command = messages.append

    assert manager.stop_services(remove_volumes=False, remove_orphans=True) != 0

    assert "sp1" in daemon.containers
    assert any("could not be removed" in m and "atlas-speaches" in m for m in messages)


def test_unlistable_containers_after_down_fail_the_stop(tmp_path, monkeypatch):
    manager, daemon, _compose = _manager(tmp_path, monkeypatch, [BACKEND, SPEACHES])

    def unlistable(args, timeout=30.0):
        if args[:2] == ["ps", "-a"]:
            return 1, "", "cannot connect to the Docker daemon"
        return daemon(args, timeout)

    monkeypatch.setattr("core.project_containers.docker_run", unlistable)

    assert manager.stop_services(remove_volumes=False, remove_orphans=True) != 0
    assert _touched(daemon) == set()


def test_clean_stop_runs_down_once_and_reports_success(tmp_path, monkeypatch):
    manager, daemon, compose = _manager(tmp_path, monkeypatch, [BACKEND])

    assert manager.stop_services(remove_volumes=False, remove_orphans=True) == 0

    assert compose == [["down", "--remove-orphans"]]
    assert _touched(daemon) == set()


def test_failed_down_still_reports_failure(tmp_path, monkeypatch):
    manager, _daemon, _compose = _manager(tmp_path, monkeypatch, [BACKEND], down_rc=3)

    assert manager.stop_services(remove_volumes=False, remove_orphans=True) == 3


def _starter(tmp_path, monkeypatch, containers, conflicts):
    """An AtlasStarter whose docker_manager talks to a FakeDaemon; the project is running."""
    env = tmp_path / ".env"
    env.write_text("BASE_PORT=63000\n", encoding="utf-8")
    starter = AtlasStarter()
    starter.config_parser.env_file_path = env
    manager, daemon, compose = _manager(tmp_path, monkeypatch, containers)
    starter.docker_manager = manager
    monkeypatch.setattr(manager, "are_project_containers_running", lambda: True)
    monkeypatch.setattr(starter.port_manager, "get_port_conflicts", lambda bp: dict(conflicts))
    monkeypatch.setattr(starter, "_port_block_moves", lambda bp: False)
    monkeypatch.setattr(starter.port_manager, "conflicts_after_release", lambda bp: {})
    updated: list[int] = []
    monkeypatch.setattr(
        starter.port_manager, "update_env_ports", lambda bp: updated.append(bp) or True,
    )
    messages: list[tuple[str, str]] = []
    monkeypatch.setattr(
        starter.banner, "show_status_message",
        lambda message, level: messages.append((message, level)),
    )
    return starter, daemon, compose, updated, messages


def _texts(messages):
    return [message for message, _level in messages]


def test_port_held_outside_docker_aborts_before_any_stop(tmp_path, monkeypatch):
    starter, daemon, compose, updated, messages = _starter(
        tmp_path, monkeypatch, [BACKEND], conflicts={"BACKEND_PORT": 20005},
    )
    monkeypatch.setattr(
        starter.docker_manager, "stop_services",
        lambda **_kw: (_ for _ in ()).throw(AssertionError("a stop ran")),
    )

    assert starter.handle_port_configuration(63000) is False

    assert compose == []
    assert _touched(daemon) == set()
    assert daemon.containers["be1"]["running"] is True
    assert updated == []
    assert any("Nothing was stopped" in text for text in _texts(messages))


def test_a_port_shared_with_another_project_is_ambiguous(tmp_path, monkeypatch):
    shared = {"id": "ot1", "name": "other-web", "project": "other", "ports": (63000,)}
    manager, _daemon, _compose = _manager(tmp_path, monkeypatch, [BACKEND, shared])

    assert manager.unattributed_port_holders([63000]) == {
        63000: "published by a container outside this project",
    }


def test_published_host_ports_reads_ranges_and_ipv6(tmp_path):
    from core.project_containers import published_host_ports

    assert published_host_ports(
        "0.0.0.0:63000-63002->8000-8002/tcp, [::]:63519->8000/tcp, 8000/tcp"
    ) == {63000, 63001, 63002, 63519}


def test_port_published_by_this_project_still_stops_the_previous_instance(tmp_path, monkeypatch):
    starter, daemon, compose, updated, _messages = _starter(
        tmp_path, monkeypatch, [BACKEND, SPEACHES], conflicts={"BACKEND_PORT": 63000},
    )

    assert starter.handle_port_configuration(63000) is True

    assert compose == [["down", "--remove-orphans"]]
    assert daemon.containers == {}
    assert updated == [63000]


def test_port_published_by_another_project_aborts_before_any_stop(tmp_path, monkeypatch):
    other = {"id": "ot1", "name": "other-web", "project": "other", "ports": (20005,)}
    starter, daemon, compose, updated, messages = _starter(
        tmp_path, monkeypatch, [BACKEND, other], conflicts={"BACKEND_PORT": 20005},
    )

    assert starter.handle_port_configuration(63000) is False

    assert compose == []
    assert _touched(daemon) == set()
    assert updated == []
    assert any("outside this project" in text for text in _texts(messages))


def test_unverifiable_port_ownership_aborts_before_any_stop(tmp_path, monkeypatch):
    starter, daemon, compose, updated, _messages = _starter(
        tmp_path, monkeypatch, [BACKEND], conflicts={"BACKEND_PORT": 63000},
    )

    def unlistable(args, timeout=30.0):
        if args[0] == "ps":
            return 1, "", "cannot connect to the Docker daemon"
        return daemon(args, timeout)

    monkeypatch.setattr("core.project_containers.docker_run", unlistable)

    assert starter.handle_port_configuration(63000) is False

    assert compose == []
    assert _touched(daemon) == set()
    assert updated == []


def test_a_failed_stop_does_not_claim_the_previous_instance_stays_down(tmp_path, monkeypatch):
    stuck = {**SPEACHES, "refuse_rm": True}
    starter, _daemon, _compose, updated, messages = _starter(
        tmp_path, monkeypatch, [BACKEND, stuck], conflicts={"BACKEND_PORT": 63000},
    )

    assert starter.handle_port_configuration(63000) is False

    texts = _texts(messages)
    assert "Failed to stop previous instance" in texts
    assert not any("stays down" in text for text in texts)
    assert updated == []


def test_stays_down_is_printed_only_after_a_completed_stop(tmp_path, monkeypatch):
    starter, _daemon, _compose, _updated, messages = _starter(
        tmp_path, monkeypatch, [BACKEND], conflicts={"BACKEND_PORT": 63000},
    )
    monkeypatch.setattr(starter.port_manager, "conflicts_after_release", lambda bp: {"BACKEND_PORT": bp})

    assert starter.handle_port_configuration(63000) is False

    assert "Previous instance stopped successfully" in _texts(messages)
    assert any("stays down" in text for text in _texts(messages))


def test_a_stale_stopped_flag_does_not_print_stays_down(tmp_path, monkeypatch):
    starter, _daemon, compose, _updated, messages = _starter(
        tmp_path, monkeypatch, [], conflicts={"BACKEND_PORT": 63000},
    )
    monkeypatch.setattr(starter.docker_manager, "are_project_containers_running", lambda: False)
    starter.stopped_previous_instance = True  # left by an earlier call in this process

    assert starter.handle_port_configuration(63000) is False

    assert compose == []
    assert not any("stays down" in text for text in _texts(messages))


def test_warm_start_without_conflicts_neither_stops_nor_probes_docker(tmp_path, monkeypatch):
    starter, daemon, compose, updated, _messages = _starter(
        tmp_path, monkeypatch, [BACKEND], conflicts={},
    )

    assert starter.handle_port_configuration(63000) is True

    assert compose == []
    assert daemon.calls == []
    assert updated == [63000]


# --- #2206: the cold paths sweep profiled containers and the volumes they mount ---

SPEACHES_WITH_CACHE = {**SPEACHES, "volumes": ("atlas-speaches-cache",)}


def _project_volumes(monkeypatch, manager, owned):
    # `owned` is a callable so each read sees the fake daemon's current volumes.
    # The volume listing runs `docker volume ls`; point both readers at the fake.
    monkeypatch.setattr("core.project_containers.project_volume_names", lambda _project: owned())
    monkeypatch.setattr(manager, "_project_volume_names", lambda _project: owned())


def _cold_start_stream(monkeypatch, manager, daemon, compose):
    def stream(args, on_line=None):
        compose.append(list(args))
        daemon.compose_down("atlas")
        return 0

    monkeypatch.setattr(manager, "stream_compose", stream)


def test_cold_stop_removes_the_profiled_container_and_its_volume(tmp_path, monkeypatch):
    manager, daemon, _compose = _manager(tmp_path, monkeypatch, [BACKEND, SPEACHES_WITH_CACHE])
    daemon.volumes = {"atlas-speaches-cache"}
    _project_volumes(monkeypatch, manager, lambda: sorted(daemon.volumes))

    assert manager.perform_cold_stop_cleanup() is True

    assert daemon.containers == {}
    assert daemon.volumes == set()


def test_cold_start_removes_the_profiled_container_and_its_volume(tmp_path, monkeypatch):
    manager, daemon, compose = _manager(tmp_path, monkeypatch, [BACKEND, SPEACHES_WITH_CACHE])
    daemon.volumes = {"atlas-speaches-cache"}
    _project_volumes(monkeypatch, manager, lambda: sorted(daemon.volumes))
    _cold_start_stream(monkeypatch, manager, daemon, compose)

    assert manager.perform_cold_start_cleanup() is True

    assert daemon.containers == {}
    assert daemon.volumes == set()


def test_cold_stop_fails_when_the_profiled_container_cannot_be_removed(tmp_path, monkeypatch):
    stuck = {**SPEACHES_WITH_CACHE, "refuse_rm": True}
    manager, daemon, _compose = _manager(tmp_path, monkeypatch, [stuck])
    daemon.volumes = {"atlas-speaches-cache"}
    _project_volumes(monkeypatch, manager, lambda: sorted(daemon.volumes))

    assert manager.perform_cold_stop_cleanup() is False

    assert "sp1" in daemon.containers


def test_plain_stop_keeps_the_profiled_volume(tmp_path, monkeypatch):
    manager, daemon, _compose = _manager(tmp_path, monkeypatch, [BACKEND, SPEACHES_WITH_CACHE])
    daemon.volumes = {"atlas-speaches-cache"}
    _project_volumes(monkeypatch, manager, lambda: sorted(daemon.volumes))

    assert manager.stop_services(remove_volumes=False, remove_orphans=True) == 0

    assert daemon.containers == {}
    assert daemon.volumes == {"atlas-speaches-cache"}


def test_cold_stop_reports_a_volume_no_leftover_mounted(tmp_path, monkeypatch):
    # An overlay volume that no leftover mounts is not the sweep's to remove; the
    # volume check still refuses to call the cold stop clean.
    overlay = "atlas-consumer-cache"
    manager, daemon, _compose = _manager(tmp_path, monkeypatch, [BACKEND, SPEACHES_WITH_CACHE])
    daemon.volumes = {"atlas-speaches-cache", overlay}
    _project_volumes(monkeypatch, manager, lambda: sorted(daemon.volumes))

    assert manager.perform_cold_stop_cleanup() is False

    assert daemon.volumes == {overlay}


def test_cold_sweep_never_removes_an_external_volume(tmp_path, monkeypatch):
    # A volume without this project's label is external. A leftover may mount it,
    # but the sweep must leave it alone.
    external = {**SPEACHES, "volumes": ("shared-models",)}
    manager, daemon, _compose = _manager(tmp_path, monkeypatch, [external])
    daemon.volumes = {"shared-models"}
    _project_volumes(monkeypatch, manager, lambda: [])

    assert manager.perform_cold_stop_cleanup() is True

    assert daemon.containers == {}
    assert daemon.volumes == {"shared-models"}


# --- #2208: configure-ports defers the stop until the validating stages and the confirm ---


def test_a_stage_failure_after_configure_ports_leaves_the_running_stack_up(tmp_path, monkeypatch):
    starter, daemon, compose, updated, _messages = _starter(
        tmp_path, monkeypatch, [BACKEND, SPEACHES], conflicts={"BACKEND_PORT": 63000},
    )

    # configure-ports defers the stop and writes the ports.
    assert starter.handle_port_configuration(63000, stop_now=False) is True
    assert updated == [63000]
    # A later stage fails; the launch never reaches the post-confirm stop.
    assert compose == []
    assert daemon.containers["be1"]["running"] is True
    assert daemon.containers["sp1"]["running"] is True


def test_the_deferred_stop_runs_after_the_confirm_and_rechecks_the_ports(tmp_path, monkeypatch):
    starter, daemon, compose, updated, _messages = _starter(
        tmp_path, monkeypatch, [BACKEND, SPEACHES], conflicts={"BACKEND_PORT": 63000},
    )
    assert starter.handle_port_configuration(63000, stop_now=False) is True

    assert starter.stop_previous_instance_for_ports() is True

    assert compose == [["down", "--remove-orphans"]]
    assert daemon.containers == {}
    assert starter.stopped_previous_instance is True
    # The deferral is spent: a second run of the stage does nothing.
    assert starter.stop_previous_instance_for_ports() is True
    assert len(compose) == 1


def test_a_launch_that_deferred_no_stop_touches_no_docker(tmp_path, monkeypatch):
    starter, daemon, compose, _updated, _messages = _starter(
        tmp_path, monkeypatch, [BACKEND], conflicts={},
    )
    assert starter.stop_previous_instance_for_ports() is True
    assert compose == []
