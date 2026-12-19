# Agent Gauntlet

**A reliability and security harness for tool-using LLM agents.**

[![CI](https://github.com/Manish7685/Agent-Gauntlet/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/Manish7685/Agent-Gauntlet/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/Manish7685/Agent-Gauntlet)](https://github.com/Manish7685/Agent-Gauntlet/releases)
![Python 3.12](https://img.shields.io/badge/python-3.12-blue)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)

> **Takeaway:** layered defenses stopped every fixed indirect prompt-injection attack (43/90 to 0/90)
> with no benign utility cost detected, but attacks written with the defenses in view still
> succeeded 17 times in 30. Static defenses are necessary, not sufficient.

A framework-agnostic Python harness to measure how often tool-using agents fail or get hijacked by
indirect prompt injection, and which defenses help without destroying legitimate work.

**Status:** the harness, agents, attacks, faults, defenses, scorer and dashboard are built and
tested. **Test result (`gemini-3.1-flash-lite`, this suite only): all defenses together took attack
success from 43/90 to 0/90 on fixed attacks; on attacks written with the defenses in view it was 23/30
without them and still 17/30 with them.**

[Report](docs/report.md) · [Design and threat model](docs/design/SEC-1_design.md)

| Guide | |
|---|---|
| [CLI](docs/guides/cli.md) | runs, scoring, labelling, analysis |
| [Dashboard and tracing](docs/guides/dashboard.md) | Docker demo, Phoenix, LangSmith concepts |
| [Bring your own agent](docs/guides/adapter.md) | adapter protocol and contract test |
| [Extending](docs/guides/extending.md) | faults, tasks, attacks, defenses |

## Demo (no API key)

```
docker compose up --build      # http://localhost:8000
```

Launch a scripted run: a scripted agent obeys any attack text that reaches it, so you can watch each
defense block or strip it. This shows the harness working and is not a measurement of a model.

## Install

Requires Python 3.12 and [uv](https://docs.astral.sh/uv/).

```
python -m uv sync --locked
python -m uv run agent-harness info
```

Without uv: `pip install -e .` in a Python 3.12 environment.

## Use

```
agent-harness attacks validate
agent-harness run experiments/sec2_dev.yaml --dry-run    # plan only, sends nothing
agent-harness score results/<run> --out results/<run>/scores
```

## Configuration

Run files are YAML, checked against a strict schema: unknown and duplicate keys are errors. The config
hash covers the validated content, so formatting does not change it; `output_dir` is excluded because
where results are stored does not change the experiment.

Process settings come from environment variables only (`SEC_LOG_LEVEL`, `SEC_LOG_FORMAT`). The package
never reads a `.env` file. Only model runs need the API key (`SEC_GEMINI_API_KEY`).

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
