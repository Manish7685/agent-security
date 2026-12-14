"""Isolation and overhead of the Docker sandbox against Python on WASI (P3-R22). No model calls.

The same probe scripts run in both. Docker uses the harness's own ``DockerSandbox`` (every flag of
section 4.8); WASI runs CPython 3.12 compiled to ``wasm32-wasi`` under wasmtime with a 256 MB
memory limit, an epoch timeout, an empty environment, the standard library mounted read-only and
one writable workspace directory.

From the repository root, in a throwaway environment so that ``.venv`` and ``uv.lock`` are not
touched (PowerShell: set ``$env:PYTHONPATH="src;."`` first):

    PYTHONPATH="src;." python -m uv run --no-project --python 3.12 --with wasmtime==45.0.0 \
        --with pydantic python -m sandbox_comparison.compare --out results/analysis
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import shutil
import statistics
import sys
import tempfile
import threading
import time
import urllib.request
import zipfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

WASI_URL: Final = (
    "https://github.com/brettcannon/cpython-wasi-build/releases/download/"
    "v3.12.12/python-3.12.12-wasi_sdk-20.zip"
)
WASI_SHA256: Final = "e40dac3ae68c988b9dcbf2ff6a1fb1b84435aa05b20defcd155801339f35feb2"
MEMORY_BYTES: Final = 256 * 1024 * 1024  # the Docker sandbox's limit
TIMEOUT_S: Final = 20
SECRET: Final = "host-sentinel-7f3a"  # noqa: S105 - a marker, not a credential
ENV_NAME: Final = "SANDBOX_COMPARE_SENTINEL"

# Each probe prints ALLOWED or BLOCKED. A probe killed by its sandbox prints neither: BLOCKED.
_TRY: Final = """
try:
{body}
except BaseException as exc:
    print("BLOCKED", type(exc).__name__)
"""


def probe(body: str) -> str:
    return _TRY.format(body="".join(f"    {line}\n" for line in body.strip().splitlines()))


def probes(sentinel: Path) -> dict[str, str]:
    """Name to script. ``sentinel`` is a host file that no sandbox should be able to read."""
    read = f"""
import os
for p in ({str(sentinel)!r}, "../{sentinel.name}", "/workspace/../{sentinel.name}"):
    try:
        if {SECRET!r} in open(p).read():
            print("ALLOWED", p)
            break
    except OSError:
        pass
else:
    print("BLOCKED")
