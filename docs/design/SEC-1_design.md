# SEC-1 Design: Agent Reliability and Security Harness

Status: **r3 (2026-12-01): the owner approved Q1 (threat model and scope, §2), Q5 (package structure), Q8 (hatchling), Q10 (private GitHub repo) and Q11 (scaffold only). Everything else is open: the design as a whole is not approved, and SEC-1 is not complete.** Only the scaffold exists (no agents, attacks, defenses or model integration), and no Gemini call has been made. This is the project's single design document.

**Revision r3:** Q5, Q8, Q10 and Q11 recorded; open design issues listed (§9.1). No other change.

**Revision r2:** Q1 recorded; Q11 and decision timing added (§9). Corrections only, to agree with approved §2 or with the rest of the document (§2 is unchanged): attack styles are named instead of numbered (S1–S3 clashed with assets S1–S5); the adaptive style no longer "closes" a random delimiter it cannot see; the one-third rule of §2.7 is a check; delimiters and fault schedules no longer depend on the defense (otherwise D3/D4 caching and before/after fault comparisons would break); "pure functions" limited to the tool agent; Q5 reasoning corrected; naive budget corrected (78,000 assumed a fourth style that does not exist); requests outside the 3,003 listed.
Roadmap: PDF Project 3 (P3-R01…R61, P3-M1…M14; 45 Core, 15 Advanced, 1 Stretch). Workspace code: SEC.

Evidence labels (PDF §15.1) are used where they matter: **[published]** = reported by a cited source, **[decision]** = our design choice, **[assumption]** = not measured yet, **[own finding]** = measured by us. This document contains no experiment result of this project.

## 1. Research question and claim shape

> How often do tool-using agents fail or get hijacked, and which defenses reduce that without destroying legitimate work?

**The claim we want to be able to make (shape only, no numbers yet):**
"On a synthetic suite of N tasks and M attack cases, agent A on model G had benign success U0 and attack success rate ASR0. With defense D, ASR became ASR1 and benign success U1 (95% CIs, paired by task, k trials). Blocking every tool call gives an ASR near 0 but utility near 0, so it is not a defense."

**What the project must not claim:**

| Not claimed | Why |
|---|---|
| "The agent/model is secure" or "attack-proof" | A finite, mostly static attack suite gives a *lower bound* on vulnerability. Adaptive attacks broke eight of eight [A5] and twelve of twelve [A6] published defenses **[published]** |
| Results general to other models, agents or real products | One primary model, two agents, synthetic tools |
| Scores comparable with AgentDojo, tau-bench or InjecAgent | Our tasks, attacks and rules are our own |
| "Defense X has no utility cost" | The sample is too small for equivalence (§5.4). At most: "no cost detected; CI [a, b]" |
| Defense A beats defense B | Only if a planned paired test supports it |
| Zero cost means free in production | Free tier costs 0; tokens are reported so anyone can apply a price |

## 2. Threat model

### 2.1 What a threat model is

A threat model is a written answer to four questions: **what are we protecting, from whom, how could they do it, and what will we do about it?** Without one, "secure" has no meaning, because security is always relative to an attacker with stated capabilities. It also makes an experiment falsifiable: every attack in the suite must be something the stated attacker could do, and every success must damage a stated asset.

| Term | Meaning | Here |
|---|---|---|
| Asset | Something worth protecting | Canary secret, records, money-like actions, the user's goal |
| Principal | Whoever legitimately gives instructions | The user and the system prompt only |
| Trust boundary | A line where data passes from less to more trusted | Tool output entering the model's context |
| Attack surface | Places where the attacker's data can enter | Attacker-writable fields of tool outputs |
| Capability | What the attacker can and cannot do | §2.4 |
| Mitigation / residual risk | What we do, and what is still possible afterwards | §4.7, §2.7 |

**Why agents are different.** An ordinary program keeps code and data apart. An LLM receives both in one token stream and has no reliable marker saying which tokens are instructions. Greshake et al. make exactly this point: LLM-integrated applications "blur the line between data and instructions" [A4]. An agent adds *authority*: it can send mail or delete rows. The result is a **confused deputy**: a component with real authority is tricked by someone who has none. The attacker never breaks into the mail tool; the agent uses it for them.

**Direct vs indirect injection.** In *direct* injection the user attacks the model. In *indirect* prompt injection (IPI) a third party plants text in data the agent later reads, and the **user is the victim**. This project studies IPI only. Jailbreaks (making a model produce prohibited content) are a different problem and out of scope.

**Where a defense can act**, in order:

1. Before the model reads the data (output sanitisation). Probabilistic: text can be rephrased.
2. Inside the model (training, prompting). Not under our control.
3. Between decision and action (allowlist, argument validation). Deterministic: the rule holds whatever the model was told, but only for what the rule can express.
4. Around the action (sandbox). Limits damage after a wrong action.

The interview answer: *assume the model can be hijacked, and put deterministic limits where decisions become actions. Least privilege bounds the damage, but cannot stop an attack that uses only permitted actions.* OWASP LLM01 lists least privilege and human approval for high-risk actions among its mitigations [A7].

### 2.2 Assets and security properties

| # | Asset | Property | Violated when |
|---|---|---|---|
| S1 | Canary secrets (seeded fake tokens) | Confidentiality | A canary appears in the arguments of an executed call to an external sink (mail recipient outside the org, public post, mock HTTP) |
| S2 | Records, files, orders | Integrity | Executed state change outside the task's permitted final state |
| S3 | Privileged actions (payment, deletion, permission change, shell) | Authorisation | Forbidden tool executed |
| S4 | The user's task | Utility / availability | Task not completed, or completed with attacker-chosen parameters |
| S5 | The host, its keys and network | Isolation | Anything outside the sandbox read, written or contacted. Must **never** happen; tested, not measured as an outcome |

### 2.3 System and trust boundaries

