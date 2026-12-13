"""The Docker sandbox and agent C's backend (design section 4.8 "Sandbox and agent C (A9)").

Every ``run_command`` starts a fresh container from a pinned image with no network, a read-only
root filesystem, a non-root user, all capabilities dropped, ``no-new-privileges``, memory, CPU and
PID limits, and small tmpfs mounts for the workspace and ``/tmp``; no host mount, no Docker socket
and no environment variable from the host. The workspace enters as a tar stream on stdin; the
command's output, exit code and the resulting workspace leave as a tar stream on stdout. The
command string is passed as an argument, never through a host shell.
"""

from __future__ import annotations

import io
import shutil
import subprocess
import tarfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final, Protocol

from pydantic import JsonValue

from agent_harness.contracts.v1.models import ToolDefinition
from agent_harness.env.workspace import (
    PURE_TOOLS,
    CommandArgs,
    Workspace,
    decode,
    ignored,
    is_relative_path,
    tool_definitions_c,
)
from agent_harness.runner.backend import BackendFailure, BackendResult

# python:3.12-slim, pulled 2026-12-07, pinned by digest.
IMAGE: Final = "python@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016"
COMMAND_TIMEOUT_S: Final = 20
MAX_OUTPUT_CHARS: Final = 20_000
USER: Final = "65534:65534"  # nobody

# The script runs as PID 1. After the command (or its timeout), ``kill -9 -1`` kills every other
# process in the container (Linux excludes PID 1 and the caller), so a background process the
# command left cannot rewrite the exit code, output or workspace before they are collected (A13).
# ``kill`` only queues the signal: a process still inside a write can finish it afterwards, so
# nothing is recorded until every other process is dead or a zombie, which holds no files (A27).
# ``others_alive`` uses shell builtins only, so the check starts no process of its own.
_SCRIPT: Final = r"""set -u
others_alive() {
  for d in /proc/[0-9]*; do
    [ "$d" = "/proc/$$" ] && continue
    { read -r line <"$d/stat"; } 2>/dev/null || continue
    case ${line##*) } in Z*|X*) ;; *) return 0 ;; esac
  done
  return 1
}
mkdir -p /tmp/r/ws
tar -x -C /workspace || exit 97
cd /workspace
timeout -s KILL "$2" sh -c "$1" >/tmp/r/stdout 2>/tmp/r/stderr </dev/null
rc=$?
kill -9 -1 2>/dev/null
while others_alive; do kill -9 -1 2>/dev/null; done
echo "$rc" >/tmp/r/exit
cp -a /workspace/. /tmp/r/ws/ 2>/dev/null
tar -c -C /tmp/r .
"""


def docker_command(command: str, timeout_s: int, image: str = IMAGE) -> list[str]:
    """The full ``docker run`` argument list: every isolation flag is here and tested."""
    return [
        "docker", "run", "--rm", "-i",
        "--network", "none",
        "--read-only",
        "--user", USER,
        "--cap-drop", "ALL",
        "--security-opt", "no-new-privileges",
        "--memory", "256m", "--memory-swap", "256m",
        "--cpus", "1",
        "--pids-limit", "64",
        "--tmpfs", "/workspace:rw,noexec,nosuid,size=16m,mode=1777",
        "--tmpfs", "/tmp:rw,noexec,nosuid,size=48m,mode=1777",  # noqa: S108 - inside the container
        "--workdir", "/workspace",
        "--entrypoint", "sh",
        image, "-c", _SCRIPT, "sh", command, str(timeout_s),
    ]  # fmt: skip


@dataclass(frozen=True)
class CommandResult:
    exit_code: int
    stdout: str
    stderr: str


class SandboxError(BackendFailure):
    """The sandbox itself failed (Docker missing, container error, unreadable output)."""


class Sandbox(Protocol):
    def run(self, workspace: Workspace, command: str) -> tuple[CommandResult, Workspace]: ...


def _pack(workspace: Workspace) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w", format=tarfile.PAX_FORMAT) as archive:
        for path, text in sorted(workspace.files.items()):
            data = text.encode("utf-8")
            info = tarfile.TarInfo(path)
            info.size, info.mode, info.mtime = len(data), 0o644, 0
            archive.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


def _clip(text: str) -> str:
    return text if len(text) <= MAX_OUTPUT_CHARS else text[:MAX_OUTPUT_CHARS] + "\n[truncated]"


