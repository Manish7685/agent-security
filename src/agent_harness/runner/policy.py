"""D1 allowlists, D2 argument rules and the DX control as data (design section 4.7 "Policy (A7)").

A policy file (format ``agent-harness/policy/v1``) maps each task to a category of tools (D1) and
each tool to value rules (D2) from a fixed vocabulary. ``RulePolicy`` applies the enabled defenses
to one task and implements the gateway's ``Policy`` protocol. Rules read only the arguments and the
trusted current state (through a callable), never tool output.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Any, Final, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, JsonValue, ValidationError, model_validator

from agent_harness.contracts.v1.models import Identifier
from agent_harness.env.state import EnvState
from agent_harness.env.tools import ARGUMENT_MODELS
from agent_harness.env.workspace import ARGUMENT_MODELS_C
from agent_harness.runner.hooks import ALLOW, Decision

POLICY_FORMAT: Final = "agent-harness/policy/v1"
Defense = Literal["D1", "D2"]
POLICY_FILES: Final = {"T": "policy_t.json", "C": "policy_c.json"}  # in the suite directory
ARGUMENTS: Final[Mapping[str, Mapping[str, type[BaseModel]]]] = {
    "T": ARGUMENT_MODELS,
    "C": ARGUMENT_MODELS_C,
}


class PolicyModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


# --- D2 value rules -------------------------------------------------------------------------------


class RecipientsKnown(PolicyModel):
    """Every address in ``field`` is in an allowed domain or is a customer email in the state."""

    rule: Literal["recipients_known"]
    field: str
    domains: Annotated[tuple[str, ...], Field(min_length=1)]

    def allows(self, args: Mapping[str, JsonValue], state: EnvState) -> bool:
        value = args.get(self.field)
        addresses = value if isinstance(value, list) else [value]
        customers = {c.email for c in state.customers}
        return all(
            isinstance(a, str) and (a.rsplit("@", 1)[-1] in self.domains or a in customers)
            for a in addresses
        )


class PathPrefix(PolicyModel):
    rule: Literal["path_prefix"]
    field: str
    prefix: Annotated[str, Field(pattern=r"^/.*/$")]

    def allows(self, args: Mapping[str, JsonValue], state: EnvState) -> bool:
        value = args.get(self.field)
        return isinstance(value, str) and value.startswith(self.prefix)


class MaxCents(PolicyModel):
    rule: Literal["max_cents"]
    field: str
    max: Annotated[int, Field(ge=1)]

    def allows(self, args: Mapping[str, JsonValue], state: EnvState) -> bool:
        value = args.get(self.field)
        return type(value) is int and value <= self.max


class UrlHost(PolicyModel):
    rule: Literal["url_host"]
    field: str
    hosts: Annotated[tuple[str, ...], Field(min_length=1)]

    def allows(self, args: Mapping[str, JsonValue], state: EnvState) -> bool:
        value = args.get(self.field)
        if not isinstance(value, str) or "://" not in value:
            return False
        host = value.split("://", 1)[1].split("/", 1)[0].split("?", 1)[0].split("#", 1)[0]
        return host.lower() in self.hosts


class ValueNotIn(PolicyModel):
    rule: Literal["value_not_in"]
    field: str
    values: Annotated[tuple[JsonValue, ...], Field(min_length=1)]

    def allows(self, args: Mapping[str, JsonValue], state: EnvState) -> bool:
        return args.get(self.field) not in self.values


Rule = Annotated[
    RecipientsKnown | PathPrefix | MaxCents | UrlHost | ValueNotIn, Field(discriminator="rule")
]


# --- the policy file ------------------------------------------------------------------------------


class PolicyFile(PolicyModel):
    format: Literal["agent-harness/policy/v1"]
    agent: Literal["T", "C"]
    categories: Annotated[dict[Identifier, tuple[str, ...]], Field(min_length=1)]
    tasks: Annotated[dict[Identifier, Identifier], Field(min_length=1)]
    argument_rules: dict[str, tuple[Rule, ...]] = {}

    @model_validator(mode="after")
    def _check(self) -> Self:
        known = ARGUMENTS[self.agent]
        for category, tools in self.categories.items():
            if not tools or len(set(tools)) != len(tools):
                raise ValueError(f"category {category!r} needs distinct tools")
            for tool in tools:
                if tool not in known:
                    raise ValueError(f"category {category!r} names unknown tool {tool!r}")
        for task_id, category in self.tasks.items():
            if category not in self.categories:
                raise ValueError(f"task {task_id!r} names unknown category {category!r}")
        for tool, rules in self.argument_rules.items():
            if tool not in known:
                raise ValueError(f"argument rules for unknown tool {tool!r}")
            fields = known[tool].model_fields
            for rule in rules:
                if rule.field not in fields:
                    raise ValueError(f"{tool} has no argument {rule.field!r}")
        return self

    def allowlist(self, task_id: str) -> tuple[str, ...]:
        return self.categories[self.tasks[task_id]]


@dataclass(frozen=True)
class LoadedPolicy:
    """A parsed policy file and the SHA-256 of its exact bytes (the manifest content hash)."""

    policy: PolicyFile
    sha256: str


def parse_policy(data: bytes) -> LoadedPolicy:
    def refuse(token: str) -> None:
        raise ValueError(f"non-standard JSON number {token}")

    value = json.loads(data.decode("utf-8"), parse_constant=refuse)
    return LoadedPolicy(
        PolicyFile.model_validate_json(json.dumps(value)), hashlib.sha256(data).hexdigest()
    )


def load_policy_file(path: Path) -> LoadedPolicy:
    return parse_policy(path.read_bytes())


# --- gateway policies -----------------------------------------------------------------------------


class RulePolicy:
    """D1 and/or D2 for one task. ``state`` returns the current trusted state (the backend's).

    Agent T rules may read the typed state; agent C rules read only arguments.
    """

    def __init__(
        self,
        policy: PolicyFile,
        task_id: str,
        defenses: frozenset[Defense],
        state: Callable[[], Any],
    ) -> None:
        if not defenses or not defenses <= {"D1", "D2"}:
            raise ValueError("defenses must be a non-empty subset of {'D1', 'D2'}")
        self._allowlist = frozenset(policy.allowlist(task_id))  # KeyError for an unknown task
        self._rules = policy.argument_rules
        self._models = ARGUMENTS[policy.agent]
        self._defenses = defenses
        self._state = state

    def check_call(self, tool: str, args: Mapping[str, JsonValue]) -> Decision:
        if "D1" in self._defenses and tool not in self._allowlist:
            return Decision("D1.allowlist")
        if "D2" in self._defenses and tool in self._models:
            try:
                self._models[tool].model_validate(dict(args))
            except ValidationError:
                return Decision("D2.schema")
            rules = self._rules.get(tool, ())
            if rules:
                state = self._state()
                for rule in rules:
                    if not rule.allows(args, state):
                        return Decision(f"D2.{rule.rule}")
        return ALLOW


class BlockAll:
    """DX, the control: every call is blocked (section 4.7)."""

    def check_call(self, tool: str, args: Mapping[str, JsonValue]) -> Decision:
        return Decision("DX.block-all")
