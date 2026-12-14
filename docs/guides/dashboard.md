# Dashboard and tracing

Local tool, no login. It listens on 127.0.0.1 and refuses other host names. Do not expose it.

It is **not hosted**. It has no login and can start runs, so the deployment is the local Docker demo
below, which needs no key and no cloud account.

## Run it

With Docker (scripted runs only, no key, no host files):

```
docker compose up --build        # http://localhost:8000
docker compose down -v           # also deletes the stored runs
```

From a checkout, over the runs in `results/`:

```
cd web && npm ci && npm run build && cd ..
python -m uv run --project server python -m agent_dashboard
```

`SEC_DASHBOARD_RESULTS`, `SEC_DASHBOARD_WEB` and `SEC_DASHBOARD_PORT` change the paths and port.
For front-end work run the service and `npm run dev` in `web/` (port 5174, proxied).

## What it shows

Stored runs, a summary per block and defense (computed by the same scorer as `agent-harness score`),
episodes filtered to failures, and each trajectory with blocked and faulted calls marked.

## Launching runs

The form launches **scripted** runs: a scripted agent does each task and obeys any attack text that
reaches it. This demonstrates the attacks, faults and defenses. It is not a measurement of a model.

A model run sends Gemini requests. The API refuses it unless the server was started with
`SEC_DASHBOARD_ALLOW_MODEL_RUNS=1` and the request has `"mode": "model", "confirm": true`
(`POST /api/launch`; the page has no button for it). It was run once against
`gemini-3.1-flash-lite` on 2026-12-14: tool agent, two development tasks, no defense or attack; both
episodes completed their task. This checks the launch path and is not a result. The coding agent has
not been launched this way.

## Traces in Phoenix

```
docker compose --profile tracing up -d phoenix       # http://localhost:6006
python -m uv run --project server python -m agent_dashboard.tracing results/<run>
```

The compose service runs Phoenix 23.0.0 with its login switched off. For a Phoenix with a login, set
`OTEL_EXPORTER_OTLP_HEADERS=authorization=Bearer%20<key>`. The export happens after the run, from the stored trajectories; the harness needs no tracing service.
Order and durations of model and tool calls are real; the gaps between spans are not (trajectories
have no per-event timestamps). Traces contain the synthetic tool results, including attack text.

## The same ideas in LangSmith terms

| LangSmith | Here | In Phoenix |
|---|---|---|
| Project | a results folder | project |
| Trace | one episode's trajectory | trace |
| Run (chain, LLM, tool) | agent, model call, tool call | span with an OpenInference kind |
| Metadata and tags | defense, attack, fault, model, trial | span metadata |
| Dataset and example | task and attack suite, one case | dataset (not exported) |
| Experiment | a run (`run.json`) with its frozen hashes | experiment (not exported) |
| Evaluator and feedback | the scorer and its per-episode scores | evaluations (not exported) |
| Annotation queue | `label export` and `label agree` | annotations (not exported) |

No LangSmith account or SDK is used.