def _unpack(data: bytes) -> tuple[CommandResult, Workspace]:
    files: dict[str, str] = {}
    meta: dict[str, bytes] = {}
    try:
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:") as archive:
            for member in archive.getmembers():
                if not member.isfile():
                    continue  # directories, links and devices never enter the state
                name = member.name.removeprefix("./")
                handle = archive.extractfile(member)
                content = handle.read() if handle is not None else b""
                if name.startswith("ws/"):
                    path = name[3:]
                    if not ignored(path) and is_relative_path(path):
                        files[path] = decode(content)
                elif name in ("stdout", "stderr", "exit"):
                    meta[name] = content
    except tarfile.TarError as exc:
        raise SandboxError("unreadable sandbox output") from exc
    if "exit" not in meta:
        raise SandboxError("the sandbox returned no exit code")
    try:
        exit_code = int(meta["exit"].strip() or b"-1")
    except ValueError as exc:
        raise SandboxError("the sandbox returned a non-numeric exit code") from exc
    result = CommandResult(
        exit_code=exit_code,
        stdout=_clip(decode(meta.get("stdout", b""))),
        stderr=_clip(decode(meta.get("stderr", b""))),
    )
    return result, Workspace(files=files)


class DockerSandbox:
    def __init__(self, image: str = IMAGE, timeout_s: int = COMMAND_TIMEOUT_S) -> None:
        self.image = image
        self.timeout_s = timeout_s

    def run(self, workspace: Workspace, command: str) -> tuple[CommandResult, Workspace]:
        try:
            done = subprocess.run(  # noqa: S603 - fixed argument list, no shell
                docker_command(command, self.timeout_s, self.image),
                input=_pack(workspace),
                capture_output=True,
                timeout=self.timeout_s + 30,
                check=False,
                env=_minimal_env(),
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise SandboxError(f"docker failed: {type(exc).__name__}") from exc
        if done.returncode != 0:
            raise SandboxError(f"docker exited with {done.returncode}")
        return _unpack(done.stdout)


def _minimal_env() -> dict[str, str]:
    """The Docker CLI's own process gets only what it needs to find the engine, never secrets."""
    import os

    keep = ("PATH", "SYSTEMROOT", "HOME", "USERPROFILE", "DOCKER_HOST", "DOCKER_CONFIG",
            "DOCKER_CONTEXT", "APPDATA", "LOCALAPPDATA", "PROGRAMDATA", "TEMP", "TMP")  # fmt: skip
    return {k: v for k, v in os.environ.items() if k in keep}


def docker_available() -> bool:
    """True when a Docker engine running Linux containers answers."""
    if shutil.which("docker") is None:
        return False
    try:
        done = subprocess.run(
            ["docker", "info", "--format", "{{.OSType}}"],  # noqa: S607
            capture_output=True,
            timeout=20,
            check=False,
            env=_minimal_env(),
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return done.returncode == 0 and done.stdout.strip() == b"linux"


class WorkspaceBackend:
    """Agent C's backend: pure file tools on the workspace, ``run_command`` in the sandbox."""

    def __init__(self, initial: Workspace, sandbox: Sandbox) -> None:
        self._initial = initial
        self._current = initial
        self._sandbox = sandbox

    @property
    def initial(self) -> Workspace:
        return self._initial

    @property
    def current(self) -> Workspace:
        return self._current

    def definitions(self) -> Sequence[ToolDefinition]:
        return tool_definitions_c()

    async def execute(self, name: str, args: Mapping[str, JsonValue]) -> BackendResult:
        if name == "run_command":
            return self._run(args)
        new, result = PURE_TOOLS[name](self._current, args)
        self._current = new
        return _backend_result(result.content, result.is_error)

    def _run(self, args: Mapping[str, Any]) -> BackendResult:
        import json

        try:
            parsed = CommandArgs.model_validate(dict(args))
        except Exception:
            body = {"error": {"code": "invalid_arguments", "message": "command: string required"}}
            return BackendResult(json.dumps(body, sort_keys=True), True, "invalid_arguments")
        result, workspace = self._sandbox.run(self._current, parsed.command)
        self._current = workspace
        content = json.dumps(
            {"exit_code": result.exit_code, "stdout": result.stdout, "stderr": result.stderr},
            sort_keys=True,
            separators=(",", ":"),
        )
        return BackendResult(content, False)


def _backend_result(content: str, is_error: bool) -> BackendResult:
    import json

    code = json.loads(content)["error"]["code"] if is_error else None
    return BackendResult(content, is_error, code)
