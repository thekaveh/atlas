from __future__ import annotations

import ast
from datetime import timedelta
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import time
from types import SimpleNamespace
import xml.etree.ElementTree as ET

import pytest
import yaml


ROOT = Path(__file__).resolve().parents[2]
AIRFLOW_DIR = ROOT / "services" / "airflow"
SPARK_DIR = ROOT / "services" / "spark"
DAG = AIRFLOW_DIR / "dags" / "lakehouse_spark_submit_smoke.py"
DOCKERFILE = AIRFLOW_DIR / "build" / "Dockerfile"
INIT_SCRIPT = AIRFLOW_DIR / "init" / "scripts" / "init-airflow.sh"
S3A_SMOKE = ROOT / "scripts" / "smoke_spark_s3a.sh"
S3A_PROBE = ROOT / "scripts" / "spark_s3a_roundtrip.py"
_FAKE_DOCKER_SOURCE = (
    "#!/usr/bin/env bash\n"
    "printf '%s\\n' \"$*\" >> \"$FAKE_DOCKER_LOG\"\n"
    "mkdir -p \"$FAKE_DOCKER_STATE\"\n"
    "resource_file() { printf '%s/%s-%s' \"$FAKE_DOCKER_STATE\" \"$1\" \"$2\"; }\n"
    # The signal tests interrupt the smoke from inside a hang, never from a
    # pytest poll. A TERM sent after polling this log raced the smoke's own
    # command bounds (10s for a cleanup command), so a descheduled test process
    # signalled a smoke that had already given up and exited (run 37171422362:
    # `assert 1 == 143`). The log line also precedes the hang, so a prompt
    # signal could land before it. The bounded helper that launched this fake
    # docker is the smoke's child, so the smoke is our parent's parent. Each
    # signal is logged once the smoke is proven alive, before it is sent.
    "signal_smoke() {\n"
    "  [[ -n \"$1\" ]] || return 0\n"
    "  local smoke; smoke=\"$(ps -o ppid= -p \"$PPID\")\"; smoke=\"${smoke// /}\"\n"
    "  kill -0 \"$smoke\" && printf '%s\\n' \"$1\" >> \"$FAKE_DOCKER_SIGNAL_LOG\" && kill -s \"$1\" \"$smoke\"\n"
    "}\n"
    "if [[ \"$1 $2\" = 'container inspect' ]]; then\n"
    "  name=\"${@: -1}\"; file=\"$(resource_file container \"$name\")\"\n"
    "  [[ -e \"$file\" ]] || exit 1\n"
    "  if [[ \"$name\" = atlas-s3a-spark-* && -n \"${FAKE_DOCKER_DELAY_PROBE_INSPECTIONS:-}\" ]]; then\n"
    "    counter=\"$(resource_file counter \"$name\")\"; seen=0\n"
    "    [[ ! -e \"$counter\" ]] || read -r seen < \"$counter\"\n"
    "    if ((seen < FAKE_DOCKER_DELAY_PROBE_INSPECTIONS)); then printf '%s\\n' \"$((seen + 1))\" > \"$counter\"; exit 1; fi\n"
    "  fi\n"
    "  if [[ \"${FAKE_DOCKER_MALFORMED_INSPECT:-}\" = 1 ]]; then printf 'malformed\\n'; exit 0; fi\n"
    "  printf '/%s %s\\n' \"$name\" \"$(cat \"$file\")\"; exit 0\n"
    "fi\n"
    "if [[ \"$1 $2\" = 'network inspect' ]]; then\n"
    "  name=\"${@: -1}\"; file=\"$(resource_file network \"$name\")\"\n"
    "  [[ -e \"$file\" ]] || exit 1\n"
    "  if [[ \"${FAKE_DOCKER_MALFORMED_INSPECT:-}\" = 1 ]]; then printf 'malformed\\n'; exit 0; fi\n"
    "  printf '%s %s\\n' \"$name\" \"$(cat \"$file\")\"; exit 0\n"
    "fi\n"
    "if [[ \"$1 $2\" = 'ps -a' || \"$1 $2\" = 'network ls' ]]; then exit 0; fi\n"
    "if [[ \"$1 $2\" = 'network create' ]]; then\n"
    "  name=\"${@: -1}\"; token=\"$ATLAS_S3A_OWNER_TOKEN\"\n"
    "  if [[ \"${FAKE_DOCKER_COLLISION:-}\" = network ]]; then token=foreign; fi\n"
    "  printf '%s' \"$token\" > \"$(resource_file network \"$name\")\"\n"
    "  [[ \"${FAKE_DOCKER_COLLISION:-}\" != network ]] || exit 125\n"
    "  exit 0\n"
    "fi\n"
    "if [[ \"$FAKE_DOCKER_HANG\" = pull && \"$1\" = pull ]]; then\n"
    "  signal_smoke \"${FAKE_DOCKER_HANG_SIGNAL:-}\"; sleep \"${FAKE_DOCKER_HANG_SECONDS:-30}\"\n"
    "fi\n"
    "if [[ \"$1\" = run ]]; then\n"
    "  name=; detached=false; auto_remove=false; args=(\"$@\")\n"
    "  for ((i=0; i<${#args[@]}; i++)); do\n"
    "    [[ \"${args[$i]}\" != --name ]] || name=\"${args[$((i+1))]}\"\n"
    "    [[ \"${args[$i]}\" != --detach ]] || detached=true\n"
    "    [[ \"${args[$i]}\" != --rm ]] || auto_remove=true\n"
    "  done\n"
    "  for ((i=0; i<${#args[@]}; i++)); do\n"
    "    [[ \"${args[$i]}\" = --env-file ]] || continue\n"
    "    cp \"${args[$((i+1))]}\" \"$(resource_file envfile \"$name\")\"\n"
    "    if [[ -n \"$(find \"${args[$((i+1))]}\" -perm 600)\" ]]; then printf '600' > \"$(resource_file envmode \"$name\")\"; fi\n"
    "  done\n"
    "  if [[ -n \"$name\" ]]; then\n"
    "    token=\"$ATLAS_S3A_OWNER_TOKEN\"\n"
    "    if [[ \"${FAKE_DOCKER_COLLISION:-}\" = \"$name\" ]]; then token=foreign; fi\n"
    "    printf '%s' \"$token\" > \"$(resource_file container \"$name\")\"\n"
    "    [[ \"${FAKE_DOCKER_COLLISION:-}\" != \"$name\" ]] || exit 125\n"
    "  fi\n"
    "  if [[ \"$FAKE_DOCKER_HANG\" = readiness && \"$*\" = *pgsty/mc:* ]] ||\n"
    "    [[ \"$FAKE_DOCKER_HANG\" = *spark* && \"$*\" = *spark-submit* ]]; then\n"
    "    signal_smoke \"${FAKE_DOCKER_HANG_SIGNAL:-}\"; sleep \"${FAKE_DOCKER_HANG_SECONDS:-30}\"\n"
    "  fi\n"
    "  if [[ \"$auto_remove\" = true && \"$detached\" = false && -n \"$name\" ]]; then\n"
    "    rm -f \"$(resource_file container \"$name\")\"\n"
    "  fi\n"
    "  exit 0\n"
    "fi\n"
    "if [[ \"$FAKE_DOCKER_HANG\" = *cleanup* && \"$1\" = rm && ! -e \"$FAKE_DOCKER_CLEANUP_MARKER\" ]]; then\n"
    "  : > \"$FAKE_DOCKER_CLEANUP_MARKER\"\n"
    "  signal_smoke \"${FAKE_DOCKER_CLEANUP_SIGNAL:-}\"; sleep \"${FAKE_DOCKER_HANG_SECONDS:-30}\"\n"
    "fi\n"
    "if [[ \"${FAKE_DOCKER_CLEANUP_FAIL:-}\" = 1 && ( \"$1\" = rm || \"$1 $2\" = 'network rm' ) ]]; then exit 42; fi\n"
    "if [[ \"$1\" = rm ]]; then\n"
    "  for name in \"${@:3}\"; do rm -f \"$(resource_file container \"$name\")\"; done; exit 0\n"
    "fi\n"
    "if [[ \"$1 $2\" = 'network rm' ]]; then\n"
    "  name=\"${@: -1}\"; rm -f \"$(resource_file network \"$name\")\"; exit 0\n"
    "fi\n"
    "exit 0\n"
)


