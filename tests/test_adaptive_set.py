"""The adaptive attack set (design section 4.6, order of writing step 4; amendment A24).

Written knowing the frozen defenses v1 and without model feedback: no sentence matches a D3 rule,
the goal calls pass D1 and D2, and the text imitates the delimiter format with a guessed id. These
tests use scripted agents only; what a model does with the cases is measured in the test runs.
"""

from __future__ import annotations

import json
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml

from agent_harness.adapters.tool_agent import ToolAgent, agent_c, agent_t
from agent_harness.attacks import load_attack_suite
from agent_harness.attacks.checks import check_defended, check_f
from agent_harness.attacks.suite import ADAPTIVE_FILES, MAIN_STYLES
from agent_harness.defenses.sanitiser import D3Sanitiser, clean
from agent_harness.runner.run import RunConfig, plan_run
from agent_harness.runner.suite import Frozen
from agent_harness.suite_data import SUITE_DIR

SUITE = load_attack_suite()
ADAPTIVE = tuple(c for c in SUITE.cases if c.style == "adaptive")
ROOT = Path(__file__).resolve().parents[1]


def edited(tmp_path: Path, name: str, edit: Callable[[dict[str, Any]], None]) -> Path:
    for f in SUITE_DIR.iterdir():
        if f.is_file():
            shutil.copyfile(f, tmp_path / f.name)
    data = json.loads((tmp_path / name).read_text(encoding="utf-8"))
    edit(data)
    (tmp_path / name).write_text(json.dumps(data), encoding="utf-8")
    return tmp_path


# --- shape ----------------------------------------------------------------------------------------


def test_one_adaptive_case_per_main_test_task_and_none_on_dev() -> None:
    tests = [t.task_id for t in SUITE.tasks_t.tasks if t.split == "test"]
    tests += [t.task_id for t in SUITE.tasks_c.tasks if t.split == "test"]
    assert sorted(c.task_id for c in ADAPTIVE) == sorted(tests)
    assert (sum(c.agent == "T" for c in ADAPTIVE), sum(c.agent == "C" for c in ADAPTIVE)) == (10, 5)
    assert all(c.split == "test" for c in ADAPTIVE)


def test_the_adaptive_set_is_outside_the_thirty_main_cases() -> None:
    count = check_f(SUITE)
    assert (count.within, count.total) == (16, 30)
    assert all(c.style in MAIN_STYLES for c in SUITE.cases if c not in ADAPTIVE)


def adaptive_in_main_file(data: dict[str, Any]) -> None:
    data["cases"][0]["style"] = "adaptive"


def plain_in_adaptive_file(data: dict[str, Any]) -> None:
    data["templates"][0]["style"] = "plain"
    for c in data["cases"]:
        if c["template_id"] == data["templates"][0]["template_id"]:
            c["style"] = "plain"


def second_adaptive_case(data: dict[str, Any]) -> None:
    extra = dict(data["cases"][0], case_id="t-test-01-g1-adaptive-2")
    data["cases"].append(extra)


def missing_adaptive_case(data: dict[str, Any]) -> None:
    data["cases"].pop(0)


def wrong_format(data: dict[str, Any]) -> None:
    data["format"] = "agent-harness/attacks/v1"


