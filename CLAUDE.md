# CLAUDE.md (agent-security)

Project SEC of the portfolio (roadmap PDF P3). Design: `docs/design/SEC-1_design.md` (the only design
doc). Status lives in the workspace `EXECUTION_TRACKER.md`, one level up (untracked).

## Commands (Windows: `uv` is not on PATH, use `python -m uv`)

| Task | Command |
|---|---|
| Setup | `python -m uv sync --locked` |
| Lint / format | `python -m uv run ruff check .` · `python -m uv run ruff format .` |
| Types | `python -m uv run mypy` |
| All tests + coverage | `python -m uv run pytest --cov` |
| One test | `python -m uv run pytest tests/test_config.py::test_unknown_key_is_rejected` |
| Smoke only | `python -m uv run pytest -m smoke` |
| Pre-commit | `python -m uv run pre-commit run --all-files` |
| Recheck design simulation (about 1 min) | `python -m uv run python -m simulations.primary_test --check` |
| Build | `python -m uv build` |
| CLI | `python -m uv run agent-harness info` |
| Plan a run (sends nothing) | `python -m uv run agent-harness run experiments/sec2_dev.yaml --dry-run` |
| Score a run | `python -m uv run agent-harness score results/<run> --out results/<run>/scores` |
| Stage A labels | `python -m uv run agent-harness label export results/<run> results/stage-a` · fill `labels.csv` by hand · `python -m uv run agent-harness label agree results/stage-a` |
| Re-validation (A26) | `python -m uv run agent-harness run experiments/sec3_reval_a.yaml` (B: `sec4_reval_b.yaml`; sends only with `--approve <block>`) · `label export results/sec3-reval-a results/stage-a2 --stage a2` (B: `b2`) |
| Analyse test runs (§5.3) | `python -m uv run python -m analysis.analyse --main results/<run> ... --out results/analysis` |
| Dashboard service (own env) | `cd server` · `python -m uv sync --locked` · `python -m uv run pytest` · `python -m uv run mypy` |
| Web | `cd web` · `npm ci` · `npm test` · `npm run build` |
| Serve dashboard | `python -m uv run --project server python -m agent_dashboard` (from the repo root) |
| Demo / Phoenix | `docker compose up --build` · `docker compose --profile tracing up -d phoenix` |
| Attack suite | `python -m uv run agent-harness attacks validate` · `attacks check` (agent C needs Docker) |

## Rules specific to this repo

- While a run is unfinished, do not edit `src/agent_harness`, its experiment files, `pyproject.toml`
  dependencies or `uv.lock`, or install into `.venv`: the run could not be resumed.

- Design §2 (threat model and scope) is approved and frozen: never edit it without asking the owner.
  Check design §9 before starting work; a recommendation is not an approval.
- Application LLM is Gemini only, free tier, zero spend. Every block of Gemini requests needs the
  owner's approval first. Tests and CI never call a model.
- Importing `agent_harness` must not import an agent framework or model SDK (P3-R01, tested).
- Synthetic data and mock tools only. Nothing under `env/` may do network, file or subprocess I/O.
- Secrets only from environment variables, as `SecretStr`; never printed, logged or committed. Only
  code that needs the key may create `Secrets()`; the CLI and `Settings` never do.
- Unfinished subpackages hold only a docstring. Don't add placeholder commands or fake results.
- Commits use the repo-local no-reply identity, no co-author trailers, one per finished milestone.
- Never edit the other project repos from here.