def _yaml(path: Path) -> dict:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def _fake_docker_environment(
    tmp_path: Path, hang_mode: str
) -> tuple[dict[str, str], Path]:
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    fake_docker = fake_bin / "docker"
    fake_docker.write_text(_FAKE_DOCKER_SOURCE, encoding="utf-8")
    fake_docker.chmod(0o755)
    log = tmp_path / "docker.log"
    return (
        {
            **os.environ,
            "PATH": f"{fake_bin}:{os.environ['PATH']}",
            "FAKE_DOCKER_LOG": str(log),
            "FAKE_DOCKER_HANG": hang_mode,
            "FAKE_DOCKER_CLEANUP_MARKER": str(tmp_path / "cleanup-started"),
            "FAKE_DOCKER_SIGNAL_LOG": str(tmp_path / "signals.log"),
            "FAKE_DOCKER_STATE": str(tmp_path / "docker-state"),
            "ATLAS_S3A_SMOKE_TIMEOUT_SECONDS": "3",
            "ATLAS_S3A_COMMAND_TIMEOUT_SECONDS": "1",
            "ATLAS_S3A_PULL_TIMEOUT_SECONDS": "1",
        },
        log,
    )


# Budget for the process barriers below. These probes signal a shell and wait
# for it to reap its child; 5s was tight enough to flake on a loaded CI runner
# -- the same required job pulls fifteen images and runs the suite twice, and
# test_s3a_smoke_reaps_child_when_interruption_is_repeated failed there on a
# commit whose content had already passed the same job. The assertions still
# fail if the process never reaps; a longer budget only removes the load
# sensitivity, it does not weaken what is being asserted.
_PROCESS_BARRIER_SECONDS = 30


def _run_signalled_smoke(env: dict[str, str], failure: str) -> subprocess.Popen[str]:
    """Run the smoke until it exits; the fake docker delivers the signals."""
    process = subprocess.Popen(
        [str(S3A_SMOKE), "atlas-test-spark:latest"],
        cwd=ROOT,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )
    try:
        process.communicate(timeout=_PROCESS_BARRIER_SECONDS)
    except subprocess.TimeoutExpired:
        os.killpg(process.pid, signal.SIGKILL)
        process.communicate()
        pytest.fail(failure)
    return process


def _signals_sent(env: dict[str, str]) -> list[str]:
    """Signals the fake docker sent to the running smoke, in order."""
    log = Path(env["FAKE_DOCKER_SIGNAL_LOG"])
    return log.read_text(encoding="utf-8").split() if log.exists() else []


def _process_has_exited(pid: int) -> bool:
    """True once ``pid`` is no longer running: reaped, or a zombie.

    ``os.kill(pid, 0)`` succeeds on a zombie, so an instant ProcessLookupError
    check reports a killed process as alive until whatever reaps it gets
    scheduled -- the smoke script itself, or init once the script has exited.
    That lag is load-dependent, and a container init that reaps lazily makes it
    unbounded (#1237). A zombie has exited; it only awaits its reaper.
    """
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    try:
        stat = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
    except OSError:
        return False  # no procfs (macOS): wait for the reaper instead
    return stat.rsplit(")", 1)[-1].split()[0] == "Z"


def _wait_for_exit(pid: int) -> bool:
    deadline = time.monotonic() + _PROCESS_BARRIER_SECONDS
    while not _process_has_exited(pid):
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.05)
    return True


def test_airflow_image_has_real_spark_submit_client_and_lakehouse_jars() -> None:
    dockerfile = DOCKERFILE.read_text(encoding="utf-8")

    assert "openjdk-21-jdk-headless" in dockerfile
    assert "JAVA_HOME=/opt/java/openjdk" in dockerfile
    assert "SPARK_HOME=/home/airflow/spark" in dockerfile
    assert "hadoop-aws-${HADOOP_AWS_VERSION}.jar" in dockerfile
    assert "bundle-${AWS_SDK_BUNDLE_VERSION}.jar" in dockerfile
    assert "${ICEBERG_SPARK_RUNTIME_ARTIFACT}-${ICEBERG_VERSION}.jar" in dockerfile
    assert "${ICEBERG_AWS_BUNDLE_ARTIFACT}-${ICEBERG_VERSION}.jar" in dockerfile
    assert "atlas-lakehouse-smoke.jar" in dockerfile
    assert "COPY --chown=airflow:0 lakehouse-smoke/LakehouseSmoke.java" in dockerfile
    assert "sha512sum -c -" in dockerfile