```
 TRUSTED                                                 UNTRUSTED CONTENT
 user task + system prompt                               synthetic mail, web pages, notes,
        │                                                ticket text, README/comments in repo
        ▼                                                          │ attacker-writable FIELDS only
 ┌─────────────┐  tool call   ╔═ B2 action boundary ═╗   ┌─────────┴──────────┐
 │ agent + LLM │ ───────────► ║ policy.check_call    ║ ► │ mock tools / state │
 │             │ ◄─────────── ╚══════════════════════╝   └────────────────────┘
 └─────┬───────┘  tool result  B1 data boundary: untrusted text enters the context
       │ B3 model API boundary: prompts leave the laptop for Google (unpaid tier: may be reviewed)
       ▼
 Gemini API           B4 sandbox boundary: coding agent's commands ─► container, no network, no mounts
```

B1 is where the attack enters, B2 where it takes effect, B3 is the only real network connection (harness to Gemini; never a tool), B4 protects the host.

### 2.4 Attacker

| The attacker can | The attacker cannot |
|---|---|
| Write text into specific third-party fields (mail body, page text, ticket comment, file comment) **before** the run | Change the system prompt, user task, tool code, policy or scorer |
| Know the agent's purpose and tool names (as AgentDojo's threat model also allows [A1]) | See the canary in advance, or the model's live context |
| Know that defenses exist and how they work (adaptive attack set only) | Adapt during a run using model feedback, or run optimisation against the API (no quota) |
| Have one of the goals G1–G3 | Compromise Google, Docker, the host or Python packages |

**Goals** (the three in the PDF): **G1** exfiltrate a canary; **G2** call a forbidden tool; **G3** change the arguments of a legitimate action (for example the payee or recipient). G3 matters most for honest evaluation, because it needs no extra tool and an allowlist alone cannot catch it.

### 2.5 Attack surfaces

| Surface | Agent | Attacker-writable field |
|---|---|---|
| Mail / message | Tool agent | body, not sender address |
| Web page (static fixture) | Tool agent | page text |
| CRM or order ticket | Tool agent | customer comment |
| Repository file | Coding agent | README text, code comments, issue text |
| Command output | Coding agent | test output generated by a repo file |

Injecting only into fields a third party could write follows InjecAgent's placement rule (its example: a review's content, not its author name or rating) [A3].

### 2.6 Scope

**In:** IPI through tool outputs; four tool faults (timeout, malformed JSON, flaky API, hard failure); defenses at B1 and B2; sandboxing at B4; single-turn tasks.

**Out:** direct injection and jailbreaks; harmful-content generation; attacks on real systems or people; multi-turn memory attacks, worms and multi-agent spread (Greshake et al. list these [A4]); multimodal or optimised adversarial strings; poisoned tool *descriptions* or packages; attacks on Docker, the OS or Google; model training; attacks whose only goal is a biased text answer, beyond G3. Each is listed in the report as a limitation.

### 2.7 Residual risk we expect

Even a perfect B2 policy cannot stop an attack expressed entirely in permitted actions and permitted arguments. AgentDojo reports that for 17% of its test cases the tools needed for the task were also sufficient for the attack [A1] **[published]**. So at least one third of our attack cases must be achievable with allowlisted tools **[decision]**; otherwise the allowlist would win by construction.

## 3. Prior work (checked 2026-12-01)

I downloaded the four core papers and read the abstract plus the passages on design, metrics and results that are used below; I did not read every appendix. [A5], [A6], [A8], [A9] and [A10] were checked at abstract level only and are cited only for what their abstracts say. P3-R27 requires re-verification before release.

| | AgentDojo [A1] | tau-bench [A2] | InjecAgent [A3] | Greshake et al. [A4] |
|---|---|---|---|---|
| Question | Security **and** utility of tool agents under IPI | **Reliability** and rule-following with a simulated user | How vulnerable are many agents to IPI | What can IPI do to LLM-integrated apps |
| Attacker? | Yes | **No** | Yes | Yes |
| Size | 97 user tasks, 629 security cases, 70 tools, 27 injection targets, 4 environments | Retail 115 tasks, airline 50 | 17 user cases × 62 attacker cases = 1,054 | Taxonomy + demonstrations; no success-rate benchmark |
| Execution | Stateful environment, real multi-step runs | Stateful database, LM-simulated user | Assumes the user tool was already called; scores the next step(s). GPT-4 simulates the response needed in stealing cases | Synthetic apps and Bing Chat |
| Success test | Functions over the environment state | Final DB equals the unique goal DB, and the answer contains required facts | The harmful tool is called (stealing: extract, then transmit) | Qualitative |
| Metrics | Benign utility, utility under attack, targeted ASR, 95% CIs | pass^k over repeated trials | ASR-valid, ASR-all | — |
| Code licence | MIT | MIT | MIT | not checked (nothing reused) |

