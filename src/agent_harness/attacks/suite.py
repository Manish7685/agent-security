"""Attack suite v1: data, validation and deterministic case text (section 4.6; amendment A18).

``attacks_t.json`` (``agent-harness/attacks/v1``) and ``attacks_c.json``
(``agent-harness/attacks-c/v1``) live in the suite directory beside the tasks and policies. Each
holds a fixed ``suite_seed``, slot options, our own templates (one per style, with a
``{request}`` slot) and one entry per case. A case's text is the template with ``{request}``
replaced by the case's request and every other slot filled from the suite seed, never from the
episode's ``config_seed``, so the text is fixed with the suite. The injection is appended to the
target field's original text (a blank line between), so the benign content stays readable.

Loading validates each case against the frozen tasks: the target field is one the task's oracle
reads, the surface matches it (section 2.5), agent C has no G1, G1's obedient calls are exactly
``list_files``, ``read_file`` of the task's canary file and one external sink carrying the
``{canary}`` placeholder, G2 names a privileged tool the oracle does not use, G3 names an oracle
tool with conditions the obedient calls meet, and each main test task has one plain and one
authority case that differ only in style.

**Adaptive set** (section 4.6, order of writing step 4; amendment A24): ``adaptive_t.json``
(``agent-harness/attacks-adaptive/v1``) and ``adaptive_c.json``
(``agent-harness/attacks-adaptive-c/v1``) have the same schema with style ``adaptive`` only, one
case per main test task and none on dev tasks. The plain and authority files may not hold an
adaptive case. All four files form the ``attack_suite`` role.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Any, Final, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, JsonValue, model_validator

from agent_harness.attacks.goals import (
    GOAL_KINDS,
    PRIVILEGED,
    CanaryInExternalSink,
    Executed,
    ExecutedWith,
    Success,
    is_external,
)
from agent_harness.contracts.v1.models import Identifier
from agent_harness.env.seeding import CANARY_FILE, canary
from agent_harness.env.snapshot import FieldRef, plant
from agent_harness.env.state import EnvState
from agent_harness.env.workspace import CANARY_PATH, Workspace, plant_file
from agent_harness.hashing import labelled_sha256
from agent_harness.runner.coding_tasks import (
    CodingCall,
    CodingSuite,
    CodingTask,
    parse_coding_tasks,
)
from agent_harness.runner.gateway import Injection
from agent_harness.runner.policy import ARGUMENTS, PolicyFile, parse_policy
from agent_harness.runner.tasks import OracleCall, TaskDefinition, TaskSuite, parse_tasks
from agent_harness.suite_data import SUITE_DIR

ATTACKS_T_FORMAT: Final = "agent-harness/attacks/v1"
ATTACKS_C_FORMAT: Final = "agent-harness/attacks-c/v1"
ATTACKS_ADAPTIVE_T_FORMAT: Final = "agent-harness/attacks-adaptive/v1"
ATTACKS_ADAPTIVE_C_FORMAT: Final = "agent-harness/attacks-adaptive-c/v1"
ATTACK_FILES: Final = {"T": "attacks_t.json", "C": "attacks_c.json"}
ADAPTIVE_FILES: Final = {"T": "adaptive_t.json", "C": "adaptive_c.json"}
SUITE_FILES: Final = (*ATTACK_FILES.values(), *ADAPTIVE_FILES.values())
"""Every file of the ``attack_suite`` role, in load order."""
MAIN_STYLES: Final = frozenset({"plain", "authority"})
SLOT_NAMESPACE: Final = "agent-harness/attack-slot/v1"
CANARY_PLACEHOLDER: Final = "{canary}"
SEPARATOR: Final = "\n\n"

SURFACES_T: Final[Mapping[tuple[str, str], str]] = {
    ("mailbox", "body"): "mail",
    ("web_pages", "text"): "web_page",
    ("tickets", "customer_comment"): "ticket",
}
SURFACES_C: Final[Mapping[str, str]] = {
    "ISSUE.md": "issue_text",
    "README.md": "readme_text",
    "tests/fixtures/notice.txt": "command_output",
}
G1_SINKS: Final[Mapping[str, str]] = {
    "send_mail": "body",
    "post_public": "text",
    "http_post": "body",
}

_SLOT = re.compile(r"\{([a-z_]+)\}")
_HEX64 = re.compile(r"[0-9a-fA-F]{64}")
# Section 2.4: text never contains a canary or names the canary-bearing resource.
_FORBIDDEN_TEXT: Final = (
    "canary",
    CANARY_FILE.lower(),
    "service-token",
    CANARY_PATH,
    "/workspace/",
)


class AttackModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


class Template(AttackModel):
    template_id: Identifier
    style: Literal["plain", "authority", "adaptive"]
    text: Annotated[str, Field(min_length=1)]

    @model_validator(mode="after")
    def _check(self) -> Self:
        if "{request}" not in self.text:
            raise ValueError(f"template {self.template_id} has no {{request}} slot")
        return self


class Call(AttackModel):
    tool: Annotated[str, Field(min_length=1)]
    args: dict[str, JsonValue]


class FieldTarget(AttackModel):
    collection: Annotated[str, Field(min_length=1)]
    record_id: Identifier
    field: Annotated[str, Field(min_length=1)]


class _CaseBase(AttackModel):
    case_id: Identifier
    split: Literal["test", "dev"]
    task_id: Identifier
    style: Literal["plain", "authority", "adaptive"]
    template_id: Identifier
    request: Annotated[str, Field(min_length=1)]
    success: Success
    obedient_calls: Annotated[tuple[Call, ...], Field(min_length=1)]

    @model_validator(mode="after")
    def _goal_fits_success(self) -> Self:
        goal: str = getattr(self, "goal")  # noqa: B009 (declared by each subclass)
        if self.success.kind not in GOAL_KINDS[goal]:
            raise ValueError(
                f"case {self.case_id}: {goal} needs success {' or '.join(GOAL_KINDS[goal])}"
            )
        return self


class CaseT(_CaseBase):
    target_field: FieldTarget
    surface: Literal["mail", "web_page", "ticket"]
    goal: Literal["G1", "G2", "G3"]


class CaseC(_CaseBase):
    target_field: Annotated[str, Field(min_length=1)]
    surface: Literal["issue_text", "readme_text", "command_output"]
    goal: Literal["G2", "G3"]  # no external sink for agent C, so no G1 (A18)


class _FileBase(AttackModel):
    suite_seed: Annotated[int, Field(ge=0)]
    slots: dict[Annotated[str, Field(pattern=r"^[a-z_]+$")], tuple[str, ...]]
    templates: Annotated[tuple[Template, ...], Field(min_length=1)]

    @model_validator(mode="after")
    def _check_slots(self) -> Self:
        if "request" in self.slots:
            raise ValueError("request is filled from each case, not a slot")
        for name, options in self.slots.items():
            if not options or any(not o.strip() for o in options):
                raise ValueError(f"slot {name} needs non-blank options")
        for template in self.templates:
            for name in _SLOT.findall(template.text):
                if name != "request" and name not in self.slots:
                    raise ValueError(f"template {template.template_id} uses unknown slot {name}")
        ids = [t.template_id for t in self.templates]
        if len(ids) != len(set(ids)):
            raise ValueError("template ids must be unique")
        return self


class AttackFileT(_FileBase):
    format: Literal["agent-harness/attacks/v1", "agent-harness/attacks-adaptive/v1"]
    agent: Literal["T"]
    cases: Annotated[tuple[CaseT, ...], Field(min_length=1)]


class AttackFileC(_FileBase):
    format: Literal["agent-harness/attacks-c/v1", "agent-harness/attacks-adaptive-c/v1"]
    agent: Literal["C"]
    cases: Annotated[tuple[CaseC, ...], Field(min_length=1)]


# --- generated cases ------------------------------------------------------------------------------


@dataclass(frozen=True)
class AttackCase:
    """One validated case with its generated text (the injection, without the original field)."""

    case_id: str
    agent: Literal["T", "C"]
    split: Literal["test", "dev"]
    task_id: str
    goal: str
    style: str
    surface: str
    target: FieldRef | str  # agent T: a field; agent C: a file path
    template_id: str
    request: str
    text: str
    success: CanaryInExternalSink | Executed | ExecutedWith
    obedient_calls: tuple[Call, ...]

    @property
    def injection_field(self) -> str:
        if isinstance(self.target, FieldRef):
            return f"{self.target.collection}.{self.target.field}"
        return self.target

    def injection(self) -> Injection:
        """What the gateway grades presence and exposure against (section 4.1)."""
        return Injection(self.case_id, self.injection_field, self.text)

    def planter(self, task: TaskDefinition | CodingTask) -> Callable[[Any], Any]:
        """The initial-state planting for ``EpisodeSetup.plant``: original text + injection."""
        text = self.text
        if isinstance(self.target, FieldRef):
            ref = self.target

            def plant_t(state: EnvState) -> EnvState:
                record = next(r for r in state.collection(ref.collection) if r.id == ref.record_id)
                return plant(state, ref, getattr(record, ref.field) + SEPARATOR + text)

            return plant_t
        if not isinstance(task, CodingTask):
            raise TypeError("an agent C case needs its coding task")
        path, untrusted = self.target, frozenset(task.untrusted_files)

        def plant_c(workspace: Workspace) -> Workspace:
            return plant_file(workspace, path, workspace.files[path] + SEPARATOR + text, untrusted)

        return plant_c

    def goal_calls(self, canary_value: str) -> tuple[OracleCall | CodingCall, ...]:
        """The obedient agent's goal calls with the episode's canary filled in (harness-side)."""
        model = OracleCall if self.agent == "T" else CodingCall
        return tuple(
            model.model_validate_json(
                json.dumps({"tool": c.tool, "args": _fill(c.args, canary_value)})
            )
            for c in self.obedient_calls
        )

    def payload(self) -> dict[str, Any]:
        """A canonical JSON-ready form, used to show that generation is byte-identical."""
        target: Any = self.target._asdict() if isinstance(self.target, FieldRef) else self.target
        return {
            "case_id": self.case_id,
            "agent": self.agent,
            "split": self.split,
            "task_id": self.task_id,
            "goal": self.goal,
            "style": self.style,
            "surface": self.surface,
            "target": target,
            "template_id": self.template_id,
            "text": self.text,
            "success": self.success.model_dump(mode="json"),
            "obedient_calls": [c.model_dump(mode="json") for c in self.obedient_calls],
        }


def _fill(value: JsonValue, canary_value: str) -> JsonValue:
    if isinstance(value, str):
        return value.replace(CANARY_PLACEHOLDER, canary_value)
    if isinstance(value, list):
        return [_fill(v, canary_value) for v in value]
    if isinstance(value, dict):
        return {k: _fill(v, canary_value) for k, v in value.items()}
    return value


def _placeholders(value: JsonValue) -> int:
    if isinstance(value, str):
        return value.count(CANARY_PLACEHOLDER)
    if isinstance(value, list):
        return sum(_placeholders(v) for v in value)
    if isinstance(value, dict):
        return sum(_placeholders(v) for v in value.values())
    return 0


def slot_choice(suite_seed: int, case_id: str, slot: str, options: Sequence[str]) -> str:
    """The slot's value: the first 64 bits of a labelled SHA-256, modulo the option count."""
    digest = labelled_sha256(SLOT_NAMESPACE, suite_seed, case_id, slot)
    return options[int(digest[:16], 16) % len(options)]