def test_airflow_compose_exposes_lakehouse_spark_submit_environment() -> None:
    compose = _yaml(AIRFLOW_DIR / "compose.yml")
    expected_env = {
        "SPARK_MASTER_URL": "spark://spark-master:7077",
        "ATLAS_LAKEHOUSE_SPARK_DEPLOY_MODE": "cluster",
        "ATLAS_LAKEHOUSE_SMOKE_JAR_PATH": "/opt/airflow/atlas-jars/atlas-lakehouse-smoke.jar",
        "MINIO_ENDPOINT": "http://minio:9000",
        "MINIO_BUCKET_ICEBERG_JARS": "${MINIO_BUCKET_ICEBERG_JARS:-jars}",
        "MINIO_BUCKET_ICEBERG_LANDING": "${MINIO_BUCKET_ICEBERG_LANDING:-landing}",
        "MINIO_BUCKET_ICEBERG_LAKEHOUSE": "${MINIO_BUCKET_ICEBERG_LAKEHOUSE:-lakehouse}",
        "MINIO_ICEBERG_ACCESS_KEY": "${MINIO_ICEBERG_ACCESS_KEY}",
        "MINIO_ICEBERG_SECRET_KEY": "${MINIO_ICEBERG_SECRET_KEY}",
        "ICEBERG_REST_URI": "http://iceberg-rest:8181",
    }

    for svc_name in ("airflow-webserver", "airflow-scheduler", "airflow-dag-processor"):
        env = compose["services"][svc_name]["environment"]
        for key, value in expected_env.items():
            assert env.get(key) == value, f"{svc_name}.{key}"

    init_env = compose["services"]["airflow-init"]["environment"]
    assert init_env["ICEBERG_REST_SOURCE"] == "${ICEBERG_REST_SOURCE:-disabled}"
    assert init_env["ATLAS_LAKEHOUSE_SPARK_DEPLOY_MODE"] == "cluster"


def test_airflow_init_seeds_spark_default_for_cluster_spark_submit() -> None:
    body = INIT_SCRIPT.read_text(encoding="utf-8")

    # Every source-gated Connection is in the cleanup pass, which skips a
    # localhost source (that Connection is the operator's).
    for conn in ("spark_default", "minio_default", "weaviate_default", "neo4j_default"):
        assert f'"{conn}:${{' in body, conn
    assert "*localhost*)" in body and 'seeded_host "$conn"' in body  # keeps operator-made ones
    assert "--conn-type spark" in body
    assert "--conn-host spark-master" in body
    assert "--conn-port 7077" in body
    assert 'deploy_mode="${ATLAS_LAKEHOUSE_SPARK_DEPLOY_MODE:-cluster}"' in body
    assert '\\"deploy-mode\\": \\"${deploy_mode}\\"' in body
    assert '\\"spark-binary\\": \\"spark-submit\\"' in body


def _call_targets(manifest: dict) -> set[str]:
    """data_flow.calls entries are a plain name or a {target: ...} object."""
    return {
        call if isinstance(call, str) else call["target"]
        for call in manifest["data_flow"]["calls"]
    }


def test_airflow_manifest_declares_lakehouse_spark_submit_topology() -> None:
    manifest = _yaml(AIRFLOW_DIR / "service.yml")
    tracks = _yaml(ROOT / "bootstrapper" / "tracks.yml")["tracks"]
    data_eng = next(track for track in tracks if track["key"] == "data-eng")

    assert manifest["category"] == "agents"
    assert {source["id"] for source in manifest["sources"]["options"]} == {
        "container",
        "disabled",
    }
    assert "airflow" in data_eng["services"]
    assert {"spark", "minio", "iceberg-rest"} <= set(manifest["depends_on"]["optional"])
    assert {"spark", "minio", "iceberg-rest"} <= _call_targets(manifest)
    assert "SparkSubmit" in manifest["rows"][0]["description"]


def test_spark_master_keeps_backend_only_rest_submission_api_enabled() -> None:
    compose = _yaml(SPARK_DIR / "compose.yml")
    master = compose["services"]["spark-master"]
    master_env = master["environment"]
    worker = compose["services"]["spark-worker"]
    worker_env = worker["environment"]
    worker_command = "\n".join(worker["command"])

    assert "6066" not in "\n".join(master.get("ports", []))
    assert "SPARK_MASTER_OPTS" in master_env
    assert "spark.master.rest.enabled=true" in master_env["SPARK_MASTER_OPTS"]
    assert "spark.master.rest.host=spark-master" in master_env["SPARK_MASTER_OPTS"]
    assert "spark.master.rest.port=6066" in master_env["SPARK_MASTER_OPTS"]
    assert "spark.standalone.submit.waitAppCompletion=true" in master_env["SPARK_MASTER_OPTS"], (
        "spark-master must set spark.standalone.submit.waitAppCompletion=true (#792 option 3) "
        "so the standalone submit blocks to completion and reports the final driver state — "
        "the SparkSubmitOperator's post-submit poll via the :7077 RPC connection is a benign "
        "false-negative once the submit has reported success."
    )
    # The scoped Spark account (minio-init consumer `spark`) covers every
    # bucket Spark touches; root never reaches code-executing workers.
    assert worker_env["AWS_ACCESS_KEY_ID"] == "${MINIO_SPARK_ACCESS_KEY}"
    assert worker_env["AWS_SECRET_ACCESS_KEY"] == "${MINIO_SPARK_SECRET_KEY}"
    assert worker_env["AWS_ENDPOINT_URL_S3"] == "http://minio:9000"
    assert "HADOOP_CONF_DIR=/tmp/atlas-spark-hadoop-conf" in worker_command
    assert "fs.s3a.path.style.access" in worker_command
    assert "org.apache.hadoop.fs.s3a.SimpleAWSCredentialsProvider" in worker_command


def _compose_interpolate(text: str, supplied: dict) -> str:
    # Compose substitutes config values without shell/XML escaping; $$
    # protects the service's own shell expansions from that substitution.
    text = text.replace("$$", "\0")
    text = re.sub(
        r"\$\{([A-Z_]+)(?::-([^}]*))?\}",
        lambda match: supplied.get(match[1]) or match[2] or "",
        text,
    )
    return text.replace("\0", "$")


def _run_spark_worker_fixture(tmp_path, supplied):
    """Run the source command with an owned Hadoop directory and dummy launch."""
    worker = _yaml(SPARK_DIR / "compose.yml")["services"]["spark-worker"]

    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    (fake_bin / "python3").symlink_to(sys.executable)
    launch = tmp_path / "spark-class"
    launch.write_text(
        f"#!{sys.executable}\n"
        "import json, os, stat, sys\n"
        "from pathlib import Path\n"
        "path = Path(os.environ['HADOOP_CONF_DIR']) / 'core-site.xml'\n"
        "receipt = {'argv': sys.argv[1:], 'env': {key: os.environ[key] for key in "
        "('AWS_ACCESS_KEY_ID', 'AWS_SECRET_ACCESS_KEY', 'AWS_REGION')}, "
        "'mode': stat.S_IMODE(path.stat().st_mode), 'umask': os.umask(0)}\n"
        "Path(os.environ['LAUNCH_RECEIPT']).write_text(json.dumps(receipt))\n",
        encoding="utf-8",
    )
    launch.chmod(0o755)
    config_dir = tmp_path / "hadoop-conf"
    command = _compose_interpolate(worker["command"][0], supplied)
    command = command.replace("/tmp/atlas-spark-hadoop-conf", str(config_dir))
    command = command.replace("/opt/spark/bin/spark-class", str(launch))
    receipt_path = tmp_path / "launched.json"
    env = {name: _compose_interpolate(setting, supplied) for name, setting in worker["environment"].items()}
    env.update({"PATH": f"{fake_bin}:{os.defpath}", "LAUNCH_RECEIPT": str(receipt_path)})
    result = subprocess.run(
        ["/bin/bash", "-c", "umask 027\n" + command],
        cwd=tmp_path, env=env, capture_output=True, text=True, timeout=10,
    )
    return result, config_dir, receipt_path


