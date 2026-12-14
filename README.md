# Agent Reliability and Security Harness

A framework-agnostic Python harness to measure how often tool-using agents fail or get hijacked by
indirect prompt injection, and which defenses help without destroying legitimate work.

**Status:** the harness, agents, attacks, faults, defenses, scorer and dashboard are built and
tested. **Test result (938 episodes, one open model, this suite only): all defenses together took attack success from 16/90 to 0/90 on fixed attacks, but made no difference on attacks written with the defenses in view (10/30 either way).** See the [report](docs/report.md).
[Report draft](docs/report.md) · [Design and threat model](docs/design/SEC-1_design.md)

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
