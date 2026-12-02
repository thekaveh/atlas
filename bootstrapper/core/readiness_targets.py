"""Readiness targets frozen from the rendered Compose model (#2211).
AtlasStarter inherits these methods.
"""

from __future__ import annotations

from utils.system import service_replica_targets


# Exact Atlas-owned finite identities, including post-start jobs and the
# generated consumer seed. Effective Compose metadata still controls admission.
_COMPOSE_FINITE_SERVICES = frozenset({
    "airflow-init", "backup", "comfyui-init", "hermes-init", "iceberg-rest-init",
    "label-studio-init", "langfuse-init", "lightrag-init", "litellm-init", "minio-init",
    "mlflow-init", "n8n-init", "n8n-seed", "ollama-pull", "open-webui-init",
    "openclaw-init", "redpanda-init", "spark-init", "supabase-db-init", "trueforge-init",
    "weaviate-init", "zeppelin-init",
})


def _desired_compose_targets(services, replicas, targets, skipped):
    """Follow the actual up target list, including Compose dependency companions."""
    selected = set(targets)
    pending = list(selected)
    while pending:
        name = pending.pop()
        if name not in replicas or name in skipped:
            raise ValueError(f"{name}: requested service absent or skipped in rendered Compose config")
        dependencies = _readiness_dependencies(name, services[name], replicas, skipped)
        for dependency in dependencies:
            if dependency not in selected:
                selected.add(dependency)
                pending.append(dependency)
    return {name: replicas[name] for name in sorted(selected) if replicas[name] > 0}


def _one_shot_service_names(services) -> frozenset[str]:
    """Positive finite-role evidence from the effective Compose model."""
    if not isinstance(services, dict):
        return frozenset()
    try:
        completed = {
            name for spec in services.values()
            for name, dependency in (spec.get("depends_on") or {}).items()
            if dependency.get("condition") == "service_completed_successfully"
        }
        return frozenset(
            name for name, spec in services.items()
            if _finite_compose_service(name, spec, completed)
        )
    except (AttributeError, TypeError):
        return frozenset()  # malformed metadata cannot prove completion


def _finite_compose_service(name: str, spec: dict, completed: set[str]) -> bool:
    restart = str(spec.get("restart") or "no").strip().lower()
    if restart.split(":", 1)[0] not in {"no", "on-failure"}:
        return False
    if name in completed:
        return True
    health = spec.get("healthcheck") or {}
    return (
        name in _COMPOSE_FINITE_SERVICES
        and restart == "no"
        and not _enabled_compose_healthcheck(health)
    )


def _enabled_compose_healthcheck(health: dict) -> bool:
    return bool(health) and not health.get("disable") and health.get("test") != ["NONE"]


def _readiness_dependencies(name, spec, replicas, skipped):
    """Validate dependencies; optional absent/disabled/skipped services stay out."""
    dependencies = spec.get("depends_on", {})
    if not isinstance(dependencies, dict):
        raise ValueError(f"{name}: invalid rendered dependencies")
    required = []
    for dependency, settings in dependencies.items():
        if not isinstance(settings, dict):
            raise ValueError(f"{name}: invalid dependency {dependency}")
        unavailable = dependency in skipped or replicas.get(dependency, 0) == 0
        if unavailable:
            if settings.get("required") is False:
                continue
            raise ValueError(f"{name}: required dependency {dependency} is absent, disabled or skipped")
        required.append(dependency)
    return required


class ReadinessTargetsMixin:
    """Methods AtlasStarter inherits (#2211)."""

    def _capture_readiness_targets(self, targets) -> None:
        """Freeze the effective post-build launch model for recovery and status."""
        self._readiness_snapshot = self._resolve_readiness_targets(targets)

    def _resolve_readiness_targets(self, targets=None) -> tuple[dict, set, str | None, str | None]:
        """Resolve requested services and dependency companions from Compose."""
        services = self._rendered_compose_services()
        try:
            replicas = service_replica_targets(services)
            skipped = set(getattr(self, "skipped_builds", ()))
            selected = set(targets) if targets else {
                name for name, count in replicas.items() if count > 0
            } - skipped
            expected = _desired_compose_targets(services, replicas, selected, skipped)
            project = (
                self.docker_manager.project_name_override
                or self.docker_manager.config_parser.get_project_name()
            )
            return expected, _one_shot_service_names(services), project, None
        except ValueError as exc:
            return {}, set(), None, f"could not determine desired Compose services: {exc}"
