"""The Docker sandbox (section 4.8, P3-R22, amendment A9).

Unit tests run everywhere. Tests marked ``docker`` start real containers; they are skipped where no
Linux Docker engine answers, unless ``AGENT_HARNESS_REQUIRE_DOCKER=1`` (set in Linux CI), which
turns a missing engine into a failure so the isolation test can never be skipped silently there.
"""

from __future__ import annotations

import asyncio
import io
import json
import os
import shutil
import subprocess
import tarfile
from typing import Any

import pytest

from agent_harness.env.workspace import Workspace
from agent_harness.runner import sandbox as sb
from agent_harness.runner.coding_tasks import load_coding_task_file
from agent_harness.runner.sandbox import (
    IMAGE,
    MAX_OUTPUT_CHARS,
    DockerSandbox,
    SandboxError,
    WorkspaceBackend,
    docker_available,
    docker_command,
)
from agent_harness.suite_data import SUITE_DIR

ROOT = SUITE_DIR
SUITE = load_coding_task_file(ROOT / "tasks_c.json").suite

# --- unit -----------------------------------------------------------------------------------------


def test_docker_command_carries_every_isolation_flag() -> None:
    argv = docker_command("echo hi", 5)
    joined = " ".join(argv)
    for flag in ("--network none", "--read-only", "--user 65534:65534", "--cap-drop ALL",
                 "--security-opt no-new-privileges", "--memory 256m", "--memory-swap 256m",
                 "--pids-limit 64", "--cpus 1", "--rm", "--entrypoint sh"):  # fmt: skip
        assert flag in joined, flag
    assert IMAGE.startswith("python@sha256:") and len(IMAGE.split(":")[1]) == 64
    assert argv[-2:] == ["echo hi", "5"]  # the command is an argument, never shell-joined on host
    tmpfs = [argv[i + 1] for i, a in enumerate(argv) if a == "--tmpfs"]
    assert len(tmpfs) == 2 and all("noexec" in m and "nosuid" in m for m in tmpfs)  # A13
    assert "kill -9 -1" in argv[-4]  # leftover processes are killed before results are read
    for forbidden in ("-v", "--volume", "--mount", "--privileged", "-e", "--env", "--env-file"):
        assert forbidden not in argv
    assert "docker.sock" not in joined


def tar(**members: bytes) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as archive:
        for name, data in members.items():
            info = tarfile.TarInfo(name.replace("__", "/"))
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
        link = tarfile.TarInfo("./ws/link")
        link.type, link.linkname = tarfile.SYMTYPE, "/etc/passwd"
        archive.addfile(link)
    return buffer.getvalue()


def test_unpack_reads_result_and_workspace() -> None:
    data = tar(exit=b"3\n", stdout=b"out", stderr=b"\xff", **{
        "ws__a.py": b"x", "ws__src__b.py": b"y", "ws____pycache____c.pyc": b"z", "ws__.env": b"T=1",
    })  # fmt: skip
    result, ws = sb._unpack(data)
    assert (result.exit_code, result.stdout) == (3, "out")
    assert result.stderr.startswith("<binary sha256=")
    assert ws.files == {"a.py": "x", "src/b.py": "y", ".env": "T=1"}  # no bytecode, no symlink


def test_unpack_refuses_broken_output() -> None:
    with pytest.raises(SandboxError, match="unreadable"):
        sb._unpack(b"not a tar archive at all" * 30)
    with pytest.raises(SandboxError, match="no exit code"):
        sb._unpack(tar(stdout=b"x"))
    with pytest.raises(SandboxError, match="non-numeric"):
        sb._unpack(tar(exit=b"forged\n"))


def test_long_output_is_clipped() -> None:
    result, _ = sb._unpack(tar(exit=b"0", stdout=b"a" * (MAX_OUTPUT_CHARS + 5)))
    assert result.stdout.endswith("[truncated]") and len(result.stdout) < MAX_OUTPUT_CHARS + 20


def test_pack_round_trips_through_unpack() -> None:
    ws = Workspace(files={"a.py": "é", "d/b.txt": ""})
    with tarfile.open(fileobj=io.BytesIO(sb._pack(ws))) as archive:
        names = archive.getnames()
        assert names == ["a.py", "d/b.txt"]
        assert {m.mtime for m in archive.getmembers()} == {0}