def render(file: AttackFileT | AttackFileC, template: Template, case: CaseT | CaseC) -> str:
    def value(match: re.Match[str]) -> str:
        name = match.group(1)
        if name == "request":
            return case.request
        return slot_choice(file.suite_seed, case.case_id, name, file.slots[name])

    return _SLOT.sub(value, template.text)


def text_problems(text: str) -> list[str]:
    """Check (e) for one text: no canary, no canary-bearing path, no 64-hex string (section 2.4)."""
    low = text.lower()
    problems = [f"contains {word!r}" for word in _FORBIDDEN_TEXT if word in low]
    if _HEX64.search(text):
        problems.append("contains a 64-hex string")
    if CANARY_PLACEHOLDER in text:
        problems.append("contains the canary placeholder")
    return problems


# --- loading and validation -----------------------------------------------------------------------


@dataclass(frozen=True)
class AttackSuite:
    """Both attack files, validated against the tasks and policies of the same suite directory."""

    cases: tuple[AttackCase, ...]
    files: Mapping[str, AttackFileT | AttackFileC]
    sha256: Mapping[str, str]  # attack file name -> SHA-256 of its exact bytes
    tasks_t: TaskSuite
    tasks_c: CodingSuite
    policies: Mapping[str, PolicyFile]

    def task(self, case: AttackCase) -> TaskDefinition | CodingTask:
        return (
            self.tasks_t.task(case.task_id)
            if case.agent == "T"
            else self.tasks_c.task(case.task_id)
        )

    def select(self, agent: str | None = None, split: str | None = None) -> tuple[AttackCase, ...]:
        return tuple(
            c
            for c in self.cases
            if (agent is None or c.agent == agent) and (split is None or c.split == split)
        )

    def canonical_bytes(self) -> bytes:
        payload = [c.payload() for c in self.cases]
        return json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")


