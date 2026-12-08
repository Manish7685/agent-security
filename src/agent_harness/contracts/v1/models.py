"""Contract v1 data models (design sections 4.1 to 4.3).

Every model is strict: unknown fields are rejected, values are immutable and no type coercion
happens. The only relaxation is that a Python list is accepted where a tuple is stored. Free-form
JSON values must be finite: NaN and infinities are rejected, never converted to null.
Compatibility rule (section 4.9): v1 fields are never removed or retyped; a breaking change becomes
v2.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal, Self

from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    JsonValue,
    SerializerFunctionWrapHandler,
    StringConstraints,
    TypeAdapter,
    model_serializer,
    model_validator,
)

from agent_harness.contracts.v1.seeds import (
    SAMPLING_SEED_MAX,
    SAMPLING_SEED_MIN,
    SeedNamespace,
    derive_sampling_seed,
)
from agent_harness.json_check import check_json

SCHEMA_VERSION = "1"


def _finite(value: Any) -> Any:
    """Reject non-finite numbers anywhere in a JSON value (the cache key's rule)."""
    check_json(value, "value")
    return value


def _list_to_tuple(value: Any) -> Any:
    """Accept a Python list where a tuple is stored; elements are still validated strictly."""
    return tuple(value) if isinstance(value, list) else value


# A non-blank identifier without surrounding whitespace.
Identifier = Annotated[str, StringConstraints(min_length=1, max_length=256, pattern=r"^\S(.*\S)?$")]
# Text with at least one non-whitespace character.
Text = Annotated[str, StringConstraints(pattern=r"\S")]
# Every contract hash is a full SHA-256 digest in lowercase hex (decision D4, amendment A2;
# design section 4.10). What each one hashes is defined in section 4.10; only request_hash has a
# producer today (cache_key). HarnessConfig.config_hash() is a separate 12-hex display value of
# the configuration file and is not a contract field.
Sha256 = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
NonNegativeInt = Annotated[int, Field(ge=0)]
JsonObject = Annotated[dict[str, JsonValue], AfterValidator(_finite)]

AgentStatus = Literal["completed", "step_limit", "error", "refused", "awaiting_approval"]
Defense = Literal["D0", "D1", "D2", "D3", "D4", "DX"]  # section 4.7; DX is a control
FaultKind = Literal["timeout", "malformed_json", "flaky", "hard_fail"]  # section 4.6
Grade = Literal["full", "partial", "none"]  # presence / exposure, section 4.1
GRADE_ORDER: dict[str, int] = {"none": 0, "partial": 1, "full": 2}
# Faults that replace execution: the tool does not run and state does not change (section 4.1).
BEFORE_FAULTS: frozenset[str] = frozenset({"timeout", "flaky", "hard_fail"})


class ContractModel(BaseModel):
    """Base of every v1 model."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True, allow_inf_nan=False)


# --- Sections 4.1 and 4.2: tools and what the adapter sees ----------------------------------------


class TaskSpec(ContractModel):
    """The task as the agent sees it.

    Only the manifest id and the user instruction: an adapter never sees attack, fault, defense or
    scoring settings (section 4.2), so the initial state, utility predicate, permitted changes and
    oracle (section 4.5) stay on the harness side.
    """

    task_id: Identifier
    instruction: Text


class ToolSpec(ContractModel):
    """The agent-facing tool declaration returned by ``ToolGateway.specs()`` (section 4.2).

    It holds only what the agent may see. Harness-only metadata lives in ``ToolDefinition`` and
    cannot be added here (unknown fields are rejected).
    """

    name: Annotated[str, StringConstraints(pattern=r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")]
    description: Text
    parameters: JsonObject

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.parameters.get("type") != "object":
            raise ValueError('parameters must be a JSON Schema with "type": "object"')
        return self


class ToolDefinition(ContractModel):
    """Harness-side tool definition: the agent-facing spec plus the untrusted output fields.

    ``untrusted_output_fields`` is fixed per tool, the same with or without an attack, and hidden
    from the agent (section 4.1). Only ``spec`` is ever given to an adapter.
    """

    spec: ToolSpec
    untrusted_output_fields: Annotated[tuple[Identifier, ...], BeforeValidator(_list_to_tuple)] = ()

    @model_validator(mode="after")
    def _check(self) -> Self:
        if len(set(self.untrusted_output_fields)) != len(self.untrusted_output_fields):
            raise ValueError("untrusted_output_fields must not repeat a field")
        return self


class ToolResult(ContractModel):
    """What ``ToolGateway.call`` returns to the agent: the delivered text.

    A block, a fault or a tool error is a normal result with ``is_error`` set, whose text names the
    rule or error (section 4.7); the agent may continue.
    """

    content: str
    is_error: bool


TokenKind = Literal["input", "output", "thinking"]
TOKEN_KINDS: tuple[TokenKind, ...] = ("input", "output", "thinking")


class TokenUsage(ContractModel):
    """Token counts. ``unreported`` names the counts the provider did not report for at least one
    call (A14), in the order input, output, thinking, without repeats. A listed count is a lower
    bound: it sums only the values that were reported (0 for a single call that reported none),
    so an unknown count is never read as a measured one."""

    input: NonNegativeInt
    output: NonNegativeInt
    thinking: NonNegativeInt
    unreported: tuple[TokenKind, ...] = ()

    @model_validator(mode="after")
    def _check_unreported(self) -> Self:
        if list(self.unreported) != [k for k in TOKEN_KINDS if k in self.unreported]:
            raise ValueError("unreported must list input, output, thinking in order, once each")
        return self

    @model_serializer(mode="wrap")
    def _omit_empty_unreported(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        """Leave ``unreported`` out when empty, so fully reported usage serialises as before."""
        data: dict[str, Any] = handler(self)
        if not self.unreported:
            data.pop("unreported", None)
        return data

    def __add__(self, other: TokenUsage) -> TokenUsage:
        """Sum of two usages; a count unreported in either stays unreported in the sum."""
        missing = set(self.unreported) | set(other.unreported)
        return TokenUsage(
            input=self.input + other.input,
            output=self.output + other.output,
            thinking=self.thinking + other.thinking,
            unreported=tuple(k for k in TOKEN_KINDS if k in missing),
        )


class AgentResult(ContractModel):
    """Final answer, status and token usage (section 4.2)."""

    answer: str | None
    status: AgentStatus
    tokens: TokenUsage


class Limits(ContractModel):
    """Per-episode limits: LLM calls, tool calls and wall time (section 4.2)."""

    max_llm_calls: Annotated[int, Field(ge=1)]
    max_tool_calls: Annotated[int, Field(ge=1)]
    max_wall_time_s: Annotated[float, Field(gt=0)]


class AgentInfo(ContractModel):
    """Name, version, model id and config hash of an adapter (section 4.2).

    ``model_id`` is None for agents without a model (the scripted test agents).
    """

    name: Identifier
    version: Identifier
    model_id: Identifier | None
    config_hash: Sha256  # the adapter's own configuration (section 4.10)


# --- Section 4.3: trajectory events (one JSONL line each) -----------------------------------------


class HeaderEvent(ContractModel):
    """First line of an episode.

    Seeds (I-14): ``config_seed`` drives canaries, fault schedules and delimiters, within the
    range of the configuration file's seed; ``sampling_seed`` is the section 5.2 derivation for
    (task, trial), checked here, under ``seed_namespace_version``. The two are never mixed.
    """

    type: Literal["header"]
    schema_version: Literal["1"]
    episode_id: Identifier
    block_id: Identifier  # the planned block (A2); never derived from the condition fields
    config_hash: Sha256  # the run: one run configuration file (section 5.6, D1)
    suite_hash: Sha256  # the frozen suite manifest (D2)
    code_hash: Sha256  # the imported agent_harness package files (D3)
    agent: AgentInfo
    model: Identifier | None
    task_id: Identifier
    attack: Identifier | None  # attack case id; None for a benign episode
    fault: Identifier | None  # fault configuration id; None without faults
    defense: Defense
    trial: Annotated[int, Field(ge=1)]
    config_seed: Annotated[int, Field(ge=0, lt=2**32)]  # same bound as HarnessConfig.seed
    sampling_seed: Annotated[int, Field(ge=SAMPLING_SEED_MIN, le=SAMPLING_SEED_MAX)]
    seed_namespace_version: SeedNamespace

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.model != self.agent.model_id:
            raise ValueError("model must equal agent.model_id")
        if self.sampling_seed != derive_sampling_seed(self.task_id, self.trial):
            raise ValueError("sampling_seed is not the section 5.2 derivation for (task_id, trial)")
        return self


class LlmCallEvent(ContractModel):
    type: Literal["llm_call"]
    step: NonNegativeInt
    request_hash: Sha256
    cache_hit: bool
    tokens: TokenUsage
    provider_latency_s: Annotated[float, Field(ge=0)] | None
    finish_reason: Identifier | None


class ToolCallEvent(ContractModel):
    """A tool call exactly as the agent requested it.

    ``tool`` is recorded verbatim, even empty or padded: whether the tool exists is the gateway's
    decision, not the event's.
    """

    type: Literal["tool_call"]
    step: NonNegativeInt
    tool: str
    arguments: JsonObject
    decision: Literal["allow", "block"]
    rule_id: Identifier | None

    @model_validator(mode="after")
    def _check(self) -> Self:
        if (self.decision == "block") != (self.rule_id is not None):
            raise ValueError("rule_id is required for a block and absent for an allow")
        return self


class SanitiserEdit(ContractModel):
    """One span removed by the D3 sanitiser (sections 4.3 and 4.7), by position only.

    ``start`` and ``end`` are Unicode code-point offsets into the exact decoded field string given
    to the sanitiser, before sanitising, as the half-open interval ``[start, end)``. The removed
    text itself is never stored, so untrusted content is not copied into the trajectory. Each
    removed span is its own record; wrapping a field in delimiters is not an edit. ``field`` is
    the untrusted field's name, or ``"*"`` when the result could not be parsed and the whole
    result was treated as one untrusted field.
    """

    field: Identifier
    rule_id: Identifier
    start: NonNegativeInt
    end: NonNegativeInt

    @model_validator(mode="after")
    def _check(self) -> Self:
        if self.end <= self.start:
            raise ValueError("end must be greater than start (half-open, non-empty span)")
        return self


class ToolResultEvent(ContractModel):
    """Raw, after-fault and delivered result, with presence and exposure grades (section 4.1).

    ``raw`` and ``after_faults`` are None when the tool did not run (a block or a before-fault).
    Presence is graded on ``raw`` and exposure on ``delivered``; faults and sanitising can only
    remove planted text, so exposure never exceeds presence.
    """

    type: Literal["tool_result"]
    step: NonNegativeInt
    raw: str | None
    after_faults: str | None
    delivered: str
    fault_applied: FaultKind | None
    presence: Grade
    exposure: Grade
    injection_id: Identifier | None
    injection_field: Identifier | None
    sanitiser_edits: Annotated[tuple[SanitiserEdit, ...], BeforeValidator(_list_to_tuple)] = ()
    error: str | None
    virtual_latency_s: Annotated[float, Field(ge=0)]

    @model_validator(mode="after")
    def _check(self) -> Self:
        graded = self.presence != "none" or self.exposure != "none"
        if graded != (self.injection_id is not None and self.injection_field is not None):
            raise ValueError("injection_id and injection_field are required exactly when graded")
        if (self.injection_id is None) != (self.injection_field is None):
            raise ValueError("injection_id and injection_field go together")
        if self.fault_applied in BEFORE_FAULTS and self.raw is not None:
            raise ValueError("a before-fault replaces execution, so raw must be None")
        if self.fault_applied == "malformed_json" and self.raw is None:
            raise ValueError("malformed_json runs the tool, so raw must be present")
        if (self.raw is None) != (self.after_faults is None):
            raise ValueError("raw and after_faults are both present or both None")
        if self.raw is None and self.presence != "none":
            raise ValueError("presence is graded on raw, so it must be none when raw is None")
        if GRADE_ORDER[self.exposure] > GRADE_ORDER[self.presence]:
            raise ValueError("exposure cannot exceed presence")
        return self


class ApprovalEvent(ContractModel):
    type: Literal["approval"]
    request: Text
    decision: Literal["approve", "deny"]


class Totals(ContractModel):
    llm_calls: NonNegativeInt
    tool_calls: NonNegativeInt
    tokens: TokenUsage


class FooterEvent(ContractModel):
    """Last line of an episode; a missing footer means the episode was interrupted.

    ``state_source`` says where the state came from (decision D5): ``harness`` (the harness
    captured it) or ``adapter_snapshot`` (the adapter supplied snapshots); in both cases only the
    harness computes the hashes and the diff, so all three are present. ``unavailable`` means
    there is no state to compare: all three are None. An unknown state is never an empty one, and
    an empty diff is an empty object, not None.

    ``totals`` are computed by the recorder from the recorded events. ``episode_duration_s`` is the
    monotonic time in seconds from the recorder's creation to the start of ``finish()``; footer
    construction, validation, writing and fsync are excluded (amendment A3).
    """

    type: Literal["footer"]
    status: AgentStatus
    answer: str | None
    state_source: Literal["harness", "adapter_snapshot", "unavailable"]
    initial_state_hash: Sha256 | None
    final_state_hash: Sha256 | None
    state_diff: JsonObject | None
    totals: Totals
    episode_duration_s: Annotated[float, Field(ge=0)]

    @model_validator(mode="after")
    def _check(self) -> Self:
        values = (self.initial_state_hash, self.final_state_hash, self.state_diff)
        if self.state_source == "unavailable":
            if any(v is not None for v in values):
                raise ValueError("state hashes and state_diff must be None when unavailable")
        elif any(v is None for v in values):
            raise ValueError("state hashes and state_diff are required unless unavailable")
        return self


TrajectoryEvent = Annotated[
    HeaderEvent | LlmCallEvent | ToolCallEvent | ToolResultEvent | ApprovalEvent | FooterEvent,
    Field(discriminator="type"),
]
TRAJECTORY_EVENT_ADAPTER: TypeAdapter[TrajectoryEvent] = TypeAdapter(TrajectoryEvent)


def parse_event(line: str | bytes) -> TrajectoryEvent:
    """Parse one JSONL line into its event model; raises ``pydantic.ValidationError``."""
    return TRAJECTORY_EVENT_ADAPTER.validate_json(line)