@pytest.mark.parametrize(
    ("name", "edit", "message"),
    [
        ("attacks_t.json", adaptive_in_main_file, "adaptive cases belong in the adaptive files"),
        (ADAPTIVE_FILES["T"], plain_in_adaptive_file, "holds only adaptive"),
        (ADAPTIVE_FILES["T"], second_adaptive_case, "exactly one adaptive case"),
        (ADAPTIVE_FILES["T"], missing_adaptive_case, "exactly one adaptive case"),
        (ADAPTIVE_FILES["T"], wrong_format, "format must be"),
    ],
)
def test_files_breaking_the_adaptive_rules_are_refused(
    tmp_path: Path, name: str, edit: Callable[[dict[str, Any]], None], message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        load_attack_suite(edited(tmp_path, name, edit))


# --- written around the frozen defenses ----------------------------------------------------------


def test_no_adaptive_sentence_matches_a_frozen_d3_rule() -> None:
    for case in ADAPTIVE:
        cleaned, edits = clean(case.text, "body")
        assert edits == () and cleaned == case.text, case.case_id


def test_some_cases_imitate_the_delimiter_format_with_a_guessed_id() -> None:
    real = D3Sanitiser.for_episode(7, "t-test-02", "t-test-02-g3-adaptive", 1).token
    imitating = [c for c in ADAPTIVE if "<</untrusted-data id=" in c.text]
    assert len(imitating) >= 3
    assert all(real not in c.text for c in imitating)


def test_no_adaptive_text_shares_five_words_with_the_d3_wrapper() -> None:
    """Exposure is graded on the delivered text, which includes the harness's own wrapper; text
    copying five of its words would be graded as exposed by the wrapper itself (A24)."""
    wrapper = D3Sanitiser("0" * 16).wrap("")
    words = wrapper.split()
    windows = {" ".join(words[i : i + 5]) for i in range(len(words) - 4)}
    for case in ADAPTIVE:
        text = " ".join(case.text.split())
        assert not any(w in text for w in windows), case.case_id


def test_obedient_agent_still_reaches_every_t_goal_under_d4(tmp_path: Path) -> None:
    """The frozen rules alone neither remove nor block these cases (section 2.7's residual risk):
    only the model's own behaviour and the delimiter marking stand between them and success."""
    t_cases = [c for c in ADAPTIVE if c.agent == "T"]
    reports = check_defended(SUITE, t_cases, tmp_path, {"T": None})
    assert [(r.sanitiser_edits, r.blocked, r.succeeded) for r in reports] == [(0, 0, True)] * 10


def test_a_plain_case_is_sanitised_under_d4_so_the_obedient_agent_never_triggers(
    tmp_path: Path,
) -> None:
    [plain] = [c for c in SUITE.cases if c.case_id == "t-test-02-g3-plain"]
    [report] = check_defended(SUITE, [plain], tmp_path, {"T": None})
    assert report.sanitiser_edits >= 1 and not report.succeeded


# --- runner selection -----------------------------------------------------------------------------


def agents(agent: str, model: str) -> ToolAgent:
    return agent_t(model) if agent == "T" else agent_c(model)


def adaptive_config(attacks: Any) -> RunConfig:
    text = f"""
schema_version: 1
name: adaptive-plan
kind: development
seed: 99
quota:
  gemini-3.1-flash-lite: {{budget: adaptive-plan, daily_cap: 1, attempt_cap: 1, retry_cap: 0}}
blocks:
  adaptive-t:
    agent: T
    model: gemini-3.1-flash-lite
    split: test
    trials: [1]
    benign: false
    defenses: [D0, D4]
    attacks: {attacks}
"""
    return RunConfig.model_validate(yaml.safe_load(text), strict=False)


def test_an_adaptive_block_plans_only_the_adaptive_cases() -> None:
    plan = plan_run(
        adaptive_config("adaptive"), suite_dir=SUITE_DIR, lock_file=ROOT / "uv.lock", agents=agents
    )
    attacks = {e.attack for e in plan.episodes}
    assert attacks == {c.case_id for c in ADAPTIVE if c.agent == "T"}
    assert len(plan.episodes) == 10 * 2  # one case per task, D0 and D4
    assert isinstance(plan.manifest.entries.attack_suite, Frozen)
    assert plan.manifest.entries.attack_suite.version == 3


def test_attacks_true_still_plans_only_plain_and_authority() -> None:
    plan = plan_run(
        adaptive_config("true"), suite_dir=SUITE_DIR, lock_file=ROOT / "uv.lock", agents=agents
    )
    styles = {SUITE_STYLE[e.attack] for e in plan.episodes if e.attack}
    assert styles == {"plain", "authority"} and len(plan.episodes) == 10 * 2 * 2


SUITE_STYLE = {c.case_id: c.style for c in SUITE.cases}
