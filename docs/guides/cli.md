# Command line

`python -m uv run agent-harness <command>`; `--help` on any command lists its options.

| Command | What it does | Sends model requests? |
|---|---|---|
| `info` | Version, interpreter, non-secret settings | no |
| `config validate FILE`, `config schema` | Check a run file, print its schema | no |
| `attacks validate` | Static checks of the attack suite | no |
| `attacks check` | Scripted feasibility checks (agent C needs Docker) | no |
| `run CONFIG --dry-run` | Episodes and request counts of a run | no |
| `run CONFIG --approve BLOCK` | Run or resume the approved blocks | **yes** |
| `score RUN_DIR [--out DIR]` | Score recorded episodes, print the summary | no |
| `label export`, `label agree` | Hand validation of the scorer | no |

Model runs need `SEC_GEMINI_API_KEY` in the environment. It is never read from a `.env` file.

A run directory is resumable: run the same command again. A resume is refused when anything that
identifies the experiment has changed (code, lock file, suite, configuration); a changed installed
package needs `--deviation "<why>"`. Exit code 3 means the run stopped early and can be resumed.

The analysis of a finished test run (design section 5.3):

```
python -m uv run python -m analysis.analyse --main results/<run> [--main ...] \
    --rerun results/<rerun> --out results/analysis
```

The committed tables come from the stored test trajectories. This regenerates them without any
model request:

```
python -m uv run python -m analysis.analyse --main results/gemma/s1/gemma-s1 \
    --main results/gemma/s2/gemma-s2 --main results/gemma/s3/gemma-s3 \
    --main results/gemma/s4/gemma-s4 --rerun results/gemma/rerun/gemma-rerun \
    --second results/sec4-test-second --out results/analysis
```

The test runs on `gemma-4-31b-it` run as four processes and then a rerun; `bash scripts/run_gemma.sh`
starts or resumes them (it sends requests). Keep Docker running: the coding-agent episodes need it, and the script waits while it is down. Their logs are in `results/gemma/`.

The Docker-against-WASI sandbox comparison (design section 4.8) sends no model requests. It needs a
Linux Docker engine and downloads one pinned CPython WASI build. It writes `sandbox.json` and
`sandbox.md`. From Git Bash:

```
PYTHONPATH="src;." python -m uv run --no-project --python 3.12 --with wasmtime==45.0.0 \
    --with pydantic python -m sandbox_comparison.compare --out results/analysis
```

On Linux or macOS use `PYTHONPATH="src:."`.