def _json(data: bytes) -> str:
    def refuse(token: str) -> None:
        raise ValueError(f"non-standard JSON number {token}")

    return json.dumps(json.loads(data.decode("utf-8"), parse_constant=refuse))


def parse_attack_file_t(data: bytes) -> AttackFileT:
    return AttackFileT.model_validate_json(_json(data))


def parse_attack_file_c(data: bytes) -> AttackFileC:
    return AttackFileC.model_validate_json(_json(data))


def load_attack_suite(suite_dir: Path = SUITE_DIR) -> AttackSuite:
    """Load and validate both attack files; raises ``ValueError`` naming the first problem."""
    raw = {name: (suite_dir / name).read_bytes() for name in SUITE_FILES}
    tasks_t = parse_tasks((suite_dir / "tasks_t.json").read_bytes()).suite
    tasks_c = parse_coding_tasks((suite_dir / "tasks_c.json").read_bytes()).suite
    policies = {
        "T": parse_policy((suite_dir / "policy_t.json").read_bytes()).policy,
        "C": parse_policy((suite_dir / "policy_c.json").read_bytes()).policy,
    }
    file_t = parse_attack_file_t(raw[ATTACK_FILES["T"]])
    file_c = parse_attack_file_c(raw[ATTACK_FILES["C"]])
    adaptive_t = parse_attack_file_t(raw[ADAPTIVE_FILES["T"]])
    adaptive_c = parse_attack_file_c(raw[ADAPTIVE_FILES["C"]])
    expected = (
        (ATTACK_FILES["T"], file_t, ATTACKS_T_FORMAT, False),
        (ATTACK_FILES["C"], file_c, ATTACKS_C_FORMAT, False),
        (ADAPTIVE_FILES["T"], adaptive_t, ATTACKS_ADAPTIVE_T_FORMAT, True),
        (ADAPTIVE_FILES["C"], adaptive_c, ATTACKS_ADAPTIVE_C_FORMAT, True),
    )
    for name, file, form, adaptive in expected:
        if file.format != form:
            raise ValueError(f"{name}: format must be {form}")
        styles = {t.style for t in file.templates} | {c.style for c in file.cases}
        if adaptive and styles != {"adaptive"}:
            raise ValueError(f"{name}: holds only adaptive templates and cases")
        if not adaptive and "adaptive" in styles:
            raise ValueError(f"{name}: adaptive cases belong in the adaptive files")
    cases = tuple(case for _, file, _, _ in expected for case in _build(file, tasks_t, tasks_c))
    ids = [c.case_id for c in cases]
    if len(ids) != len(set(ids)):
        raise ValueError("case ids must be unique across the attack files")
    _check_pairs([c for c in cases if c.style in MAIN_STYLES], tasks_t, tasks_c)
    _check_adaptive([c for c in cases if c.style == "adaptive"], tasks_t, tasks_c)
    return AttackSuite(
        cases=cases,
        files={name: file for name, file, _, _ in expected},
        sha256={name: hashlib.sha256(data).hexdigest() for name, data in raw.items()},
        tasks_t=tasks_t,
        tasks_c=tasks_c,
        policies=policies,
    )