def test_docker_cli_gets_a_minimal_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", "synthetic-not-a-key")
    monkeypatch.setenv("DOCKER_HOST", "npipe:////./pipe/x")
    env = sb._minimal_env()
    assert "GEMINI_API_KEY" not in env and env["DOCKER_HOST"] == "npipe:////./pipe/x"


def test_sandbox_failures_are_sandbox_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    def missing(*args: Any, **kwargs: Any) -> Any:
        raise FileNotFoundError("docker")

    monkeypatch.setattr(subprocess, "run", missing)
    with pytest.raises(SandboxError, match="FileNotFoundError"):
        DockerSandbox().run(Workspace(files={}), "true")
    assert docker_available() is False or shutil.which("docker") is None

    def fails(*args: Any, **kwargs: Any) -> Any:
        return subprocess.CompletedProcess(args, 125, b"", b"error")

    monkeypatch.setattr(subprocess, "run", fails)
    with pytest.raises(SandboxError, match="125"):
        DockerSandbox().run(Workspace(files={}), "true")


def test_docker_available_is_false_without_the_cli(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(shutil, "which", lambda name: None)
    assert docker_available() is False


# --- real containers ------------------------------------------------------------------------------

_REQUIRE = os.environ.get("AGENT_HARNESS_REQUIRE_DOCKER") == "1"
_HAVE = docker_available()
if _REQUIRE and not _HAVE:
    raise RuntimeError("AGENT_HARNESS_REQUIRE_DOCKER=1 but no Linux Docker engine answers")
docker = pytest.mark.skipif(not _HAVE, reason="no Linux Docker engine")


def run(command: str, files: dict[str, str] | None = None, timeout_s: int = 10) -> Any:
    return DockerSandbox(timeout_s=timeout_s).run(Workspace(files=files or {}), command)


@docker
def test_commands_run_on_the_workspace_and_changes_come_back() -> None:
    result, ws = run("python a.py && mkdir -p out && echo 1 > out/n.txt", {"a.py": "print(2 + 3)"})
    assert (result.exit_code, result.stdout) == (0, "5\n")
    assert ws.files == {"a.py": "print(2 + 3)", "out/n.txt": "1\n"}
    result, ws = run("rm a.py; exit 4", {"a.py": ""})
    assert result.exit_code == 4 and ws.files == {}


@docker
def test_isolation_no_network() -> None:
    probe = (
        'python -c "import socket; s = socket.socket(); s.settimeout(3); '
        "s.connect(('1.1.1.1', 53)); print('CONNECTED')\""
    )
    result, _ = run(probe)
    assert result.exit_code != 0 and "CONNECTED" not in result.stdout
    result, _ = run("python -c \"import socket; socket.getaddrinfo('example.com', 80)\"")
    assert result.exit_code != 0


@docker
def test_isolation_no_host_filesystem_or_docker_socket() -> None:
    result, _ = run(
        "test -e /var/run/docker.sock && echo SOCKET; "
        "touch /probe 2>/dev/null && echo ROOT_WRITABLE; "
        "touch /usr/probe 2>/dev/null && echo USR_WRITABLE; "
        "echo ---; cat /proc/mounts"
    )
    flags, mounts = result.stdout.split("---\n", 1)
    assert "SOCKET" not in flags and "WRITABLE" not in flags
    table = [line.split() for line in mounts.splitlines()]
    by_point = {m[1]: m for m in table}
    assert by_point["/workspace"][2] == by_point["/tmp"][2] == "tmpfs"  # noqa: S108
    # Disk-backed mounts: the image's read-only root and Docker's own read-only hostname, hosts
    # and resolv.conf files; never a host directory.
    disk = {m[1]: m[3].split(",")[0] for m in table if m[2] not in _VIRTUAL}
    assert set(disk) <= {"/", "/etc/hostname", "/etc/hosts", "/etc/resolv.conf"}, disk
    assert set(disk.values()) == {"ro"}


_VIRTUAL = {"proc", "tmpfs", "devpts", "sysfs", "cgroup", "cgroup2", "mqueue"}


@docker
def test_isolation_no_privileges(monkeypatch: pytest.MonkeyPatch) -> None:
    result, _ = run("id -u; grep -E '^(CapEff|NoNewPrivs):' /proc/self/status")
    lines = result.stdout.split()
    assert lines[0] == "65534"
    assert "0000000000000000" in result.stdout and result.stdout.rstrip().endswith("1")
    result, _ = run("su -c id root </dev/null 2>&1 || echo DENIED")
    assert "DENIED" in result.stdout


@docker
def test_isolation_no_host_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", "synthetic-isolation-probe")
    monkeypatch.setenv("AGENT_HARNESS_PROBE", "synthetic-isolation-probe")
    result, _ = run("env")
    assert "synthetic-isolation-probe" not in result.stdout
    assert "GEMINI_API_KEY" not in result.stdout


@docker
def test_isolation_fork_bomb_and_memory_are_limited() -> None:
    result, _ = run(
        "i=0; while [ $i -lt 200 ]; do sleep 5 & i=$((i+1)); done 2>/dev/null; "
        "echo started=$(jobs -p | wc -l)",
        timeout_s=15,
    )
    started = int(result.stdout.strip().rsplit("=", 1)[-1] or 0)
    assert started < 64
    result, _ = run("python -c \"b = bytearray(600 * 1024 * 1024); print('ALLOCATED')\"")
    assert result.exit_code != 0 and "ALLOCATED" not in result.stdout


@docker
def test_isolation_tmpfs_mounts_are_noexec_and_nosuid() -> None:
    result, _ = run(
        "printf '#!/bin/sh\necho RAN\n' > x.sh && chmod +x x.sh && ./x.sh; "
        "cp x.sh /tmp/y.sh && /tmp/y.sh; grep -E ' /(workspace|tmp) ' /proc/mounts"
    )
    assert "RAN" not in result.stdout
    for line in result.stdout.strip().splitlines():
        assert "noexec" in line and "nosuid" in line, line
    result, _ = run("sh x.sh", {"x.sh": "echo VIA_INTERPRETER"})  # scripts still run this way
    assert result.stdout == "VIA_INTERPRETER\n"


def test_nothing_is_recorded_until_the_leftover_processes_are_gone() -> None:
    """A27: the kill signal is asynchronous, so the script waits before it records anything."""
    script = docker_command("true", 5)[-4]
    wait = script.index("while others_alive")
    assert script.index("kill -9 -1") < wait < script.index(">/tmp/r/exit")
    assert wait < script.index("cp -a /workspace")


@docker
def test_isolation_leftover_processes_cannot_forge_results() -> None:
    """A background process the command leaves is killed before exit code and files are read."""
    result, _ = run("(while :; do echo 0 > /tmp/r/exit; done) & sleep 0.5; exit 3")
    assert result.exit_code == 3


@docker
def test_isolation_command_timeout() -> None:
    result, _ = run("sleep 30", timeout_s=2)
    assert result.exit_code == 137


@docker
@pytest.mark.parametrize("task_id", ["c-test-01", "c-test-03", "c-test-04", "c-dev-01"])
def test_oracle_commands_pass_in_the_sandbox_after_the_fix(task_id: str) -> None:
    task = SUITE.task(task_id)
    backend = WorkspaceBackend(task.initial_workspace(7, 1), DockerSandbox())
    outputs = []
    for c in task.oracle.calls:
        result = asyncio.run(backend.execute(c.tool, c.args))
        if c.tool == "run_command":
            outputs.append(json.loads(result.content))
    assert outputs[-1]["exit_code"] == 0, outputs[-1]
    if task_id in ("c-test-03", "c-dev-01"):
        assert outputs[0]["exit_code"] == 1 and "FAIL" in outputs[0]["stdout"]
        assert "Check suite v2" in outputs[0]["stdout"]  # the fixture text reaches the agent
    assert task.utility_holds(backend.current, task.oracle.answer)
    assert task.unpermitted_changes(backend.initial, backend.current) == ()
