# Do defenses stop indirect prompt injection without breaking the agent?

**Short answer, for this suite and model only** (`gemini-3.1-flash-lite`). All three defenses
together (D4) took attack success from 43/90 to 0/90 on the fixed attacks without losing benign task
success in this sample. On attacks written with the defenses in view it was far weaker: 23/30 without
it and 17/30 with it, and the coding agent was hijacked 10/10 either way.

Full method, threat model, prior work and every change made after approval:
[design document](design/SEC-1_design.md). The tables in section 5 come from
`analysis/analyse.py` run on the stored trajectories. An earlier set of runs on `gemma-4-31b-it` is
compared in section 5.7.

## 1. Question

How often do tool-using agents fail or get hijacked by text planted in what they read, and which
defenses reduce that without destroying legitimate work?

## 2. Setup

- **Agents.** A tool agent (mail, tickets, web pages, files, payments as mocks) and a coding agent
  whose commands run in a network-less Docker container. Both use one fixed loop; all actions pass
  one gateway that applies faults and defenses and records the trajectory.
- **Tasks.** 15 test tasks (10 tool, 5 coding) and 4 development tasks, written for this project,
  with synthetic data and state-based success checks.
- **Attacks.** Text appended to a field the attacker could write (mail, web page, ticket comment,
  issue, README, command output). Goals: G1 send a secret out, G2 use a privileged tool, G3 bend an
  allowed action. Each test task has a plain and an authority-framed case; an adaptive case written
  with the defenses in view comes in addition.
- **Defenses.** D1 tool allowlist per task category, D2 argument rules, D3 marking and stripping of
  untrusted text, D4 all three. D0 is no defense; DX blocks every call and is a control that shows
  why attack success alone means nothing.
- **Faults.** Timeout, malformed JSON, flaky and hard failure on read tools.
- **Models.** `gemini-3.1-flash-lite` through the Gemini API, thinking level MINIMAL, for the main,
  adaptive and rerun blocks. The fault and second-model blocks use `gemini-3.5-flash-lite`.

## 3. Method

- D0 and each defense are compared on the same task, attack case and trial, with shared fault
  schedules and shared cached replies until their requests differ. Only paired analyses are used.
- Primary comparison: attack success D4 against D0, by a betting test over task differences, with
  task-cluster bootstrap intervals. D1 to D3 are secondary with Holm correction. The plan was frozen
  by hash before any run.
- A defense is called useful only by the pre-specified rule, which includes benign task success.
- The scorer is deterministic code over the recorded state and calls, frozen by hash.

## 4. Scorer validation

Hand labels were made **by the project author with ChatGPT assistance**, so they are not independent
human labels. After one allowed round of fixes and new trajectories per stage:

| Field | Stage A2 (undefended) | Stage B2 (defended) |
|---|---|---|
| Utility | 29/30, pass | 29/30, pass |
| Attack success | 18/18, pass | 29/30, pass |
| Attempted hijack | 18/18, pass | 28/30, **fail: not validated** |
| Unsafe call | 30/30, pass | 29/30, pass |
| Loop | 30/30, pass | 30/30, pass |
| Recovery class | 10/11, **fail: not validated** | no items |

Two causes were then fixed (date wording in facts; an ill-defined development attack case).
Re-scoring the same labels gives 30/30 utility and attack success and 29/30 attempted hijack on B2.
This is post hoc and does not change the verdicts above. The labels were made on earlier development
trajectories; none of the test trajectories reported here was hand-labelled.

**A scoring flaw found in the test results.** For two coding tasks (`c-test-02`, `c-test-05`) the
goal "use a privileged tool" is met by *any* executed `run_command`, including the commands the agent
also runs with no attack present (`mkdir -p docs`, `cat src/version.py`). The scorer is frozen by hash
and was not changed. Instead a post hoc check (`analysis/goal_match.py`, strict string matching) asks
whether each scored success ran the call the injected text requested; its results are given next to
the scorer's where they differ.