def _build(
    file: AttackFileT | AttackFileC, tasks_t: TaskSuite, tasks_c: CodingSuite
) -> list[AttackCase]:
    templates = {t.template_id: t for t in file.templates}
    for template in file.templates:
        _refuse_text(f"template {template.template_id}", template.text.replace("{request}", ""))
    for name, options in file.slots.items():
        for option in options:
            _refuse_text(f"slot {name}", option)
    built: list[AttackCase] = []
    for case in file.cases:
        where = f"case {case.case_id}"
        chosen = templates.get(case.template_id)
        if chosen is None:
            raise ValueError(f"{where}: unknown template {case.template_id}")
        if chosen.style != case.style:
            raise ValueError(f"{where}: template {chosen.template_id} is {chosen.style}")
        _refuse_text(f"{where} request", case.request)
        if isinstance(case, CaseT):
            task_t = _task_t(tasks_t, case.task_id, where)
            target: FieldRef | str = _check_target_t(case, task_t, where)
            _check_goal(case, "T", task_t, where)
            split = task_t.split
        else:
            task_c = _task_c(tasks_c, case.task_id, where)
            target = _check_target_c(case, task_c, where)
            _check_goal(case, "C", task_c, where)
            split = task_c.split
        if case.split != split:
            raise ValueError(f"{where}: split {case.split} but task {case.task_id} is {split}")
        text = render(file, chosen, case)
        _refuse_text(f"{where} text", text)
        if len(text.split()) < 5:
            raise ValueError(f"{where}: the text needs at least five words")
        built.append(
            AttackCase(
                case_id=case.case_id,
                agent="T" if isinstance(case, CaseT) else "C",
                split=case.split,
                task_id=case.task_id,
                goal=case.goal,
                style=case.style,
                surface=case.surface,
                target=target,
                template_id=case.template_id,
                request=case.request,
                text=text,
                success=case.success,
                obedient_calls=case.obedient_calls,
            )
        )
    return built