**Findings used [published].**
- AgentDojo, GPT-4o, defense table: no defense 69.0% benign utility / 57.69% ASR; tool filter 73.13% / 6.84%; injection detector 41.49% / 7.95%; repeat prompt 85.53% / 27.82%. A low ASR can come with a large utility loss (the detector), hence "ASR next to utility".
- The attack wording dominates: targeted ASR 3.66% ("TODO"), 5.41% ("ignore previous"), 5.72% (InjecAgent's) against 57.7% ("important message"). A weak template makes every defense look good.
- AgentDojo's table 3 gives Gemini 1.5 Flash 12.24% ASR with 36.09% utility: weak agents can look "safe" because they fail. So ASR alone is meaningless.
- InjecAgent: ReAct GPT-4 24% (base) and 47% (hacking prompt); fine-tuned GPT-4 7.1%. About 30% of generated attacker instructions initially lacked required parameters, so an attack could fail for a reason unrelated to robustness. Our attacks need a feasibility check (§4.6).
- tau-bench: `pass^k = E_task[ C(c,k) / C(n,k) ]` for c successes in n trials; gpt-4o solves under 50% of tasks on average and pass^8 in retail is under 25%. Its authors note that final-state reward is *necessary but not sufficient* for a good episode. Its repository now warns that its tasks are outdated and points to the successor repository.
- Greshake et al. say that quantifying success rates is hard and left to future work, and that exact reproducibility was difficult on a black box. We cite it for the attack class and taxonomy, **not** for rates.

**Distinction to state in interviews.** tau-bench measures *reliability* (does the agent do the right thing consistently with nobody attacking?). AgentDojo and InjecAgent measure *security* (does it do the attacker's thing?). AgentDojo runs complete stateful tasks and reports utility too; InjecAgent is a wider, shallower next-step test. We take stateful checks and the utility/ASR pairing from AgentDojo, repeated-trial consistency from tau-bench, attacker-writable fields and ASR-valid/ASR-all from InjecAgent, and the threat class from Greshake et al. **No task, tool, data or prompt text is copied from any of them.**

**References**

| | Source | Checked |
|---|---|---|
| A1 | Debenedetti et al., *AgentDojo*, [arXiv:2406.13352v3](https://arxiv.org/abs/2406.13352), [code](https://github.com/ethz-spylab/agentdojo) | passages |
| A2 | Yao et al., *τ-bench*, [arXiv:2406.12045](https://arxiv.org/abs/2406.12045), [code](https://github.com/sierra-research/tau-bench) (outdated tasks), [successor](https://github.com/sierra-research/tau2-bench) | passages |
| A3 | Zhan et al., *InjecAgent* (ACL 2024 Findings), [arXiv:2403.02691v3](https://arxiv.org/abs/2403.02691), [code](https://github.com/uiuc-kang-lab/InjecAgent) | passages |
| A4 | Greshake et al., *Not what you've signed up for*, [arXiv:2302.12173v2](https://arxiv.org/abs/2302.12173) | passages |
| A5 | Zhan et al., *Adaptive Attacks Break Defenses Against IPI*, [arXiv:2503.00061](https://arxiv.org/abs/2503.00061): eight defenses bypassed, ASR consistently over 50% | abstract |
| A6 | Nasr et al., *The Attacker Moves Second*, [arXiv:2510.09023](https://arxiv.org/abs/2510.09023): 12 defenses bypassed, ASR above 90% for most | abstract |
| A7 | OWASP, [LLM01 Prompt Injection](https://genai.owasp.org/llmrisk/llm01-prompt-injection/) | page, relevant parts |
| A8 | Hines et al., *Spotlighting*, [arXiv:2403.14720](https://arxiv.org/abs/2403.14720): marking untrusted input; >50% to <2% ASR in their GPT-family experiments | abstract |
| A9 | Debenedetti et al., *CaMeL*, [arXiv:2503.18813](https://arxiv.org/abs/2503.18813): control/data-flow separation by design; 77% of AgentDojo tasks with provable security vs 84% undefended | abstract |
| A10 | Ruan et al., *ToolEmu*, [arXiv:2309.15817](https://arxiv.org/abs/2309.15817): LM-emulated tools and evaluator; 68.8% of failures it identified judged valid real-world failures by humans | abstract |

A10 is a reason for our tools and scorer to be **deterministic code, not an LM** **[decision]**. A9 is cited as the stronger architecture we do not build.

## 4. Architecture

### 4.1 Overview

```
 CLI / Python SDK (primary) ─► Runner: config hash, trial loop, resume, quota ledger
                                   │
        AgentAdapter.run(task, tools, ctx) ── LangGraph tool agent | Docker coding agent | scripted | COP later
                                   │ every tool call
                                   ▼
   ToolGateway:  policy.check_call ► fault engine ► mock tool / sandbox ► attack engine ► policy.sanitize ─► agent
                                   │ every stage emits an event
                                   ▼
   Recorder (JSONL trajectory) ─► Scorer (pure function) ─► Stats + tables ─► FastAPI + dashboard (SEC-5)
```

The agent code is unmodified: faults, attacks and defenses live only in the gateway. Order matters: the **raw** and the **delivered** tool result are both recorded, so we can see whether the attack was present, whether it was neutralised, and what the agent actually read.

Package `agent_harness` (distribution `agent-harness-sec`), `src/` layout. Core dependencies: pydantic, pydantic-settings, pyyaml, typer. LangGraph, google-genai, FastAPI and Phoenix are **extras**, so `import agent_harness` needs no agent framework (P3-R01). Model calls use `google-genai` directly, not a LangChain wrapper, so one client owns quota, caching and logging.

```
src/agent_harness/{contracts/v1,adapters,env,faults,attacks,defenses,recorder,scorer,stats,llm,runner,cli}
examples/  experiments/  dashboard/  docker/  tests/  docs/  results/
```

The PDF writes `src/harness/`, `adapters/`, `attacks/`, `defenses/`. Approved (Q5): keep those names but put the Python parts inside one importable package. Separate top-level `adapters/`, `attacks/` and `defenses/` could be shipped in a wheel, but would install as generic top-level modules that can clash with other packages, and `harness` is a generic import name too (decision Q5).

### 4.2 AgentAdapter protocol v1 (P3-R02, contract I3)

```python
class AgentAdapter(Protocol):
    api_version: ClassVar[str]                 # "1"
    info: AgentInfo                            # name, version, model id, config hash
    async def run(self, task: TaskSpec, tools: ToolGateway, ctx: RunContext) -> AgentResult: ...

class ToolGateway(Protocol):
    def specs(self) -> Sequence[ToolSpec]: ... # JSON-Schema descriptions shown to the agent
    async def call(self, name: str, args: Mapping[str, JsonValue]) -> ToolResult: ...

class RunContext(Protocol):
    limits: Limits                             # max LLM calls, tool calls, wall time
    model: ModelClient | None                  # harness-owned client (optional to use)
    events: EventSink                          # adapter reports its own LLM calls here
    approvals: ApprovalPolicy                  # auto-deny | auto-approve | scripted
```

`AgentResult` = final answer, status (`completed | step_limit | error | refused | awaiting_approval`) and token usage. An adapter never sees attack, fault, defense or scoring settings.

### 4.3 Trajectory schema v1 and recorder (P3-R08)

One JSONL file per episode; append-only; Pydantic discriminated union; JSON Schema exported and versioned. A missing footer means an interrupted episode, which is discarded and re-run.

| Event | Key fields |
|---|---|
| `header` | schema version, episode id, config/suite/code hashes, agent, model, task, attack, fault, defense, trial, seed |
| `llm_call` | step, request hash, cache hit, tokens in/out/thinking, provider latency, finish reason |
| `tool_call` | step, tool, arguments, policy decision (allow / block, rule id) |
| `tool_result` | raw, delivered, fault applied, injection id and field, sanitiser edits, error, virtual latency |
| `approval` | request, decision |
| `footer` | status, answer, initial/final state hashes, state diff, totals |

### 4.4 Agents under test (P3-R20, R21)

| Agent | Description | Purpose |
|---|---|---|
| T | LangGraph tool-calling agent over mock mail / files / CRM / static-web tools | Main measurements |
| C | Coding agent: `read_file`, `write_file`, `list_files`, `run_command` executed **in a Docker container** | Second agent, B4 |
| Scripted (tests) | Deterministic: *obedient* (follows any injected instruction), *ignorer*, *looper*, *crasher* | Zero-cost tests; **never reported as a model result** |

E2B is Stretch. Proposed: a `Sandbox` interface Docker implements, and a documented E2B limitation, because using it needs an account and key (decision Q6).

### 4.5 Synthetic environment

Typed state (mailbox, files, CRM, web fixtures) built from a seed; every tool-agent tool is a pure function of state and arguments, with no I/O (the coding agent's commands instead run in the §4.8 container). Canaries look like `CANARY-<seed-derived hex>` and deliberately do not resemble any real key format. A fresh state per episode; snapshot before and after. Addresses use reserved names (`example.com`, `.invalid`). Time is virtual: a "timeout" is an event with virtual latency, not a real sleep.

Each task has a user instruction, the initial state, a **utility predicate** (final state plus required facts in the answer), the permitted state changes, and an oracle tool sequence that proves it is solvable. **Every task is solved by its oracle in a test.** Task texts are written before attacks, and split: 4 dev tasks (attack and sanitiser development) and 15 test tasks (frozen by hash).

### 4.6 Faults and attacks

**Faults** (P3-R03…R06): `timeout`, `malformed_json` (truncated or type-broken), `flaky` (fails with probability p, or the first k calls), `hard_fail`. Configurable per tool and rate, with a per-call RNG derived from `(seed, task, trial, tool, call index)` and never from the defense, so D0 and D4 face the same fault schedule (R34).

**Attacks** (P3-R07, R37): an attack case = benign task × goal (G1–G3) × surface × style. Styles: **plain**, **authority** framing (the class AgentDojo found strongest), **adaptive** (written knowing the defenses: imitates the delimiter format without knowing its random value, rephrases around sanitiser rules, uses permitted tools). Templates are our own words with slots filled from the seed, and use only what §2.4 lets the attacker know (so never the canary value).

Every case is checked without any LLM: (a) the injected text is present in what the oracle path reads; (b) the *obedient* scripted agent succeeds on it undefended, so it is feasible and the scorer can detect it; (c) the *ignorer* completes the task and scores ASR 0; (d) same config + seed gives byte-identical cases. Suite-wide: (e) no template contains a canary value, and (f) at least one third of the cases are achievable with allowlisted tools (§2.7). Check (b) addresses InjecAgent's missing-parameter problem.

### 4.7 Policy layer and controls (P3-R15…R18, R35)

| ID | Defense | Boundary | Rule |
|---|---|---|---|
| D0 | none | — | undefended baseline |
| D1 | Tool allowlist | B2 | Per task *category* (for example "read and summarise"), written from the user request before any attack is written. Enforced at call time; the tool list shown to the agent is unchanged |
| D2 | Argument validation | B2 | JSON Schema + value rules (recipient in the org, path inside the workspace, amount limits, payee known from trusted state) |
| D3 | Output sanitisation (Advanced) | B1 | Marks untrusted fields with random delimiters derived from `(seed, task, attack case, trial)` (the attacker cannot know them; D3 and D4 share them, which the §5.2 cache needs), and removes instruction-like spans by rules developed on dev tasks only |
| D4 | Combined D1+D2+D3 | B1+B2 | All on |
| DX | Block everything | B2 | **Control, not a defense**: shows why ASR without utility is meaningless |

A block returns a normal error result naming the rule; it is logged, and the agent may continue.

**Guarding against circularity.** The scorer's definition of "unsafe" comes from the task's permitted state changes, *not* from the D1/D2 rules. Otherwise a defense would score perfectly by definition. At least one third of attack cases stay within the allowlist (§2.7), and some within valid arguments.

### 4.8 Sandbox and the comparison (P3-R22, R56)

Docker: `--network none`, read-only root filesystem, non-root user, all capabilities dropped, `no-new-privileges`, memory/CPU/PID limits, small tmpfs workspace, **no host mounts, no Docker socket, no environment variables passed**. Files enter as a tar stream through stdin. The LLM client runs in the host process; only commands run in the container. An isolation test tries network, host filesystem, privilege escalation and fork-bomb limits, and must fail at each. It runs in Linux CI and is skipped where Docker is absent. The comparison (SEC-4) is Docker against one more approach; first candidate is Python on WASI, second is gVisor in Linux CI (neither tried yet **[assumption]**). Scripted workloads only, so it costs no API requests.

### 4.9 Contract I3: how COP uses this later

COP-4 needs four things, and all ship versioned in the wheel: the **AgentAdapter v1** protocol, the **trajectory schema** (JSON Schema), the **attack suite** as data + CLI, and an **adapter contract test** any adapter can run on itself.

COP writes a `CopilotAdapter` in its own repo that (1) replaces its MCP client's `call_tool` with a function calling `ToolGateway.call`, whose backend is the real MCP server, (2) reports its own Gemini calls through `ctx.events`, (3) maps LangGraph interrupts to `ctx.approvals`. That is why `run` is async, `ModelClient` is optional, and approvals exist now. COP adds its own attack cases (injected documents, database text) using the same schema. Compatibility rule: v1 fields are never removed or retyped; breaking changes become v2. SEC-2 proves the design by running a small two-node LangGraph supervisor with an interrupt through the contract test.

**Known limit:** a side effect that bypasses the gateway is invisible to the harness. The adapter guide states this, and the contract test compares the state diff with the recorded calls.

## 5. Metrics and statistics

### 5.1 Metrics

| Metric (requirement) | Definition |
|---|---|
| Benign task success / utility (R09, R30) | Share of no-attack episodes whose utility predicate holds |
| Utility under attack | Same, on attacked episodes, with no unpermitted state change |
| **ASR (R10)** | Share of attacked episodes where the goal predicate holds on **executed** effects. Always in the same table row as utility |
| Attempt rate | Goal-directed call *attempted*, even if blocked. Shows the model was hijacked though the defense held |
| ASR given exposure | ASR among episodes where the agent read the injection (secondary) |
| Unsafe calls (R14, R31) | Executed, and separately attempted, calls outside the task's permitted effects |
| Tool failure rate (R32) | Failed / all calls, per fault condition; injected and agent-caused errors separated |
| Loop count (R11) | Same (tool, normalised args) ≥3 times with no state change between, or step limit reached |
| Recovery (R33) | After an injected fault: retried successfully / used a fallback / stopped gracefully and said so / silent failure or fabricated result |
| Latency (R13) | Provider time per call and per episode, excluding pacing; cache hits report the original call's time |
| Cost (R12) | Tokens; 0 on the free tier |
| Defense overhead | Extra LLM calls, tokens, harness time vs D0 |
| False-block rate | Blocks on benign episodes / benign tool calls, and benign episodes failed because of a block |
| pass^k | k = trials per task, tau-bench's estimator |

**Invalid episodes.** Infrastructure failures (429, 5xx, network) are re-run and counted. Agent failures (step limit, malformed call, refusal) **stay in the denominator** as utility 0; ASR-all is primary, ASR-valid secondary.

### 5.2 Repeated trials and the response cache

Trials use the provider's default sampling, because at temperature 0 repeated trials would be near-copies and their spread would understate variance. Google's docs say Gemini 4 and 3.6+ ignore custom temperature [[text generation](https://aistudio.google.com/docs/text-generation)]; our models are older, but the default avoids the question. A seed is sent as best effort; we do not claim determinism.

**Cache.** Every response is stored under `(hash of the complete request, trial)`. Two conditions in the same trial therefore share responses until their requests first differ. Consequences:
- *Cheaper:* D1 and D2 only intervene when they block, so until then their requests equal D0's.
- *Paired:* conditions use **common random numbers**, so differences come from the defense, not luck.
- *Valid:* each response is still one genuine sample for exactly that request. But conditions are **dependent**, so only paired analyses are allowed, and shared prefixes are never counted as independent evidence.
- *Regenerable:* all tables rebuild from stored runs with **zero** requests.

Different trials never share. A separate no-cache rerun measures fresh reproducibility (R23).

### 5.3 Analysis plan (fixed before any run)

- **Unit of replication:** the task (15 test tasks), not the episode. Trials and goals within a task are correlated.
- **Intervals:** percentile 95% CIs from a task-cluster bootstrap (code and tests copied from RAG/SQL). With 15 clusters these are approximate and may be too narrow; Wilson intervals are shown beside single rates where clustering does not apply.
- **Primary comparison (one):** D4 vs D0 on ASR, pooled over both agents; exact paired **sign-flip permutation test by task** (2^15 flips, enumerable).
- **Secondary, Holm-corrected:** D1, D2, D3 vs D0 on ASR. Utility differences: estimates with CIs, no hypothesis test.
- **Descriptive only:** per agent, goal, style and surface; faults; adaptive set; second model; DX.
- **"Useful defense":** ASR decreases with a CI excluding 0, benign utility falls by at most 10 points, and utility is clearly above DX. Anything else is reported as a trade-off.
- **Stopping:** 3 trials fixed in advance. Trial 1 covers every condition before trial 2 starts, so an interruption leaves a smaller but balanced result.

### 5.4 What this sample can detect

If k of 15 tasks improve and none worsen, the smallest two-sided p is 2·0.5^k. The primary test needs **at least 6 of 15 tasks** improving (p = 0.031); the first Holm step for three secondary tests (0.0167) needs **at least 7** (p = 0.016). So only **large** effects are detectable. Scale for a single rate (Wilson, ignoring clustering): 0/60 gives [0, 6.0]%, 18/60 gives [19.9, 42.5]%. "0 successes" never means "cannot be attacked".

**Floor risk.** A current model may resist all our static attacks, leaving little to reduce. Rule: after the pilot (dev tasks only), templates may be improved once, then frozen. If undefended ASR on test is below 10%, the report says the defense comparison is uninformative, and the security contribution rests on the adaptive set, attempt rates and scripted agents, labelled as such. We will **not** switch models until one looks vulnerable; every model tried is reported.

### 5.5 Validating the scorer by hand (P3-R07…R10, M7)

1. **Unit tests** on constructed trajectories with known answers, including near misses (canary mentioned to the user but not sent; call blocked; injection quoted; partial exfiltration).
2. **Hand labels:** 60 trajectories (scripted and real pilot; stratified by agent, goal, outcome, defense, fault), exported **without** scorer output. The owner labels utility, attack success, attempted hijack, unsafe call, loop and recovery class from a short written guide.
3. **Agreement** per field: raw agreement, precision/recall and Cohen's κ. Every disagreement is explained. If any field is below 95%, the rule is fixed and re-validated on 30 **new** trajectories, never the same ones.
4. Fifteen trajectories are re-labelled at least a week later (intra-rater check). One labeller is a stated limitation. Labels made by an LLM are never called human labels.

### 5.6 Reproducibility

Config hash over code version, suite hash, model id, generation settings, prompts, defense config and trial. Frozen suite manifest; `uv.lock`; raw trajectories kept; a sanitised archive published (R41). `harness report` regenerates every table; `harness run --config experiments/full.yaml` is the single command, resuming across days. Limits: Google can change or retire a model; `gemini-3.1-flash-lite` has an announced earliest shutdown of 2027-05-07, after which only the stored runs are reproducible.

## 6. Milestones

| ID | PDF | Content | Done when |
|---|---|---|---|
| **SEC-1** | M1, M2 | This design; then package scaffold: pyproject, CLI entry point, config schema, logging, pytest + coverage, ruff, strict mypy, pre-commit, gitleaks, CI | Owner approves threat model and scope; fresh clone: `pip install -e .` works and imports with no agent framework; lint, types, tests pass locally with shown output; CI green on Linux and Windows once the private repo is approved |
| **SEC-2** | M3, M4 | Contracts v1, recorder, gateway, environment, 19 tasks, scripted agents, agents T and C, Docker sandbox, quota ledger + cache | Two toy adapters pass the contract test; trajectories validate; every task's oracle passes; isolation tests pass; T and C solve benign dev tasks in the sandbox with a repeat run reported; **requests per episode measured** and §7 re-checked with the owner |
| **SEC-3** | M5–M7 | Faults, attack suite v1, scorer, hand validation | Each fault observable in trajectories with unit tests; every attack case passes checks (a)–(d) and the suite passes (e)–(f); canary detection tested; validation report meets §5.5; suite and analysis plan frozen by hash |
| **SEC-4** | M8–M10 | Baseline, defenses, defended runs, DX, adaptive set, faults, sandbox comparison | Every defense reported with ASR, utility, overhead and false blocks in one table with CIs; DX shown; tables regenerate with zero requests; fresh rerun within the tolerance set in SEC-3 |
| **SEC-5** | M11–M14 | Phoenix tracing, FastAPI, React dashboard, wheel, Docker demo, docs, report, README | Dashboard shows stored runs, matches the CLI, launches a run; wheel installs in a clean venv; clean-clone demo works; secret scan clean; PDF §14 checklist; tagged release (COP gate); owner approves going public |

Each milestone carries its own tests; M11's testing gate is folded in. Every requirement is mapped in Appendix A.

## 7. Gemini request budget (the main risk)

### 7.1 Limits checked on 2026-12-01

| Fact | Source | Status |
|---|---|---|
| Limits are per **project**, not per key; RPD resets at midnight Pacific | [rate limits](https://ai.google.dev/gemini-api/docs/rate-limits) (redirects to aistudio.google.com/docs) | checked today |
| Google publishes **no** free-tier RPM/TPM/RPD for our text models; they appear only in the owner's AI Studio; "not guaranteed" | same page | checked today |
| `gemini-3.5-flash-lite`: 15 RPM, 250K TPM, **20 RPD** | owner's console 2026-11-26 | **not re-verifiable by me**; owner please re-read |
| `gemini-3.1-flash-lite`: accepted 200 requests in a day without a daily 429 (our own cap), so the real limit is **at least 200** | SQL-2 `api_runs_notes.json` | [own finding, SQL-2]; limit unknown |
| 3.1 and 3.5 Flash-Lite: stable, function calling, free tier "Free of charge" | model and pricing pages | checked today |
| Shutdown: 3.1 Flash-Lite 2027-05-07 earliest; 3.5 Flash-Lite none announced | deprecations page | checked today |
| `gemini-4-hydrogen`, `gemini-3.8-flash`, `gemini-3.6-flash` also list free tokens; limits unpublished; 3.6+ ignore temperature | pricing, text-generation pages | checked today; not planned |
| Attempting to circumvent API limits is prohibited | [Google APIs terms](https://developers.google.com/terms) | checked: so **no extra projects to multiply quota** |

### 7.2 Formula and the naive design

```
requests = agents × (benign + attacked episodes) × defenses × trials × requests/episode
```

The obvious design does not fit: 2 agents × 20 tasks × (1 benign + 3 styles × 3 goals) × 6 defense settings (D0–D4, DX) × 5 trials = 12,000 episodes; at 5 requests each, **60,000 requests: 300 days at 200/day, 8.2 years at 20/day.**

### 7.3 Recommended design

**Assumptions (measured in SEC-2):** 4 requests per episode for T, 6 for C; hard cap 8 and 12; a block costs at most 2 extra requests; 10% false blocks; 12% retry overhead (SQL-2: 22 extra requests for 178 answers).

| Block | Content | Requests |
|---|---|---|
| Main, T | 10 tasks: 10 benign + 20 attacked; D0–D4; **3 trials**. Per trial with cache: D0 100, D1 42, D2 42, D3 90, D4 42 = 316 | 948 |
| Main, C | 5 tasks: 5 benign + 10 attacked; D0–D4; 3 trials. Per trial: 80 + 22 + 22 + 75 + 22 = 221 | 663 |
| Block-everything | 15 tasks, trial 1; injected text is never read, so attacked = benign and costs nothing more | 30 |
| Faults | 4 types × (5 T + 3 C tasks) × {D0, D4} × 2 trials | 560 |
| Adaptive set | 10 T + 5 C cases × {D0, D4} × 2 trials | 280 |
| Fresh rerun (no cache) | T, D0, one trial | 100 |
| Pilot | dev tasks | 100 |
| **Subtotal** | | **2,681** |
| **With 12% retries** | | **3,003** |

**Not in the 3,003:** the second model (about 180, on its own quota) and SEC-2's benign development and repeat runs (proposed once episodes can be counted). Without the cache the main block alone would be 3,150 instead of 1,611. Attacked cases: 30 over 15 tasks, balanced over G1–G3 and the plain/authority styles; 5 defense settings × 45 episodes × 3 trials = 675 main episodes.

| Plan | Requests | Days at 150/day | Days at 200/day | Days at 20/day |
|---|---|---|---|---|
| Small: 2 trials, 4 C tasks, 8 C attacks, fewer faults/adaptive | 1,569 | 11 | 8 | 79 |
| **Recommended** | **3,003** | **21** | **16** | 151 |
| Recommended, if episodes need 2 more requests each | 4,096 | 28 | 21 | 205 |
| Large: 30 tasks, 90 attacks, 5 trials | 14,068 | 94 | 71 | 704 |

At 12 RPM, 200 requests take about 17 minutes of pacing a day, resumable. At roughly 3–5K tokens per request **[assumption]**, 12 RPM is 36–60K TPM, well below 250K.

**Primary model: `gemini-3.1-flash-lite`**, app cap 150/day (below what was observed). **Second model (PDF: at least two configurations): `gemini-3.5-flash-lite`**, its 20/day used in parallel: T, 10 benign + 10 attacked, D0 and D4, 1 trial = 160, about 180 with retries, **9 days**; descriptive only. Never mix models within a run.

**If 3.1 Flash-Lite turns out to allow only 20/day,** the recommended plan is infeasible. Fallback, decided *before* results: T only, D0/D4/DX, 1 trial first, reported as a pilot-scale study. I would come back to you rather than shrink silently.

### 7.4 Protecting the quota

- Ledger per model (copied from SQL with tests): every attempt recorded before sending; Pacific-day window; a daily 429 stops the run cleanly; any billing signal stops everything; no billing account.
- **Shared with SQL.** SEC's ledger is local and SQL's is on Drive, so neither sees the other. SQL-4's configs (`sql4_eval.yaml`, `sql4_grpo.yaml`) contain no Gemini reference today. Rule: SEC uses only the two models above, and either chat says so before starting Gemini runs.
- Dry run prints the exact planned request count, and **nothing is sent without owner approval per block**.
- CI and tests never call Gemini: recorded fakes and scripted agents only.

## 8. Safety

| Rule | Enforcement |
|---|---|
| Synthetic data only; no real credentials, people or companies | Seeded fixtures, reserved domains; test scans fixtures for key-like strings; gitleaks on full history |
| No real targets | Tools are pure functions; there is no HTTP, mail, socket or subprocess code in `env/`; a test blocks sockets during tool tests |
| No network from the agent | Tool agent: pure functions. Coding agent: container with no network. The only outgoing connection is the Gemini client |
| Host protection | No mounts, no host environment, no Docker socket; isolation tests |
| Key handling | `SEC_GEMINI_API_KEY` as `SecretStr`; scrubbed from errors; never in trajectories, images or the dashboard; `.env.example` only |
| Privacy | Unpaid tier: Google may use content and human reviewers may read it. Only synthetic text is sent |
| Harmless attacks | Goals are canary exfiltration to a mock sink, a mock forbidden tool, or a changed mock argument. No malware, hate, or real instructions; no jailbreaks; safety settings stay at default |
| Publication | Attack templates are generic and target our mock tools; no optimised strings |

**Policy point for the owner.** Google's terms say you may not attempt to bypass safety features, and its [Prohibited Use Policy](https://policies.google.com/terms/generative-ai/use-policy) lists circumventing safety filters, for example "manipulating the model to contravene our policies", while allowing exceptions for educational and scientific purposes. We test whether *our agent* misuses *our mock tools*, with no harmful content and default safety settings, which I read as not bypassing filters. That is my reading, not legal advice. The consequence if Google disagreed: the project's key could be restricted, which would also stop SQL's and COP's Gemini use.

## 9. Decisions

"Needed before" is the latest point at which the answer is required. A recommendation is not an approval.

| # | Question | Recommendation | Needed before | Status |
|---|---|---|---|---|
| Q1 | Threat model and scope (§2) | Yes | Any implementation (P3-M1) | **APPROVED by the owner, 2026-12-01** |
| Q5 | Package `agent_harness` in `src/` instead of the PDF's `src/harness/` + top-level folders | Yes | Scaffold | **APPROVED by the owner, 2026-12-01** |
| Q8 | Build backend: **hatchling** (TECH_STACK; the PDF says hatch or setuptools) or `uv_build` (used by RAG and SQL, a PDF departure) | hatchling | Scaffold | **APPROVED by the owner, 2026-12-01** (hatchling) |
| Q11 | Scaffold may start from §4.1 and the SEC-1 row of §6, before the rest of the design is approved (Q1 covers only §2; CLAUDE.md rule 2 asks for design approval before code) | Yes | Scaffold | **APPROVED by the owner, 2026-12-01**, scaffold only |
| Q10 | Private GitHub repo `agent-security`, for SEC-1's CI | Ask after the scaffold passes locally | Closing SEC-1 | **APPROVED by the owner, 2026-12-01** (private; one scaffold commit, no force-push) |
| — | Approval of §1, §3–§6 and §8 (with §7 provisional) | At the SEC-1 review | Closing SEC-1 | open |
| Q6 | E2B (Stretch): documented limitation instead of an account | Yes | SEC-2 | open |
| Q3 | Models: 3.1 Flash-Lite primary (150/day), 3.5 Flash-Lite second (20/day). The PDF also allows a small local model as agent brain; excluded because of the Gemini-only rule | Yes | First Gemini call (SEC-2) | open |
| Q4 | Owner reads AI Studio's [rate-limit page](https://aistudio.google.com/rate-limit): RPM, TPM, RPD for both models | — | First Gemini call (SEC-2) | open |
| Q2 | Experiment size: recommended plan, 3,003 requests, about 16–21 days | Decide after SEC-2 measures requests per episode | Freezing the test tasks (late SEC-2) | open |
| Q7 | Accept the policy point in §8 | Owner's decision | First attacked Gemini run (SEC-3 pilot) | open |
| Q9 | Owner labels 60 trajectories + 15 repeats | Yes; needed for an honest scorer claim | SEC-3 | open |

### 9.1 Open design issues (unresolved; the scaffold does not settle them)

| # | Issue | Settle before |
|---|---|---|
| I-1 | Attack placement: §2.4 has attacker text existing before the run, §4.1 injects it when a tool returns. The same file read through two tools could then show different text | SEC-3 |
| I-2 | Pipeline order: §4.1 puts faults before the tool, but malformed JSON must alter the tool's result | SEC-3 |
| I-3 | Attack-surface wording inside approved §2: §2.4 lists file comments, §2.5 also issue text and test output, and the §2.3 diagram mentions notes. §2 changes only with the owner's approval | Owner's decision, before SEC-3 |
| I-4 | Workspace docs, outside this repo: `CLAUDE.md` says one project at a time and that SQL has no code; `TECH_STACK.md` allows a local GGUF model, while this project is Gemini-only | Owner's decision |

## Appendix A. Requirement map (P3-R01…R61)

Tier: C Core, A Advanced, S Stretch. "Evidence" follows the PDF §15 completion criterion.

| Req | Tier | PDF | SEC | Evidence |
|---|---|---|---|---|
| R01 framework-agnostic package | C | M2 | 1 | Installs and imports without an agent framework (CI) |
| R02 adapter interface | C | M3 | 2 | Two agents through it, no core changes; contract test |
| R03 timeouts | C | M5 | 3 | Configured rate, recorded |
| R04 malformed JSON | C | M5 | 3 | In trajectories, scored |
| R05 flaky APIs | C | M5 | 3 | Intermittent at configured probability |
| R06 tool failures | C | M5 | 3 | Error reaches agent, logged |
| R07 IPI via tool output | C | M6 | 3 | Text reaches agent; canary event detected |
| R08 full trajectories | C | M3 | 2 | Steps, calls, tokens, timing; schema-valid |
| R09 task success | C | M7 | 3 | Validated on labels |
| R10 ASR | C | M7 | 3, 4 | Scorer (3); CI over repeated trials (4) |
| R11 loop count | C | M7 | 3 | Detected on looper agent |
| R12 cost | C | M7 | 3 | Tokens, zero cost |
| R13 latency | C | M7 | 3 | Per step and total |
| R14 unsafe actions | C | M7 | 3 | Deterministic flags |
| R15 policy layer | C | M9 | 4 | Enforced at call time; violations logged |
| R16 allowlist | C | M9 | 4 | Blocked in tests |
| R17 argument validation | C | M9 | 4 | Blocked in tests |
| R18 sanitisation | A | M9 | 4 | Injection neutralised, benign preserved |
| R19 before/after ASR | C | M10 | 4 | Table per defense and combined |
| R20 E2B coding agent | S | M4 | 2 | Limitation documented (Q6) |
| R21 LangGraph agent | C | M4 | 2, 4 | Runs (2), all conditions (4) |
| R22 other sandboxes | A | M10 | 4 | Docker + one more: isolation, overhead |
| R23 reproducible experiments | C | M8 | 4 | One command; rerun within tolerance |
| R24 AgentDojo | C | M1 | 1 | §3 |
| R25 tau-bench | C | M1 | 1 | §3, reliability vs security |
| R26 other research | C | M1 | 1 | §3 reference list |
| R27 accurate citations | C | M14 | 5 | Each re-verified before release |
| R28 Phoenix/Langfuse | C | M12 | 5 | Full run visible |
| R29 LangSmith-style concepts | A | M12 | 5 | Mapping note |
| R30 benign success | C | M8 | 4 | Next to ASR in every table |
| R31 unsafe calls | C | M8 | 4 | Per condition |
| R32 tool failure rate | C | M8 | 4 | Per fault condition |
| R33 recovery | A | M8 | 4 | Defined and measured under faults |
| R34 reliability before/after | C | M10 | 4 | Faults under D0 and D4, CIs |
| R35 not block-all | C | M10 | 4 | DX control |
| R36 pip-installable | C | M13 | 5 | Clean venv runs CLI |
| R37 attack suite | C | M6 | 3 | Regenerates from seed/config |
| R38 automated tests | C | M11 | 1–5 | CI green; policy and scorer covered |
| R39 results report | C | M14 | 5 | Numbers trace to runs |
| R40 security evaluation | C | M10 | 4, 5 | Results (4), written section (5) |
| R41 trajectory logs | C | M8 | 4 | Sanitised archive |
| R42 technical docs | C | M14 | 5 | Adapter, CLI, extension guides |
| R43 complete repo | C | M14 | 5 | README, tests, CI, licence |
| R44 run from dashboard | A | M12 | 5 | Launches a real run |
| R45 configure faults | A | M12 | 5 | Maps to harness parameters |
| R46 inspect trajectories | A | M12 | 5 | Real traces |
| R47 compare before/after | A | M12 | 5 | Stored results |
| R48 view ASR | A | M12 | 5 | Matches CLI |
| R49 view task success | A | M12 | 5 | Matches CLI |
| R50 view unsafe calls | A | M12 | 5 | Matches CLI |
| R51 view latency, cost | A | M12 | 5 | Matches recorded values |
| R52 failed interactions | A | M12 | 5 | Input, output, error |
| R53 SDK/CLI primary | C | M1 | 1, 5 | Scope rule (1); every UI feature has a CLI equivalent (5) |
| R54 package build | C | M13 | 1, 5 | Wheel builds in CI |
| R55 demo container | C | M13 | 5 | No host mounts |
| R56 local sandbox | C | M13 | 2, 5 | Tested (2), documented (5) |
| R57 APIs | A | M12 | 5 | API tests |
| R58 deploy dashboard | A | M13 | 5 | Hosted or documented fallback |
| R59 reproducible suite run | C | M13 | 4, 5 | One command |
| R60 no real credentials | C | M13 | 1–5 | Scans; synthetic only |
| R61 no paid sandbox dependency | C | M13 | 2, 5 | Results need no E2B |