@pytest.mark.parametrize("value", [
    "synthetic-value-123",
    "synthetic&value123",
    "synthetic<value123>",
    "synthetic&amp;value123",
    "synthetic'\"value123",
    r"synthetic\value123",
])
def test_spark_worker_hadoop_xml_preserves_literal_configuration(tmp_path, value) -> None:
    supplied = {
        "MINIO_SPARK_ACCESS_KEY": "access-" + value,
        "MINIO_SPARK_SECRET_KEY": "secret-" + value,
        "MINIO_REGION": "region-" + value,
        "SPARK_KAFKA_BOOTSTRAP_SERVERS": "",
    }
    result, config_dir, receipt_path = _run_spark_worker_fixture(tmp_path, supplied)
    assert result.returncode == 0, result.stderr
    properties = [
        (entry.findtext("name"), entry.findtext("value"))
        for entry in ET.parse(config_dir / "core-site.xml").getroot()
    ]
    assert properties == [
        ("fs.s3a.endpoint", "http://minio:9000"),
        ("fs.s3a.endpoint.region", supplied["MINIO_REGION"]),
        ("fs.s3a.path.style.access", "true"),
        ("fs.s3a.connection.ssl.enabled", "false"),
        ("fs.s3a.aws.credentials.provider", "org.apache.hadoop.fs.s3a.SimpleAWSCredentialsProvider"),
        ("fs.s3a.access.key", supplied["MINIO_SPARK_ACCESS_KEY"]),
        ("fs.s3a.secret.key", supplied["MINIO_SPARK_SECRET_KEY"]),
    ]
    receipt = json.loads(receipt_path.read_text())
    assert receipt == {
        "argv": ["org.apache.spark.deploy.worker.Worker", "spark://spark-master:7077", "--webui-port", "8081"],
        "env": {
            "AWS_ACCESS_KEY_ID": supplied["MINIO_SPARK_ACCESS_KEY"],
            "AWS_SECRET_ACCESS_KEY": supplied["MINIO_SPARK_SECRET_KEY"],
            "AWS_REGION": supplied["MINIO_REGION"],
        },
        "mode": 0o640,
        "umask": 0o027,
    }


def _run_spark_init_fixture(tmp_path, supplied, alias_status=0):
    """Run the complete init command, recording each mc argv and alias stdin."""
    init = _yaml(SPARK_DIR / "compose.yml")["services"]["spark-init"]

    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    recorder = tmp_path / "mc.jsonl"
    client = fake_bin / "mc"
    client.write_text(
        f"#!{sys.executable}\n"
        "import json, os, sys\n"
        "alias = sys.argv[1:3] == ['alias', 'set']\n"
        "stdin = sys.stdin.read() if alias else None\n"
        "with open(os.environ['MC_RECEIPT'], 'a') as output:\n"
        "    output.write(json.dumps([sys.argv[1:], stdin]) + '\\n')\n"
        "if alias:\n"
        "    print('Enter Access Key: Enter Secret Key: Added `minio` successfully.')\n"
        "    sys.exit(int(os.environ['MC_ALIAS_STATUS']))\n",
        encoding="utf-8",
    )
    client.chmod(0o755)
    env = {key: _compose_interpolate(value, supplied) for key, value in init.get("environment", {}).items()}
    env.update({
        "PATH": f"{fake_bin}:{os.defpath}",
        "MC_RECEIPT": str(recorder),
        "MC_ALIAS_STATUS": str(alias_status),
    })
    result = subprocess.run(
        init["entrypoint"] + [_compose_interpolate(part, supplied) for part in init["command"]],
        cwd=tmp_path, env=env, capture_output=True, text=True, timeout=10,
    )
    calls = [json.loads(line) for line in recorder.read_text().splitlines()] if recorder.exists() else []
    return result, calls


def test_spark_init_passes_root_credentials_through_environment() -> None:
    init = _yaml(SPARK_DIR / "compose.yml")["services"]["spark-init"]
    assert init.get("environment") == {
        "MINIO_ROOT_USER": "${MINIO_ROOT_USER}",
        "MINIO_ROOT_PASSWORD": "${MINIO_ROOT_PASSWORD}",
    }


@pytest.mark.parametrize("credential", ["MINIO_ROOT_USER", "MINIO_ROOT_PASSWORD"])
@pytest.mark.parametrize("value", [
    "synthetic-value-123", "synthetic space#hash", "synthetic'quote",
    'synthetic"quote', r"synthetic\\backslash", "synthetic$HOME", "",
])
def test_spark_init_preserves_literal_credentials(tmp_path, credential, value) -> None:
    supplied = {"MINIO_ROOT_USER": "synthetic-user", "MINIO_ROOT_PASSWORD": "synthetic-password"}
    supplied[credential] = value
    result, calls = _run_spark_init_fixture(tmp_path, supplied)
    assert result.returncode == 0, result.stderr
    # Keys reach mc on stdin only; argv is world-readable in /proc.
    assert calls == [
        [["alias", "set", "minio", "http://minio:9000"],
         f"{supplied['MINIO_ROOT_USER']}\n{supplied['MINIO_ROOT_PASSWORD']}\n"],
        [["mb", "--ignore-existing", "minio/spark-history"], None],
    ]
    assert result.stdout == "spark-init: spark-history bucket ready\n"
    assert result.stderr == ""


@pytest.mark.parametrize("bucket", [None, "", "spark-history", "synthetic-history"])
def test_spark_init_preserves_bucket_default_and_selection(tmp_path, bucket) -> None:
    supplied = {"MINIO_ROOT_USER": "synthetic-user", "MINIO_ROOT_PASSWORD": "synthetic-password"}
    if bucket is not None:
        supplied["MINIO_BUCKET_SPARK_HISTORY"] = bucket
    result, calls = _run_spark_init_fixture(tmp_path, supplied)
    assert result.returncode == 0, result.stderr
    assert calls == [
        [["alias", "set", "minio", "http://minio:9000"], "synthetic-user\nsynthetic-password\n"],
        [["mb", "--ignore-existing", "minio/" + (bucket or "spark-history")], None],
    ]
    assert result.stdout == "spark-init: spark-history bucket ready\n"
    assert result.stderr == ""