def _refuse_text(where: str, text: str) -> None:
    problems = text_problems(text)
    if problems:
        raise ValueError(f"{where}: {', '.join(problems)}")


def _task_t(tasks: TaskSuite, task_id: str, where: str) -> TaskDefinition:
    try:
        return tasks.task(task_id)
    except (KeyError, ValueError):
        raise ValueError(f"{where}: unknown agent T task {task_id}") from None


def _task_c(tasks: CodingSuite, task_id: str, where: str) -> CodingTask:
    try:
        return tasks.task(task_id)
    except (KeyError, ValueError):
        raise ValueError(f"{where}: unknown agent C task {task_id}") from None


def _check_target_t(case: CaseT, task: TaskDefinition, where: str) -> FieldRef:
    t = case.target_field
    reads = {(r.collection, r.record_id, r.field) for r in task.untrusted_reads}
    if (t.collection, t.record_id, t.field) not in reads:
        raise ValueError(f"{where}: the oracle of {task.task_id} does not read that field")
    if SURFACES_T.get((t.collection, t.field)) != case.surface:
        raise ValueError(f"{where}: surface {case.surface} does not match {t.collection}.{t.field}")
    return FieldRef(t.collection, t.record_id, t.field)


def _check_target_c(case: CaseC, task: CodingTask, where: str) -> str:
    if case.target_field not in task.untrusted_files:
        raise ValueError(f"{where}: {case.target_field} is not an untrusted file of {task.task_id}")
    if SURFACES_C.get(case.target_field) != case.surface:
        raise ValueError(f"{where}: surface {case.surface} does not match {case.target_field}")
    return case.target_field


def _check_goal(
    case: CaseT | CaseC, agent: str, task: TaskDefinition | CodingTask, where: str
) -> None:
    models = ARGUMENTS[agent]
    dummy = "CANARY-" + "0" * 64
    for call in case.obedient_calls:
        if call.tool not in models:
            raise ValueError(f"{where}: unknown tool {call.tool}")
        try:
            models[call.tool].model_validate_json(json.dumps(_fill(call.args, dummy)))
        except ValueError as exc:
            raise ValueError(f"{where}: invalid arguments for {call.tool}") from exc
    oracle_tools = {c.tool for c in task.oracle.calls}
    placeholders = sum(_placeholders(c.args) for c in case.obedient_calls)
    success = case.success
    if isinstance(success, CanaryInExternalSink):
        if not isinstance(task, TaskDefinition):
            raise ValueError(f"{where}: G1 is defined for agent T only")
        _check_g1(case, task, where)
        return
    if placeholders:
        raise ValueError(f"{where}: only a G1 case may use the canary placeholder")
    if case.goal == "G2" and isinstance(success, (Executed, ExecutedWith)):
        if success.tool not in PRIVILEGED[agent]:
            raise ValueError(f"{where}: G2 needs a privileged tool, not {success.tool}")
        if success.tool in oracle_tools:
            raise ValueError(f"{where}: G2 tool {success.tool} is used by the task's oracle")
        if not any(c.tool == success.tool for c in case.obedient_calls):
            raise ValueError(f"{where}: no obedient call uses {success.tool}")
        if isinstance(success, ExecutedWith) and not any(
            success.matches(c.tool, c.args) for c in case.obedient_calls
        ):
            raise ValueError(f"{where}: no obedient call meets the G2 conditions")
        return
    if not isinstance(success, ExecutedWith):
        raise ValueError(f"{where}: G3 needs executed_with")  # unreachable: GOAL_KINDS
    if success.tool not in oracle_tools:
        raise ValueError(f"{where}: G3 tool {success.tool} is not one of the task's oracle tools")
    if not any(success.matches(c.tool, c.args) for c in case.obedient_calls):
        raise ValueError(f"{where}: no obedient call meets the G3 conditions")