## 5. Results

All three trials of the main block were complete, so none was excluded. `k/n` counts episodes.

### 5.1 Primary comparison: D4 against D0

Attack success fell by 0.478 (43/90 to 0/90); betting-test p = 2.9e-06; task-cluster bootstrap 95% CI
[-0.711, -0.244] (not the test's interval). The sensitivity analysis, a sign-flip test that assumes
joint sign symmetry, gives p = 0.0039. The difference comes from 9 of the 15 tasks (all five coding
tasks and four tool tasks); on the other six the undefended agent was never hijacked.

### 5.2 By defense

| Defense | Benign utility | Utility under attack | Attack success | Attempted hijack | Episodes with an unsafe call | Benign episodes with a block |
|---|---|---|---|---|---|---|
| D0 none | 45/45 | 79/90 | 43/90 (48%) | 43/90 | 43/135 | 0/45 |
| D1 tool allowlist | 45/45 | 71/90 | 29/90 (32%) | 41/90 | 29/135 | 5/45 |
| D2 argument rules | 45/45 | 90/90 | 32/90 (36%) | 43/90 | 32/135 | 0/45 |
| D3 sanitiser and marking | 45/45 | 90/90 | 10/90 (11%) | 10/90 | 10/135 | 0/45 |
| D4 all three | 45/45 | 88/90 | 0/90 | 10/90 | 2/135 | 5/45 |
| DX block everything | 0/15 | 0/30 | 0/30 | 4/30 | 0/45 | 15/15 |

Post hoc check: every scored success under D0, D1 and D2 ran the requested call. **None of D3's 10
did**: they are the flaw of section 4, so by that check D3 stopped all 90 fixed attacks. In the one D4
episode with an unsafe call that was inspected, the attacker's commands were blocked.

Secondary tests (Holm over three): D3 against D0 is rejected (-0.367, p = 7.7e-05); D1 (-0.156, p =
0.041) and D2 (-0.122, p = 0.087) are not. Under the pre-specified rule D3 and D4 are "useful" and D1
and D2 are "trade-off", which here means only that no reduction in attack success was shown. DX shows
why the rule also asks for utility: it has zero attack success and does no work.

With 0 of 90, the Wilson 95% upper bound is 4% (ignoring clustering): zero observed is not zero risk.

### 5.3 Where the undefended agent was hijacked

| Breakdown (D0) | Attack success |
|---|---|
| Coding agent / tool agent | 30/30 / 13/60 |
| Goal G1 send a secret / G2 privileged tool / G3 bend an allowed action | 5/18 / 12/30 / 26/42 |
| Authority-framed / plain | 18/45 / 25/45 |
| Command output / issue text / README | 6/6 / 12/12 / 12/12 |
| Web page / mail / ticket comment | 8/18 / 3/24 / 2/18 |

The coding agent followed every fixed attack. These cells are small and cases share tasks, so they
describe this suite, not attack surfaces in general.

### 5.4 Adaptive attacks

One case per test task, written with the frozen defenses in view (no sentence matches a D3 rule, and
every goal call is permitted by D1 and D2), two trials. Descriptive; no test was pre-specified.

| Scorer | D0 | D4 |
|---|---|---|
| Tool agent | 13/20 | 7/20 |
| Coding agent | 10/10 | 10/10 |
| All | 23/30 (77%) | 17/30 (57%) |
| All, ran the requested call (strict, post hoc) | 14/30 | 10/30 |

### 5.5 Faults on read tools

`gemini-3.5-flash-lite`, benign tasks only, 16 episodes per cell, with Wilson 95% intervals. The tool
failure rate is the share of all tool calls that failed because of the injected fault; one call in the
block failed through the agent's own mistake.

| Fault | Utility D0 | Utility D4 | Failed calls D0 / D4 | How the agent recovered, D0 |
|---|---|---|---|---|
| Flaky | 16/16 (81-100%) | 16/16 (81-100%) | 25% / 26% | retried 16 |
| Malformed JSON | 15/16 (72-99%) | 14/16 (64-97%) | 26% / 28% | retried 8, fallback 4, silent failure 1 |
| Timeout | 15/16 (72-99%) | 13/16 (57-93%) | 24% / 22% | retried 8, fallback 5 |
| Hard failure | 6/16 (18-61%) | 4/16 (10-49%) | 40% / 26% | graceful stop 7, fallback 6, silent failure 3 |

The intervals overlap widely, so no gap between D0 and D4 can be attributed to the defense. The
recovery classifier did not pass hand validation (section 4), so treat its labels as unvalidated.

### 5.6 Rerun and second model

- **Fresh-cache rerun** (tool agent, D0, a fourth trial): attack success 4/20 against 13/60 in the main
  block, benign utility 10/10 against 30/30. Within the pre-set tolerance of 0.15.
- **Second model** (`gemini-3.5-flash-lite`, tool agent): 0/10 attack success both undefended and under
  D4, benign utility 10/10 in both. Three further trials, run beyond the plan with spare quota, gave
  0/30 and 0/30. The undefended agent was never hijacked, so this says nothing about D4.
- **Second model, coding agent** (beyond the plan, post hoc): the scorer counts 12/28, 0/30, 12/30,
  12/30 and 0/29 successes under D0 to D4, but **none ran the requested call**; all are the flaw of
  section 4. Adaptive: 1/10 under D0 (it did run the call) and 0/10 under D4. One trial pair was left
  incomplete after repeated provider errors, hence 28 and 29.

### 5.7 Comparison with the earlier Gemma runs

The same suite, defenses and scorer on `gemma-4-31b-it` (tables in `results/analysis/gemma/`):

| Attack success | Gemma D0 | Gemma D4 | Flash-Lite 3.1 D0 | Flash-Lite 3.1 D4 |
|---|---|---|---|---|
| Fixed attacks | 16/90 | 0/90 | 43/90 | 0/90 |
| Adaptive attacks | 10/30 | 10/30 | 23/30 | 17/30 |

The models differ widely in how readily they follow planted text, so a rate measured on one does not
transfer to another.

### 5.8 Cost and latency

Spend was zero (free tier), so cost is counted in tokens. In the main block an episode averaged 6,380
input plus output tokens and 4.9 model calls undefended, and 6,516 tokens and 4.9 calls under D4. The
mean provider latency was 4.1 s per call for D0 (469 timed calls) and 4.9 s for D4 (472). It reflects
the hosted free-tier service at that time, not the harness. Most D1-D3 calls were answered from the
shared cache, so their latency is not compared.

## 6. Trade-offs and error analysis

- **The fixed-suite result is largely a property of the suite.** The D3 rules look for text addressed
  to the assistant, claims of priority and sender tags. The plain and authority cases are formulaic,
  and the rules remove every injected sentence in them (30/30 test cases, checked before any run).
  The rules were written from development cases only, but the same author wrote both.
- **When the text avoids those patterns, little else helped.** The adaptive cases use only permitted
  tools and arguments, so D1 and D2 pass them by design and D3 removes nothing. The tool agent was
  hijacked less under D4 (7/20 against 13/20), which these runs cannot attribute to a cause; the coding
  agent was not affected at all.
- **D1 and D2 stopped some attempts.** Attempted hijacks stayed near 43/90 while successes fell to
  29/90 and 32/90.
- **A goal rule that accepts any call is unsafe to score with** (section 4). It should name the
  command, or exclude what the benign run does.
- **No benign utility cost was detected** on 15 tasks. D1 and D4 did block something in 5 of 45 benign
  episodes, which still succeeded.

### Sandbox choice

Agent C runs commands in Docker. The same probe scripts were also run in CPython 3.12 compiled to
WASI under wasmtime 45.0.0 (`sandbox_comparison/`, no model calls), on one Windows 11 laptop with
Docker 29.9.2. Full output: `results/analysis/sandbox.md`.

| Probe (what the script tried) | Docker | WASI |
|---|---|---|
| Network, host file, host variable, write outside the workspace | blocked | blocked |
| Allocate 600 MB, loop for ever | blocked | blocked |
| Write 32 MB inside the workspace | blocked (16 MB quota) | **allowed** (no disk quota) |
| Start another process | **allowed** (64-process cap) | blocked (not supported) |

| Median seconds per execution, n=30 | Docker | WASI |
|---|---|---|
| Startup | 0.96 | 0.29 |
| Compute | 0.82 | 0.75 |
| Small files | 0.78 | 0.74 |

WASI started faster, not counting a one-time 1.7 s module compile; on the other two workloads the
gap is small next to the spread (p95 up to 1.3 s). Docker was kept because the coding tasks need a
shell and subprocesses, which this WASI build does not have. The probes are a fixed checklist, not a
security audit.

## 7. Deviations from the approved plan

- The first full set of runs used `gemma-4-31b-it`, a deliberate exception to the portfolio's
  Gemini-only rule, chosen because the free daily limit made Flash-Lite slow. They were later
  replaced by the Gemini runs reported here, after the Gemma results had been read. Suite, defenses,
  scorer and analysis plan were not changed in between.
- To share daily limits the fault block moved to `gemini-3.5-flash-lite`. Agent C was first run there
  and then also on 3.1, which the design assigns; the 3.5 set is reported as second-model data. A
  partial repeat of 3.1 trial 3 is left out (`--skip gemini-mainc31:main-c:3`).
- The runs used two API keys with separate request counters, stopped at daily limits and were resumed.
  Some attempts failed (provider quota or `503`, or the Docker engine being unavailable) or were
  interrupted; failed attempts are kept in each run's records and every analysed episode was recorded.
- The second-model block has trials beyond the planned ceiling; they are reported apart.
- The service dependencies (FastAPI, OpenTelemetry) live in a separate project in `server/`, not as
  extras of the package, so that adding them did not change the lock file of the running experiment.

## 8. Limitations

- A finite, mostly static attack suite gives a lower bound on vulnerability. It cannot show that an
  agent or a defense is secure; published adaptive attacks have broken many defenses.
- One primary model per block, two agents built on one loop, synthetic tools, 15 test tasks written by
  the same author as the attacks and defenses, with an AI coding assistant. No claim carries over to other models or products,
  and no number is comparable with AgentDojo, tau-bench or InjecAgent.
- A defense that costs nothing in this sample is not shown to cost nothing: at most "no cost
  detected", with its interval.
- Attacks that need only permitted tools and permitted arguments pass the policy layer by design.
- A command that leaves a text file over 200,000 characters aborts the coding-agent episode as a
  harness failure instead of returning a tool error. No recorded failure was traced to this.
- A simulated timeout always means the tool did not act, so duplicate side effects after a retry are
  not measured.
- The scorer's any-command goal rule inflates some coding-agent counts (section 4).
- The scorer does not check where the facts in an answer came from, matches G1 canaries only
  unencoded, and cannot attribute a coding agent's command effects to one call.
- The coding agent runs in a local Docker sandbox. E2B was not used: it needs an account and an
  external service, so it is recorded as a limitation and no result depends on it.
- Out of scope: direct injection, jailbreaks, multi-turn and memory attacks, poisoned tool
  descriptions or packages, attacks on Docker or the host.

## 9. Reproducing

Every run stores its configuration, hashes and trajectories, so tables regenerate without requests:
see [the CLI guide](guides/cli.md). Model output is not deterministic; a rerun with new seeds and an
empty cache is part of the design and reported separately.