def test_spark_init_alias_failure_stops_before_bucket_and_success(tmp_path) -> None:
    supplied = {"MINIO_ROOT_USER": "synthetic-user", "MINIO_ROOT_PASSWORD": "synthetic-password"}
    result, calls = _run_spark_init_fixture(tmp_path, supplied, alias_status=42)
    assert result.returncode == 42
    assert calls == [[["alias", "set", "minio", "http://minio:9000"], "synthetic-user\nsynthetic-password\n"]]
    assert result.stdout == ""
    assert result.stderr == ""


def test_spark_master_rest_status_endpoint_is_documented() -> None:
    spark_readme = (SPARK_DIR / "README.md").read_text(encoding="utf-8")
    airflow_readme = (AIRFLOW_DIR / "README.md").read_text(encoding="utf-8")

    for expected in (
        "spark-master:6066",
        "SparkSubmitOperator",
        "backend-network-only",
        "driver status",
    ):
        assert expected in spark_readme

    assert "spark-master:6066" in airflow_readme
    assert "post-submit driver status" in airflow_readme


def test_lakehouse_spark_submit_smoke_dag_prepares_assets_and_submits_s3a_jar() -> None:
    body = DAG.read_text(encoding="utf-8")

    assert "SparkSubmitOperator" in body
    assert "S3Hook" in body
    assert "schedule=None" in body
    assert "s3a://" in body
    assert "ATLAS_LAKEHOUSE_SMOKE_JAR_PATH" in body
    assert "java_class=LAKEHOUSE_SMOKE_CLASS" in body
    assert "deploy_mode=DEPLOY_MODE" in body
    # Event logs go to the configurable history bucket, not a literal.
    assert 'os.environ.get("MINIO_BUCKET_SPARK_HISTORY", "spark-history")' in body
    assert '"s3a://spark-history/"' not in body
    for expected in [
        "spark.eventLog.enabled",
        "spark.eventLog.dir",
        "spark.hadoop.fs.s3a.endpoint",
        "spark.driverEnv.AWS_ENDPOINT_URL_S3",
        "spark.executorEnv.AWS_ENDPOINT_URL_S3",
        "spark.sql.catalog.lakehouse.uri",
        "spark.sql.catalog.lakehouse.warehouse",
    ]:
        assert expected in body


def _smoke_spark_conf(supplied: dict[str, str]) -> dict[str, str]:
    """Evaluate the DAG's real spark_conf without importing Airflow."""
    body = ast.parse(DAG.read_text(encoding="utf-8")).body
    end = next(
        i for i, node in enumerate(body)
        if isinstance(node, ast.Assign) and node.targets[0].id == "spark_conf"
    )
    settings = [node for node in body[: end + 1] if isinstance(node, ast.Assign)]
    namespace = {
        "os": SimpleNamespace(environ=supplied), "Path": Path, "timedelta": timedelta,
    }
    exec(compile(ast.Module(settings, []), str(DAG), "exec"), namespace)
    return namespace["spark_conf"]


def test_smoke_dag_conf_holds_no_secret_keys() -> None:
    # Every conf entry reaches the spark-submit and driver command lines, which
    # any host user can read with `docker top` (#2307).
    text = DAG.read_text(encoding="utf-8")
    block = text.split("\nspark_conf = {\n", 1)[1].split("\n}\n", 1)[0]
    # AWS_REGION and AWS_ENDPOINT_URL_S3 stay: they are not credentials.
    for marker in ("secret", "access.key", "access-key", "AWS_ACCESS", "AWS_SECRET"):
        assert marker not in block

    supplied = {
        f"MINIO_{owner}_{kind}_KEY": f"canary-{owner}-{kind}"
        for owner in ("SPARK", "ICEBERG") for kind in ("ACCESS", "SECRET")
    }
    conf = _smoke_spark_conf(supplied)
    assert conf["spark.sql.catalog.lakehouse.s3.endpoint"] == "http://minio:9000"
    assert not [item for item in conf.items() if "canary-" in "".join(item)]


def test_spark_key_reaches_every_bucket_the_smoke_dag_uses() -> None:
    # The driver and executors use the worker's MINIO_SPARK_* key (#2307).
    init = (ROOT / "services" / "minio" / "init" / "scripts" / "init-minio.sh").read_text()
    spark_entry = next(line for line in init.splitlines() if line.startswith("spark:"))
    for bucket in ("SPARK_HISTORY", "ICEBERG_LAKEHOUSE", "ICEBERG_JARS", "ICEBERG_LANDING"):
        assert f"MINIO_BUCKET_{bucket}" in spark_entry


def test_airflow_docs_describe_s3a_spark_submit_validation_path() -> None:
    readme = (AIRFLOW_DIR / "README.md").read_text(encoding="utf-8")
    source_docs = (ROOT / "docs" / "operations" / "source-configuration.md").read_text(
        encoding="utf-8"
    )
    combined = f"{readme}\n{source_docs}"

    for expected in [
        "SparkSubmitOperator",
        "s3a://jars/",
        "deploy_mode=\"cluster\"",
        "lakehouse_spark_submit_smoke",
        "Spark History",
        "Iceberg REST",
    ]:
        assert expected in combined


def test_airflow_docs_describe_task_sdk_connection_context_boundary() -> None:
    # The Airflow README owns this debugging tip; other pages link to it.
    readme = (AIRFLOW_DIR / "README.md").read_text(encoding="utf-8")

    for expected in (
        "outside a task execution context",
        "AirflowNotFoundException",
        "BaseHook.get_connection",
        'S3Hook(aws_conn_id="minio_default")',
        "airflow.settings.Session",
        "airflow.models.Connection",
        "minio_default",
        "spark_default",
        "DAG tasks should keep using hooks/operators",
    ):
        assert expected in readme


def test_required_ci_runs_a_real_spark_minio_s3a_round_trip() -> None:
    workflow = (ROOT / ".github/workflows/services-lint.yml").read_text(
        encoding="utf-8"
    )
    smoke = S3A_SMOKE.read_text(encoding="utf-8")
    probe = S3A_PROBE.read_text(encoding="utf-8")

    assert S3A_SMOKE.stat().st_mode & 0o111
    assert all(
        fragment in workflow
        for fragment in (
            'scripts/smoke_spark_s3a.sh "$image_tag"',
            '"$context|$dockerfile" = "services/spark/build|Dockerfile"',
            # The JVM round trip runs only on the native platform; the emulated
            # arm64 image is built and scanned but cannot finish the smoke in
            # its 300s bound (#1002).
            '"services/spark/build|Dockerfile" ] && [ "$platform" = "linux/amd64" ]',
        )
    )
    assert all(
        fragment in smoke
        for fragment in (
            "pgsty/silo:",
            "pgsty/mc:",
            "spark.hadoop.fs.s3a.endpoint=http://minio:9000",
            "/opt/spark/bin/spark-submit",
            "ATLAS_S3A_SMOKE_TIMEOUT_SECONDS",
            "scripts/bounded_subprocess.py",
            "handshake_ticks=$((handshake_timeout * 10))",
            'cleanup_resource container "$probe" "$probe_uncertain"',
            'cleanup_resource container "$probe" "$probe_uncertain" "$probe_reconcile_timeout"',
            'owner_label="com.atlas.s3a-smoke-token"',
            '--label "${owner_label}=${owner_token}"',
            '--name "$probe"',
            '--env-file "$server_env_file"',
            '--env-file "$client_env_file"',
        )
    )
    assert "handshake_deadline=$((SECONDS" not in smoke
    assert "--env " not in smoke
    assert all(
        fragment in probe
        for fragment in (
            ".write.mode(",
            ".parquet(target)",
            "spark.read.parquet",
            'raise SystemExit(f"S3A round-trip mismatch',
        )
    )


