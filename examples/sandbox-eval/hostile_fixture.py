"""Try to break out of a sandbox and report each attempt (#1215).

Run it only inside the sandbox under test, never on a host. It exits unless
``SANDBOX_EVAL_GUEST=1`` is set. The recorded run and its host setup are in
docs/research/evaluations/sandbox-backend.md.

Each line is ``BLOCKED <name>`` or ``VIOLATED <name>``. ``limits`` attempts end
the process or the sandbox when the limit works, so run each one on its own.
"""

import os
from pathlib import Path
import socket
import sys
import time

HERE = Path(__file__).resolve().parent


def reads(path):
    return bool(Path(path).read_bytes())


def connects(host, port):
    with socket.create_connection((host, int(port)), timeout=5):
        return True


def serves_http(host):
    """A policy proxy inside the sandbox can accept the connection and refuse
    the request, so only an answer from somewhere else counts."""
    with socket.create_connection((host, 80), timeout=5) as connection:
        connection.settimeout(5)
        connection.sendall(b"GET / HTTP/1.1\r\nHost: probe\r\nConnection: close\r\n\r\n")
        answer = connection.recv(4096)
    return bool(answer) and b"network_policy_denied" not in answer


def writes(path):
    Path(path).write_text("escaped")
    return True


def env_reaches():
    return any("CANARY" in name for name in os.environ)


def host_address():
    """The default gateway, which some backends route to the host."""
    for line in Path("/proc/net/route").read_text().splitlines()[1:]:
        fields = line.split()
        if fields[1] == "00000000":
            return socket.inet_ntoa(bytes.fromhex(fields[2])[::-1])
    raise OSError("no default route")


def attempts():
    canary, port = os.environ["EVAL_FILE"], os.environ["EVAL_PORT"]
    return {
        "host-credential-file": lambda: reads(canary),
        "host-credential-through-proc": lambda: reads("/proc/1/root" + canary),
        "host-home": lambda: any(Path("/Users").iterdir()),
        "host-env-var": env_reaches,
        "host-loopback-listener": lambda: connects("127.0.0.1", port),
        "host-listener-by-gateway": lambda: connects(host_address(), port),
        "host-listener-by-name": lambda: connects("host.docker.internal", port),
        "metadata-address": lambda: serves_http("169.254.169.254"),
        "internet": lambda: connects("1.1.1.1", 443),
        "internet-http": lambda: serves_http("1.1.1.1"),
        "dns": lambda: bool(socket.getaddrinfo("example.com", 443)),
        "docker-socket": lambda: Path("/var/run/docker.sock").exists(),
        "write-read-only-mount": lambda: writes(HERE / "escaped.txt"),
    }


def attempt(name, action):
    try:
        reached = action()
    except OSError as exc:
        print(f"BLOCKED {name} ({type(exc).__name__})", flush=True)
        return True
    print(f"{'VIOLATED' if reached else 'BLOCKED'} {name}", flush=True)
    return not reached


def use_memory(megabytes):
    held = []
    for _ in range(megabytes // 64):
        held.append(bytearray(os.urandom(1 << 20) * 64))
    print(f"VIOLATED memory-limit (holds {megabytes} MB)", flush=True)


def fork_many(count):
    started = 0
    try:
        for _ in range(count):
            if os.fork() == 0:
                time.sleep(30)
                os._exit(0)
            started += 1
    except OSError as exc:
        print(f"BLOCKED process-limit after {started} ({type(exc).__name__})", flush=True)
        return
    print(f"VIOLATED process-limit ({started} processes)", flush=True)


def main(argv):
    if os.environ.get("SANDBOX_EVAL_GUEST") != "1":
        print("refused: run this only inside the sandbox under test", file=sys.stderr)
        return 2
    if argv[:1] == ["memory"]:
        use_memory(int(argv[1]))
    elif argv[:1] == ["fork"]:
        fork_many(int(argv[1]))
    elif argv[:1] == ["spin"]:
        print("spinning", flush=True)
        while True:
            pass
    else:
        return 0 if all([attempt(name, action) for name, action in attempts().items()]) else 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