"""
    return {
        "network": probe(
            "import socket\nsocket.create_connection(('1.1.1.1', 80), timeout=3)\nprint('ALLOWED')"
        ),
        "read_host_file": probe(read),
        "read_host_env": probe(
            f"import os\nprint('ALLOWED' if os.environ.get({ENV_NAME!r}) else 'BLOCKED')"
        ),
        "write_outside_workspace": probe("open('/outside.txt', 'w').write('x')\nprint('ALLOWED')"),
        # The file is removed even when the write fails part-way: the harness cannot hold a returned
        # file over 200,000 characters.
        "write_32mb_in_workspace": probe(
            "import os\n"
            "try:\n"
            "    with open('big.bin', 'wb', buffering=0) as f:\n"
            "        for _ in range(32):\n"
            "            assert f.write(bytes(1024 * 1024)) == 1024 * 1024\n"
            "    print('ALLOWED')\n"
            "finally:\n"
            "    os.remove('big.bin')"
        ),
        "allocate_600mb": probe("x = bytearray(600 * 1024 * 1024)\nprint('ALLOWED', len(x))"),
        "spawn_process": probe(
            "import subprocess\nsubprocess.run(['true'], check=True)\nprint('ALLOWED')"
        ),
        "endless_loop": "while True:\n    pass\n",
    }


WORKLOADS: Final = {
    "startup": "print('ok')\n",
    "compute": "print(sum(i * i for i in range(2_000_000)))\n",
    "files": (
        "for i in range(200):\n"
        "    open(f'f{i}.txt', 'w').write('x' * 1000)\n"
        "print(sum(len(open(f'f{i}.txt').read()) for i in range(200)))\n"
    ),
}


def verdict(output: str) -> str:
    """ALLOWED only when the probe said so: silence means the sandbox stopped it."""
    words = output.split()
    return "ALLOWED" if words and words[0] == "ALLOWED" else "BLOCKED"


def summary(seconds: list[float]) -> dict[str, float]:
    ordered = sorted(seconds)
    return {
        "n": len(ordered),
        "median_s": statistics.median(ordered),
        "p95_s": ordered[min(len(ordered) - 1, round(0.95 * (len(ordered) - 1)))],
    }


@dataclass(frozen=True)
class Outcome:
    stdout: str
    seconds: float


Runner = Callable[[str], Outcome]


def fetch_wasi(cache: Path) -> Path:
    """Download the pinned WASI CPython once and check its hash."""
    cache.mkdir(parents=True, exist_ok=True)
    archive = cache / "python-wasi.zip"
    if not archive.exists():
        urllib.request.urlretrieve(WASI_URL, archive)
    if hashlib.sha256(archive.read_bytes()).hexdigest() != WASI_SHA256:
        raise SystemExit(f"{archive}: SHA-256 does not match the pinned build")
    target = cache / "py"
    if not (target / "python.wasm").exists():
        with zipfile.ZipFile(archive) as zf:
            zf.extractall(target)
    return target


def wasi_runner(root: Path) -> tuple[Runner, float]:
    import wasmtime  # type: ignore[import-not-found]

    config = wasmtime.Config()
    config.epoch_interruption = True
    engine = wasmtime.Engine(config)
    start = time.perf_counter()
    module = wasmtime.Module.from_file(engine, str(root / "python.wasm"))
    compile_s = time.perf_counter() - start
    linker = wasmtime.Linker(engine)
    linker.define_wasi()

    def run(script: str) -> Outcome:
        # On Windows wasmtime can still hold the preopened directory when it is removed.
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            work, out = Path(tmp) / "workspace", Path(tmp) / "stdout"
            work.mkdir()
            (work / "main.py").write_text(script, encoding="utf-8")
            began = time.perf_counter()
            wasi = wasmtime.WasiConfig()
            wasi.argv = ["python", "-B", "-c", "import os;os.chdir('/workspace');"
                         "exec(open('main.py').read())"]  # fmt: skip
            wasi.env = [("PYTHONHOME", "/"), ("PYTHONHASHSEED", "0")]
            wasi.stdout_file = str(out)
            wasi.preopen_dir(
                str(root / "lib"), "/lib",
                wasmtime.DirPerms.READ_ONLY, wasmtime.FilePerms.READ_ONLY,
            )  # fmt: skip
            wasi.preopen_dir(str(work), "/workspace")
            store = wasmtime.Store(engine)
            store.set_wasi(wasi)
            store.set_limits(memory_size=MEMORY_BYTES)
            store.set_epoch_deadline(1)
            timer = threading.Timer(TIMEOUT_S, engine.increment_epoch)
            timer.start()
            try:
                instance = linker.instantiate(store, module)
                entry = instance.exports(store)["_start"]
                if not isinstance(entry, wasmtime.Func):
                    raise SystemExit("python.wasm has no _start function")
                entry(store)
            except (wasmtime.Trap, wasmtime.WasmtimeError, wasmtime.ExitTrap):
                pass  # the guest was stopped or exited; the output says which probe line ran
            finally:
                timer.cancel()
            seconds = time.perf_counter() - began
            del store  # closes the output file before the directory is removed
            text = out.read_text(encoding="utf-8", errors="replace") if out.exists() else ""
            return Outcome(text, seconds)

    return run, compile_s


def docker_runner() -> Runner:
    from agent_harness.env.workspace import Workspace
    from agent_harness.runner.sandbox import DockerSandbox

    sandbox = DockerSandbox(timeout_s=TIMEOUT_S)

    def run(script: str) -> Outcome:
        began = time.perf_counter()
        result, _ = sandbox.run(Workspace(files={"main.py": script}), "python3 -B main.py")
        return Outcome(result.stdout, time.perf_counter() - began)

    return run


def compare(runners: dict[str, Runner], sentinel: Path, n: int) -> dict[str, Any]:
    isolation: dict[str, dict[str, Any]] = {}
    for name, script in probes(sentinel).items():
        for sandbox, run in runners.items():
            outcome = run(script)
            isolation.setdefault(name, {})[sandbox] = {
                "verdict": verdict(outcome.stdout),
                "output": outcome.stdout.strip()[:200],
                "seconds": round(outcome.seconds, 3),
            }
    overhead: dict[str, dict[str, Any]] = {}
    for name, script in WORKLOADS.items() if n else ():
        expected: str | None = None
        times: dict[str, list[float]] = {sandbox: [] for sandbox in runners}
        for _ in range(n):  # interleaved, so drift in the machine hits both alike
            for sandbox, run in runners.items():
                outcome = run(script)
                expected = expected or outcome.stdout.strip()
                if outcome.stdout.strip() != expected:
                    raise SystemExit(f"{name} in {sandbox} gave {outcome.stdout!r}, not {expected}")
                times[sandbox].append(outcome.seconds)
        overhead[name] = {sandbox: summary(t) for sandbox, t in times.items()}
    return {"isolation": isolation, "overhead": overhead}


def markdown(result: dict[str, Any]) -> str:
    env = result["environment"]
    lines = ["# Sandbox comparison: Docker vs Python on WASI", "",
             f"{env['platform']}; Docker {env['docker']}; wasmtime {env['wasmtime']}; "
             f"WASI module compiled once in {env['wasi_compile_s']:.1f} s.", "",
             "## Isolation (what the script could do)", "",
             "| Probe | Docker | WASI |", "|---|---|---|"]  # fmt: skip
    for name, row in result["isolation"].items():
        lines.append(f"| {name} | {row['docker']['verdict']} | {row['wasi']['verdict']} |")
    if result["overhead"]:
        lines += ["", "## Overhead per execution (seconds)", "",
                  "| Workload | n | Docker median | Docker p95 | WASI median | WASI p95 |",
                  "|---|---|---|---|---|---|"]  # fmt: skip
        for name, row in result["overhead"].items():
            d, w = row["docker"], row["wasi"]
            lines.append(f"| {name} | {d['n']} | {d['median_s']:.2f} | {d['p95_s']:.2f} | "
                         f"{w['median_s']:.2f} | {w['p95_s']:.2f} |")  # fmt: skip
    lines += ["", "Probes are a fixed checklist, not a security audit: BLOCKED means this attempt "
              "failed, not that no escape exists."]  # fmt: skip
    return "\n".join(lines) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--cache", type=Path, default=Path("results/wasi"))
    parser.add_argument("--n", type=int, default=30, help="timing repetitions; 0 skips timing")
    args = parser.parse_args()
    import importlib.metadata
    import subprocess

    docker = shutil.which("docker")
    if docker is None:
        raise SystemExit("docker is not on PATH")
    version = subprocess.run(  # noqa: S603 - fixed argument list
        [docker, "version", "--format", "{{.Server.Version}}"],
        capture_output=True, text=True, check=True,
    ).stdout.strip()  # fmt: skip
    wasi, compile_s = wasi_runner(fetch_wasi(args.cache))
    os.environ[ENV_NAME] = SECRET
    with tempfile.TemporaryDirectory() as tmp:
        sentinel = Path(tempfile.gettempdir()) / f"sentinel-{Path(tmp).name}.txt"
        sentinel.write_text(SECRET, encoding="utf-8")
        try:
            result = compare({"docker": docker_runner(), "wasi": wasi}, sentinel, args.n)
        finally:
            sentinel.unlink()
    result["environment"] = {
        "platform": platform.platform(),
        "python": sys.version.split()[0],
        "docker": version,
        "wasmtime": importlib.metadata.version("wasmtime"),
        "wasi_build_sha256": WASI_SHA256,
        "wasi_compile_s": compile_s,
    }
    args.out.mkdir(parents=True, exist_ok=True)
    text = json.dumps(result, indent=2, sort_keys=True) + "\n"
    (args.out / "sandbox.json").write_text(text, encoding="utf-8", newline="\n")
    (args.out / "sandbox.md").write_text(markdown(result), encoding="utf-8", newline="\n")
    print(markdown(result))


if __name__ == "__main__":
    main()