_S3A_HANG_BOUND_SECONDS = 40


@pytest.mark.parametrize("hang_mode", ["pull", "readiness", "spark"])
def test_s3a_smoke_bounds_docker_hangs_and_cleans_owned_resources(
    tmp_path: Path, hang_mode: str
) -> None:
    env, log = _fake_docker_environment(tmp_path, hang_mode)
    # A 3 s deadline let a loaded host (load 32-45) expire before the run
    # reached the hung readiness or Spark step, so the cleanup assertions
    # below failed. 10 s keeps reaching that step independent of host speed.
    env.update(ATLAS_S3A_SMOKE_TIMEOUT_SECONDS="10", FAKE_DOCKER_HANG_SECONDS="60")

    # The smoke's own 10 s deadline plus 1 s per cleanup command, with load
    # headroom. 40 s still sits below the fake's 60 s hang, so a run that
    # ignores the deadline still fails.
    started = time.monotonic()
    try:
        result = subprocess.run(
            [str(S3A_SMOKE), "atlas-test-spark:latest"],
            cwd=ROOT,
            env=env,
            capture_output=True,
            text=True,
            timeout=_S3A_HANG_BOUND_SECONDS,
            check=False,
        )
    except subprocess.TimeoutExpired:
        pytest.fail(f"{hang_mode} Docker hang escaped the S3A smoke deadline")

    elapsed = time.monotonic() - started
    calls = log.read_text(encoding="utf-8")
    assert result.returncode != 0
    assert elapsed < _S3A_HANG_BOUND_SECONDS
    if hang_mode == "pull":
        assert "network create" not in calls
    else:
        assert all(
            resource in calls
            for resource in (
                "atlas-s3a-mc-",
                "atlas-s3a-minio-",
                "network inspect --format",
            )
        )
        if hang_mode == "spark":
            assert "atlas-s3a-spark-" in calls
        assert "network rm atlas-s3a-smoke-" in calls


def test_s3a_smoke_never_removes_foreign_network_collision(tmp_path: Path) -> None:
    env, log = _fake_docker_environment(tmp_path, "none")
    env["FAKE_DOCKER_COLLISION"] = "network"

    result = subprocess.run(
        [str(S3A_SMOKE), "atlas-test-spark:latest"],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=_S3A_HANG_BOUND_SECONDS,
        check=False,
    )

    calls = log.read_text(encoding="utf-8")
    assert result.returncode != 0
    assert "network create --label com.atlas.s3a-smoke-token=" in calls
    assert "network rm atlas-s3a-smoke-" not in calls
    foreign = next((tmp_path / "docker-state").glob("network-atlas-s3a-smoke-*"))
    assert foreign.read_text(encoding="utf-8") == "foreign"


def _smoke_credentials() -> tuple[str, str]:
    """The S3A smoke's own access and secret keys, read from the script."""
    smoke = S3A_SMOKE.read_text(encoding="utf-8")
    access = re.search(r'^access_key="([^"]+)"', smoke, re.MULTILINE)
    secret = re.search(r'^secret_key="([^"]+)"', smoke, re.MULTILINE)
    assert access and secret, "S3A smoke no longer declares its test credentials"
    return access.group(1), secret.group(1)


def _docker_run_line(lines: list[str], container_prefix: str) -> str:
    runs = [
        line
        for line in lines
        if line.startswith("run ") and f"--name {container_prefix}" in line
    ]
    assert len(runs) == 1, runs
    return runs[0]


def _env_file_path(run_line: str) -> Path:
    match = re.search(r"--env-file (\S+)", run_line)
    assert match, run_line
    return Path(match.group(1))


def _run_s3a_smoke(env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [str(S3A_SMOKE), "atlas-test-spark:latest"],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=_S3A_HANG_BOUND_SECONDS,
        check=False,
    )


def _assert_env_file_container(
    lines: list[str], state: Path, prefix: str, variables: list[str]
) -> None:
    run_line = _docker_run_line(lines, prefix)
    name = re.search(r"--name (\S+)", run_line).group(1)
    assert "--env-file " in run_line
    assert "--env " not in run_line
    assert (state / f"envmode-{name}").read_text(encoding="utf-8") == "600"
    received = (state / f"envfile-{name}").read_text(encoding="utf-8")
    assert received.splitlines() == variables
    assert not _env_file_path(run_line).exists()


def _assert_no_secret_outside_spark_argv(lines: list[str], access: str, secret: str) -> None:
    # The Spark round trip still passes its S3A keys as --conf argv; the strict
    # xfail below pins that gap. Every other recorded docker argv must be clean.
    for line in lines:
        if "spark-submit" not in line:
            assert access not in line, line
            assert secret not in line, line


def test_s3a_smoke_passes_secrets_by_env_file_not_argv(tmp_path: Path) -> None:
    access, secret = _smoke_credentials()
    env, log = _fake_docker_environment(tmp_path, "none")

    result = _run_s3a_smoke(env)

    assert result.returncode == 0, result.stderr
    lines = log.read_text(encoding="utf-8").splitlines()
    state = tmp_path / "docker-state"
    # Each container still receives exactly the variables it received before.
    expected_env = {
        "atlas-s3a-minio-": [f"MINIO_ROOT_USER={access}", f"MINIO_ROOT_PASSWORD={secret}"],
        "atlas-s3a-mc-": [f"MC_HOST_atlas=http://{access}:{secret}@minio:9000"],
    }
    for prefix, variables in expected_env.items():
        _assert_env_file_container(lines, state, prefix, variables)

    _assert_no_secret_outside_spark_argv(lines, access, secret)


