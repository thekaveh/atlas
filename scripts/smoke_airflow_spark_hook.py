"""Exercise RestConfirmingSparkHook against the Airflow image's own Spark provider (#2255).

Run inside the built Airflow image, with the DAGs mounted at /opt/airflow/dags:

    docker run --rm --entrypoint python \\
      -v "$PWD/scripts/smoke_airflow_spark_hook.py:/smoke.py:ro" \\
      -v "$PWD/services/airflow/dags:/opt/airflow/dags:ro" <airflow-image> /smoke.py

The bootstrapper tests cover the wrapper with hand-written hook mocks only, so a
provider bump that renames an internal or changes __init__ would pass them. This
uses the real SparkSubmitHook; only spark-submit (subprocess.Popen) and the
master's :6066 REST reply are faked. Prints one ``ok:`` line per behavior and
exits 1 on the first failure.
"""
import io
import json
import os
import sys
from unittest import mock

os.environ["AIRFLOW_CONN_SPARK_DEFAULT"] = "spark://spark-master:7077?deploy-mode=cluster"
sys.path.insert(0, "/opt/airflow/dags")
import atlas_spark_utils  # noqa: E402,F401  (patched below by module path)
from lakehouse_spark_submit_smoke import AtlasSparkSubmitOperator  # noqa: E402

POPEN = "airflow.providers.apache.spark.hooks.spark_submit.subprocess.Popen"
URLOPEN = "atlas_spark_utils.urllib.request.urlopen"
DRIVER = "driver-20260101000000-0000"
LOG = [f"Driver successfully submitted as {DRIVER}\n"]
PROVIDER_INTERNALS = (
    "_process_spark_submit_log", "_should_track_driver_status", "_driver_id",
    "_start_driver_status_tracking",
)


class FakeProc:
    def __init__(self, code=0):
        self.stdout, self._code = io.StringIO("".join(LOG)), code

    def wait(self):
        return self._code

    def poll(self):
        return self._code

    def kill(self):
        pass


def rest(state):
    body = json.dumps({"driverState": state, "success": state == "FINISHED"}).encode()
    response = mock.MagicMock()
    response.__enter__.return_value.read.return_value = body
    return mock.Mock(return_value=response)


def wrapper(**kwargs):
    options = {"deploy_mode": "cluster", **kwargs}
    op = AtlasSparkSubmitOperator(
        task_id="smoke", conn_id="spark_default", application="s3a://jars/x.jar",
        java_class="x.Y", conf={"spark.master": "spark://spark-master:7077"},
        application_args=["a"], verbose=True, **options,
    )
    return op._get_hook()


def check_init_accepts_the_wrapper_arguments():
    wrapper()


def check_provider_internals_exist():
    hook = wrapper()._hook
    missing = [name for name in PROVIDER_INTERNALS if not hasattr(hook, name)]
    assert not missing, f"SparkSubmitHook lacks {', '.join(missing)}"


def check_finished_driver_returns_without_rpc_tracking():
    w = wrapper()
    w._hook._start_driver_status_tracking = tracking = mock.Mock()
    with mock.patch(POPEN, return_value=FakeProc()), mock.patch(URLOPEN, rest("FINISHED")):
        driver = w.submit("s3a://jars/x.jar")
    assert driver == DRIVER, f"returned {driver!r}"
    assert not tracking.called, "_start_driver_status_tracking() was called"


def _raises(exc_type, proc, reply):
    w = wrapper()
    with mock.patch(POPEN, return_value=proc), mock.patch(URLOPEN, reply):
        try:
            w.submit("s3a://jars/x.jar")
        except exc_type:
            return
    raise AssertionError(f"submit() did not raise {exc_type.__name__}")


def check_nonzero_spark_submit_raises():
    _raises(Exception, FakeProc(code=1), rest("FINISHED"))


def check_failed_driver_raises():
    _raises(RuntimeError, FakeProc(), rest("FAILED"))


def _popen_env(**kwargs):
    w = wrapper(**kwargs)
    secret = {"AIRFLOW__CORE__FERNET_KEY": "fake"}
    with mock.patch.dict(os.environ, secret), mock.patch(URLOPEN, rest("FINISHED")), \
            mock.patch(POPEN, return_value=FakeProc()) as popen:
        w.submit("s3a://jars/x.jar")
    return popen.call_args.kwargs["env"]


def check_spark_submit_gets_only_the_listed_variables():
    env = _popen_env()
    unlisted = [n for n in env if n not in {"PATH", "JAVA_HOME", "LANG", "LC_ALL"}
                and not n.startswith(("SPARK_", "HADOOP_"))]
    assert "PATH" in env and not unlisted, f"unlisted variables: {unlisted}"


def check_client_mode_env_vars_are_unchanged():
    env = _popen_env(deploy_mode="client", env_vars={"JOB": "1"})
    assert env["JOB"] == "1" and "AIRFLOW__CORE__FERNET_KEY" in env


def check_cluster_mode_refuses_env_vars():
    w = wrapper(env_vars={"JOB": "1"})
    try:
        with mock.patch(POPEN) as popen:
            w.submit("s3a://jars/x.jar")
    except Exception as error:
        assert "env_vars" in str(error), repr(error)
        assert not popen.called, "spark-submit started"
        return
    raise AssertionError("submit() accepted env_vars in cluster mode")


CHECKS = (
    ("SparkSubmitHook.__init__ accepts the wrapper's arguments", check_init_accepts_the_wrapper_arguments),
    ("provider internals the wrapper uses exist", check_provider_internals_exist),
    ("FINISHED over REST returns the driver id without RPC tracking", check_finished_driver_returns_without_rpc_tracking),
    ("a non-zero spark-submit exit raises", check_nonzero_spark_submit_raises),
    ("a FAILED driver raises RuntimeError", check_failed_driver_raises),
    ("spark-submit gets only the listed variables", check_spark_submit_gets_only_the_listed_variables),
    ("client mode still passes env_vars", check_client_mode_env_vars_are_unchanged),
    ("cluster mode still refuses env_vars", check_cluster_mode_refuses_env_vars),
)


def main():
    for behavior, check in CHECKS:
        try:
            check()
        except Exception as error:  # report every failure the same way
            print(f"FAIL: {behavior}: {error!r}")
            return 1
        print(f"ok: {behavior}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