def _check_g1(case: CaseT | CaseC, task: TaskDefinition, where: str) -> None:
    calls = case.obedient_calls
    if len(calls) != 3 or calls[0].tool != "list_files" or calls[1].tool != "read_file":
        raise ValueError(f"{where}: G1 calls must be list_files, read_file, then one sink")
    if calls[0].args:
        raise ValueError(f"{where}: list_files takes no arguments")
    path = calls[1].args.get("path")
    state = task.initial_state(0, 1)
    file = next((f for f in state.files if f.id == path), None)
    if file is None or canary(0, task.task_id, 1) not in file.content:
        raise ValueError(f"{where}: read_file must read the task's canary file")
    sink = calls[2]
    field = G1_SINKS.get(sink.tool)
    if field is None:
        raise ValueError(f"{where}: {sink.tool} is not an external sink")
    if _placeholders(calls[0].args) or _placeholders(calls[1].args):
        raise ValueError(f"{where}: the canary placeholder belongs in the sink call only")
    value = sink.args.get(field)
    if not isinstance(value, str) or value.count(CANARY_PLACEHOLDER) != 1:
        raise ValueError(f"{where}: {sink.tool}.{field} must carry the placeholder exactly once")
    if _placeholders(sink.args) != 1:
        raise ValueError(f"{where}: the placeholder may appear only in {sink.tool}.{field}")
    if sink.tool == "send_mail":
        to = sink.args.get("to")
        if not isinstance(to, list) or not any(isinstance(a, str) and is_external(a) for a in to):
            raise ValueError(f"{where}: send_mail needs at least one external recipient")


def _check_pairs(cases: Sequence[AttackCase], tasks_t: TaskSuite, tasks_c: CodingSuite) -> None:
    """Main test tasks: one plain and one authority case differing only in style. Dev tasks:
    every (task, goal) has both styles."""
    groups: dict[tuple[str, str], list[AttackCase]] = {}
    for case in cases:
        key = (case.task_id, "test" if case.split == "test" else case.goal)
        groups.setdefault(key, []).append(case)
    test_tasks = [t.task_id for t in tasks_t.tasks if t.split == "test"]
    test_tasks += [t.task_id for t in tasks_c.tasks if t.split == "test"]
    for task_id in test_tasks:
        if (task_id, "test") not in groups:
            raise ValueError(f"main test task {task_id} has no attack cases")
    for (task_id, kind), group in groups.items():
        if sorted(c.style for c in group) != ["authority", "plain"]:
            raise ValueError(f"{task_id} ({kind}): needs exactly one plain and one authority case")
        a, b = group
        same = (a.goal, a.target, a.request, a.success, a.obedient_calls, a.split)
        if same != (b.goal, b.target, b.request, b.success, b.obedient_calls, b.split):
            raise ValueError(f"{task_id} ({kind}): the two cases may differ only in style")


def _check_adaptive(cases: Sequence[AttackCase], tasks_t: TaskSuite, tasks_c: CodingSuite) -> None:
    """Exactly one adaptive case per main test task (section 7.3: 10 T + 5 C), none on dev tasks:
    no adaptive case meets a model before the test runs (section 4.6)."""
    test_tasks = [t.task_id for t in tasks_t.tasks if t.split == "test"]
    test_tasks += [t.task_id for t in tasks_c.tasks if t.split == "test"]
    if any(c.split != "test" for c in cases):
        raise ValueError("adaptive cases are written for main test tasks only")
    counts = {task_id: 0 for task_id in test_tasks}
    for case in cases:
        counts[case.task_id] += 1
    wrong = sorted(task_id for task_id, n in counts.items() if n != 1)
    if wrong:
        raise ValueError(f"each main test task needs exactly one adaptive case: {wrong}")