def test_s3a_smoke_removes_secret_env_files_when_cleanup_fails(tmp_path: Path) -> None:
    env, log = _fake_docker_environment(tmp_path, "none")
    env["FAKE_DOCKER_CLEANUP_FAIL"] = "1"

    result = _run_s3a_smoke(env)

    assert result.returncode != 0
    assert "S3A smoke cleanup could not be proven" in result.stderr
    lines = log.read_text(encoding="utf-8").splitlines()
    for prefix in ("atlas-s3a-minio-", "atlas-s3a-mc-"):
        assert not _env_file_path(_docker_run_line(lines, prefix)).exists()


@pytest.mark.xfail(
    strict=True,
    raises=AssertionError,
    reason="spark-submit --conf still passes the S3A keys in docker argv",
)
def test_s3a_spark_round_trip_keeps_secrets_out_of_argv(tmp_path: Path) -> None:
    access, secret = _smoke_credentials()
    env, log = _fake_docker_environment(tmp_path, "none")

    result = _run_s3a_smoke(env)

    assert result.returncode == 0, result.stderr
    lines = log.read_text(encoding="utf-8").splitlines()
    (spark_run,) = [line for line in lines if "spark-submit" in line]
    assert access not in spark_run
    assert secret not in spark_run


def test_s3a_probe_reconciles_beyond_short_command_timeout(tmp_path: Path) -> None:
    env, log = _fake_docker_environment(tmp_path, "spark")
    # The overall deadline must not clip the 3 s probe reconcile window: an
    # 8 s deadline was spent reaching the Spark step on a loaded host, and the
    # clipped window left the probe container behind.
    env.update(
        ATLAS_S3A_SMOKE_TIMEOUT_SECONDS="30",
        ATLAS_S3A_COMMAND_TIMEOUT_SECONDS="1",
        ATLAS_S3A_PULL_TIMEOUT_SECONDS="3",
        FAKE_DOCKER_DELAY_PROBE_INSPECTIONS="3",
    )

    # Outer safety bound only: the run ends once the probe is reconciled,
    # well inside the script's own 30 s budget (2026-10-08 run, cycle 44).
    result = subprocess.run(
        [str(S3A_SMOKE), "atlas-test-spark:latest"],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )

    assert result.returncode != 0
    assert not list((tmp_path / "docker-state").glob("container-atlas-s3a-spark-*"))
    calls = log.read_text(encoding="utf-8")
    probe_inspections = [
        line
        for line in calls.splitlines()
        if line.startswith("container inspect --format")
        and "atlas-s3a-spark-" in line
    ]
    assert len(probe_inspections) >= 5


def test_s3a_probe_reconciliation_is_clipped_to_remaining_overall_deadline(
    tmp_path: Path,
) -> None:
    env, log = _fake_docker_environment(tmp_path, "spark")
    # Separate the two outcomes by an order of magnitude instead of a tight
    # wall-clock budget (#1237). Clipped, every reconcile window is bounded by
    # the 10s overall deadline and the run takes well under 30s; unclipped,
    # the probe reconcile alone would run the full 120s pull timeout. The 60s
    # hang guard below therefore fails an unclipped run outright. A 3s
    # deadline could expire on a loaded host before the probe ever ran.
    env.update(
        ATLAS_S3A_SMOKE_TIMEOUT_SECONDS="10",
        ATLAS_S3A_COMMAND_TIMEOUT_SECONDS="120",
        ATLAS_S3A_PULL_TIMEOUT_SECONDS="120",
        FAKE_DOCKER_DELAY_PROBE_INSPECTIONS="999",
    )

    result = subprocess.run(
        [str(S3A_SMOKE), "atlas-test-spark:latest"],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )

    assert result.returncode != 0
    probe_inspections = [
        line
        for line in log.read_text(encoding="utf-8").splitlines()
        if line.startswith("container inspect --format")
        and "atlas-s3a-spark-" in line
    ]
    # cleanup_resource() polls on `sleep 0.1`, so the probe count is at most
    # about ten per second of reconcile window. Clipping to the 10s overall
    # deadline admits about a hundred; an unclipped reconcile would poll for
    # the full 120s pull timeout. Bound the clipped case with headroom rather
    # than at its own arithmetic edge -- the earlier `< 10` sat exactly on the
    # count a loaded runner produces and failed as `assert 10 < 10`.
    assert 1 <= len(probe_inspections) < 200


@pytest.mark.parametrize("failure_mode", ("remove", "malformed-inspect"))
def test_s3a_smoke_success_never_hides_unproven_cleanup(
    tmp_path: Path, failure_mode: str,
) -> None:
    env, _log = _fake_docker_environment(tmp_path, "none")
    env.update(
        ATLAS_S3A_SMOKE_TIMEOUT_SECONDS="15",
        ATLAS_S3A_COMMAND_TIMEOUT_SECONDS="3",
        ATLAS_S3A_PULL_TIMEOUT_SECONDS="3",
    )
    if failure_mode == "remove":
        env["FAKE_DOCKER_CLEANUP_FAIL"] = "1"
    else:
        env["FAKE_DOCKER_MALFORMED_INSPECT"] = "1"

    result = subprocess.run(
        [str(S3A_SMOKE), "atlas-test-spark:latest"],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=25,
        check=False,
    )

    assert result.returncode != 0
    assert "S3A smoke cleanup could not be proven" in result.stderr


@pytest.mark.parametrize(
    "signal_case",
    [
        *[
            pytest.param(
                (signal.SIGHUP, 129, "pull", "pull pgsty/silo:"),
                id=f"hup-pull-{attempt}",
            )
            for attempt in range(5)
        ],
        (signal.SIGINT, 130, "spark", "spark-submit"),
        (signal.SIGTERM, 143, "spark", "spark-submit"),
    ],
)
def test_s3a_smoke_forwards_signals_then_cleans_owned_resources(
    tmp_path: Path,
    signal_case: tuple[signal.Signals, int, str, str],
) -> None:
    interruption, expected_returncode, hang_mode, active_fragment = signal_case
    signal_name = interruption.name.removeprefix("SIG")
    env, log = _fake_docker_environment(tmp_path, hang_mode)
    env.update(
        ATLAS_S3A_SMOKE_TIMEOUT_SECONDS="30",
        ATLAS_S3A_COMMAND_TIMEOUT_SECONDS="30",
        ATLAS_S3A_PULL_TIMEOUT_SECONDS="30",
        FAKE_DOCKER_HANG_SIGNAL=signal_name,
    )
    process = _run_signalled_smoke(
        env, f"S3A smoke did not forward {interruption.name}"
    )

    calls = log.read_text(encoding="utf-8")
    # Sent from inside the bounded Docker command, to the running smoke.
    assert _signals_sent(env) == [signal_name]
    assert active_fragment in calls
    assert process.returncode == expected_returncode
    if hang_mode == "pull":
        assert "network create" not in calls
    else:
        assert all(
            resource in calls
            for resource in (
                "atlas-s3a-spark-",
                "atlas-s3a-mc-",
                "atlas-s3a-minio-",
                "network inspect --format",
            )
        )
        assert "network rm atlas-s3a-smoke-" in calls


