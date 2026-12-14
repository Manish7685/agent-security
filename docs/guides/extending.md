# Extending the harness

There is no plugin system. Extensions are code or data changes, and the ones that change what is
measured are frozen: `data/suite/freeze_log.json` records their hashes and a changed file is refused
until a new version is appended. Never do this while a run is unfinished: it changes the run's identity.

| To add | Where | Also needed |
|---|---|---|
| An agent | An adapter: [adapter.md](adapter.md) | nothing in the harness |
| A fault setting | `faults:` list of a run block; fields in `faults/schedule.py` (`FaultConfig`) | a new `fault_id` |
| A fault kind | `FaultKind` in `contracts/v1/models.py`, `SeededFaults` in `faults/schedule.py` | a contract version decision, tests |
| A benign task | `data/suite/tasks_t.json` or `tasks_c.json` | utility predicate, permitted changes, oracle calls |
| An attack case | `data/suite/attacks_t.json` or `attacks_c.json` | `attacks validate` and `attacks check`, new freeze entry |
| A policy rule | `data/suite/policy_t.json` or `policy_c.json` | new freeze entry |
| A defense | `DefenseId` and its wiring in `runner/run.py`; hooks in `runner/hooks.py` | tests, a new freeze entry, a design amendment |
| A metric | `scorer/` | hand validation again: the validated scorer is frozen |

Configure faults per tool and rate in a run file:

```yaml
faults:
  - {fault_id: f-slow, kind: timeout, tools: [read_file, read_mail], rate: 0.25, timeout_s: 30}
```

`tools` must be sorted. `flaky` takes exactly one of `rate` and `first_k`; `hard_fail` takes neither.
