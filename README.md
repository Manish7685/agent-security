# Agent Reliability and Security Harness

A framework-agnostic Python harness to measure how often tool-using agents fail or get hijacked by
indirect prompt injection, and which defenses help without destroying legitimate work.

**Status: SEC-1 scaffold.** The package installs and has a CLI, a configuration schema and logging.
There are no agents, attacks, faults, defenses, scorer or model integration yet, and **no results**.
Design and threat model: [`docs/design/SEC-1_design.md`](docs/design/SEC-1_design.md).

## Install

Requires Python 3.12 and [uv](https://docs.astral.sh/uv/).

```
python -m uv sync --locked
python -m uv run agent-harness info
```

Without uv: `pip install -e .` in a Python 3.12 environment.

## Use

```
agent-harness --version
agent-harness info
agent-harness config validate experiments/example.yaml
agent-harness config schema
```

## Configuration

Run files are YAML, checked against a strict schema: unknown and duplicate keys are errors. The config
hash covers the validated content, so formatting does not change it; `output_dir` is excluded because
where results are stored does not change the experiment.

Process settings come from environment variables only (`SEC_LOG_LEVEL`, `SEC_LOG_FORMAT`). The package
never reads a `.env` file. The API key (`SEC_GEMINI_API_KEY`) is not used by anything in this scaffold.

## Safety

Synthetic data and mock tools only; no real credentials or targets. Tests block all non-loopback
network connections, so neither tests nor CI can call a model API.

## Checks

```
python -m uv run ruff check .
python -m uv run ruff format --check .
python -m uv run mypy
python -m uv run pytest --cov
python -m uv run pre-commit run --all-files
python -m uv build
```

## Licence

MIT, see [`LICENSE`](LICENSE).