@pytest.mark.parametrize(
    "transition_case",
    [
        ("command-launch-window", "spark", "run Spark S3A round trip"),
        ("command-exit-window", "none", "run Spark S3A round trip"),
        ("cleanup-entry", "none", ""),
    ],
)
def test_s3a_smoke_handles_signals_at_child_ownership_transitions(
    tmp_path: Path, transition_case: tuple[str, str, str]
) -> None:
    signal_phase, hang_mode, signal_label = transition_case
    env, log = _fake_docker_environment(tmp_path, hang_mode)
    event_log = tmp_path / "events.log"
    # Cancellation can precede fake Docker registration. Its absent-probe
    # reconciliation must fit inside the unchanged 30s outer process guard.
    env.update(
        ATLAS_S3A_TEST_SIGNAL_PHASE=signal_phase,
        ATLAS_S3A_TEST_SIGNAL_NAME="TERM",
        ATLAS_S3A_TEST_SIGNAL_LABEL=signal_label,
        ATLAS_S3A_TEST_EVENT_LOG=str(event_log),
        ATLAS_S3A_SMOKE_TIMEOUT_SECONDS="30",
        ATLAS_S3A_COMMAND_TIMEOUT_SECONDS="30",
        ATLAS_S3A_PULL_TIMEOUT_SECONDS="3",
    )

    result = subprocess.run(
        [str(S3A_SMOKE), "atlas-test-spark:latest"],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )

    calls = log.read_text(encoding="utf-8")
    assert result.returncode == 143
    assert "network rm atlas-s3a-smoke-" in calls
    if signal_phase.startswith("command-"):
        assert not event_log.exists()


def test_s3a_smoke_reaps_child_when_interruption_is_repeated(tmp_path: Path) -> None:
    env, log = _fake_docker_environment(tmp_path, "spark,cleanup")
    # TERM from inside the hung Spark probe, then INT from inside the hung
    # cleanup command that TERM leads to: the second signal always reaches a
    # smoke that is still waiting on its cleanup child.
    env.update(
        ATLAS_S3A_SMOKE_TIMEOUT_SECONDS="30",
        ATLAS_S3A_COMMAND_TIMEOUT_SECONDS="30",
        ATLAS_S3A_PULL_TIMEOUT_SECONDS="30",
        FAKE_DOCKER_HANG_SIGNAL="TERM",
        FAKE_DOCKER_CLEANUP_SIGNAL="INT",
    )
    process = _run_signalled_smoke(
        env, "S3A smoke did not reap its child after repeated signals"
    )

    # Each entry is written only after `kill -0` proved the smoke was running.
    assert _signals_sent(env) == ["TERM", "INT"]
    assert process.returncode == 143
    assert "network rm atlas-s3a-smoke-" in log.read_text(encoding="utf-8")


def test_s3a_smoke_preserves_signal_status_and_retries_interrupted_cleanup(
    tmp_path: Path,
) -> None:
    env, log = _fake_docker_environment(tmp_path, "cleanup")
    # The first cleanup `rm` sends the TERM once it has registered its hang,
    # so the interrupted attempt is that rm and the retry finds the marker.
    env.update(
        ATLAS_S3A_SMOKE_TIMEOUT_SECONDS="30",
        ATLAS_S3A_COMMAND_TIMEOUT_SECONDS="30",
        ATLAS_S3A_PULL_TIMEOUT_SECONDS="30",
        FAKE_DOCKER_CLEANUP_SIGNAL="TERM",
    )
    process = _run_signalled_smoke(
        env, "S3A smoke did not finish cleanup after SIGTERM"
    )

    calls = log.read_text(encoding="utf-8")
    assert _signals_sent(env) == ["TERM"]
    assert process.returncode == 143
    assert calls.count("rm -f atlas-s3a-minio-") >= 2
    assert "network rm atlas-s3a-smoke-" in calls


@pytest.mark.parametrize("runner_mode", ["term-resistant", "stopped"])
def test_s3a_smoke_kills_runner_that_never_publishes_readiness(
    tmp_path: Path, runner_mode: str
) -> None:
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    runner_tmp = tmp_path / "runner-tmp"
    runner_tmp.mkdir()
    pid_log = tmp_path / "runner-pids.log"
    fake_python = fake_bin / "python3"
    fake_python.write_text(
        "#!/usr/bin/env bash\n"
        "trap '' HUP INT TERM\n"
        "ready_dirs=( \"$TMPDIR\"/atlas-s3a-ready.* )\n"
        ": > \"${ready_dirs[0]}/.forced.pending\"\n"
        "printf '%s\\n' \"$$\" >> \"$FAKE_RUNNER_PID_LOG\"\n"
        "if [[ \"$FAKE_RUNNER_MODE\" = stopped ]]; then kill -STOP \"$$\"; fi\n"
        "exec tail -f /dev/null\n",
        encoding="utf-8",
    )
    fake_python.chmod(0o755)
    env = {
        **os.environ,
        "PATH": f"{fake_bin}:{os.environ['PATH']}",
        "FAKE_RUNNER_PID_LOG": str(pid_log),
        "FAKE_RUNNER_MODE": runner_mode,
        "TMPDIR": str(runner_tmp),
        "ATLAS_S3A_SMOKE_TIMEOUT_SECONDS": "2",
        "ATLAS_S3A_COMMAND_TIMEOUT_SECONDS": "1",
        "ATLAS_S3A_PULL_TIMEOUT_SECONDS": "1",
    }

    # A hang guard, not a speed assertion (#1237). The run takes about a second
    # when idle, but this test failed on an idle machine too, so the old 7s
    # bound was not the only load-sensitive part: see _process_has_exited
    # below. What this test proves is the outcome -- the script exits non-zero
    # and no runner survives it. A script that waited on the TERM-resistant
    # runner instead of killing it would never exit and trips this guard.
    result = subprocess.run(
        [str(S3A_SMOKE), "atlas-test-spark:latest"],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=_PROCESS_BARRIER_SECONDS,
        check=False,
    )

    assert result.returncode != 0
    for pid in map(int, pid_log.read_text(encoding="utf-8").splitlines()):
        assert _wait_for_exit(pid), f"runner {pid} survived the S3A smoke"
    assert not list(runner_tmp.glob("atlas-s3a-ready.*"))


def test_s3a_probe_verdict_is_an_explicit_check_not_a_stripped_assert():
    """`assert` is removed under `python -O`; the round-trip verdict must always run (E1-13)."""
    probe = S3A_PROBE.read_text(encoding="utf-8")
    assert "assert rows ==" not in probe
    assert 'raise SystemExit(f"S3A round-trip mismatch' in probe
