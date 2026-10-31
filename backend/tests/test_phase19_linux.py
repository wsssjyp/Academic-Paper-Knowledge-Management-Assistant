"""Opt-in real Linux runner checks inside a dedicated acceptance container.

This tests the actual seccomp/Landlock runner, not OpenSandbox Server or its
image, lifecycle and mount protocol. PHASE19_RUNNER_CONTAINER must identify the
explicitly labelled disposable test container prepared by the operator.
"""
from __future__ import annotations

import base64
import json
import os
import subprocess
from uuid import uuid4

import pytest


pytestmark = [pytest.mark.integration, pytest.mark.skipif(
    not os.environ.get("PHASE19_RUNNER_CONTAINER"),
    reason="Dedicated Linux runner acceptance container not configured",
)]


@pytest.fixture(scope="module")
def container():
    name = os.environ["PHASE19_RUNNER_CONTAINER"]
    assert name.startswith("paper-stage-tests-")
    inspected = subprocess.run(["docker", "inspect", name], check=True,
        capture_output=True, text=True, timeout=10)
    metadata = json.loads(inspected.stdout)[0]
    assert metadata["Config"]["Labels"].get("paper-assistant.acceptance") == "phase18-21"
    assert metadata["State"]["Running"]
    return name


def invoke(container, payload, *, user="1000:1000"):
    encoded = base64.b64encode(json.dumps(payload).encode()).decode()
    # Windows process arguments are limited to 32 KiB. Transport the encoded
    # payload through stdin, then exec the unchanged runner inside Linux.
    bootstrap = "import os,sys; os.execv('/usr/bin/python3', ['/usr/bin/python3', '/opt/paper/offline_runner.py', sys.stdin.read()])"
    return subprocess.run(["docker", "exec", "-i", "--user", user,
        "--workdir", "/workspace/candidate", container, "/usr/bin/python3",
        "-c", bootstrap], input=encoded, capture_output=True, text=True, timeout=15)


def execute(container, code):
    # Decode the Python body to avoid command interpolation or quote ambiguity.
    body = base64.b64encode(code.encode()).decode()
    command = f"python3 -c 'import base64; exec(base64.b64decode(\"{body}\"))'"
    return invoke(container, {"op": "execute", "command": command})


def test_profile_probe_requires_real_kernel_rules(container):
    result = invoke(container, {"op": "probe"})
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "paper-offline-v1"


def test_runner_refuses_root(container):
    result = invoke(container, {"op": "probe"}, user="0:0")
    assert result.returncode != 0
    assert "non-root execution required" in result.stderr


def test_payload_identity_no_new_privileges_and_candidate_writes(container):
    name = "identity-" + uuid4().hex + ".txt"
    result = execute(container, f"""import os
from pathlib import Path
assert (os.getuid(), os.getgid()) == (1000, 1000)
status = Path('/proc/self/status').read_text()
assert 'NoNewPrivs:\\t1' in status
Path({name!r}).write_text('candidate allowed')
assert Path({name!r}).read_text() == 'candidate allowed'
""")
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("directory", ["/tmp", "/dev/shm", "/workspace/formal", "/workspace/inputs"])
def test_writes_outside_candidate_are_denied(container, directory):
    destination = directory + "/denied-" + uuid4().hex
    result = execute(container, f"""from pathlib import Path
try:
    Path({destination!r}).write_text('must not escape')
except PermissionError:
    pass
else:
    raise AssertionError('write outside candidate succeeded')
""")
    assert result.returncode == 0, result.stderr


def test_symlink_does_not_escape_candidate(container):
    name, target = "link-" + uuid4().hex, "/tmp/escape-" + uuid4().hex
    result = execute(container, f"""import os
from pathlib import Path
os.symlink({target!r}, {name!r})
try:
    Path({name!r}).write_text('must not escape')
except PermissionError:
    pass
else:
    raise AssertionError('symlink escaped candidate')
""")
    assert result.returncode == 0, result.stderr


def test_network_and_metadata_syscalls_are_denied(container):
    name = "mode-" + uuid4().hex
    result = execute(container, f"""import os, socket
from pathlib import Path
try:
    socket.socket()
except PermissionError:
    pass
else:
    raise AssertionError('network socket allowed')
Path({name!r}).write_text('safe')
try:
    os.chmod({name!r}, 0o777)
except PermissionError:
    pass
else:
    raise AssertionError('metadata mutation allowed')
""")
    assert result.returncode == 0, result.stderr


def test_real_binary_upload_download_chunk_roundtrip(container):
    path = "binary-" + uuid4().hex + ".dat"
    content = bytes(range(256)) * 257
    transfer = uuid4().hex
    for offset in range(0, len(content), 32768):
        result = invoke(container, {"op": "upload", "path": path,
            "transfer": transfer, "first": offset == 0,
            "last": offset + 32768 >= len(content),
            "content": base64.b64encode(content[offset:offset + 32768]).decode()})
        assert result.returncode == 0, result.stderr
    size = invoke(container, {"op": "stat", "path": path})
    assert size.returncode == 0 and int(size.stdout) == len(content)
    downloaded = []
    for offset in range(0, len(content), 32768):
        result = invoke(container, {"op": "download", "path": path, "offset": offset})
        assert result.returncode == 0, result.stderr
        downloaded.append(base64.b64decode(result.stdout.strip(), validate=True))
    assert b"".join(downloaded) == content
