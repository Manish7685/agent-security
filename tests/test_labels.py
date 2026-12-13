"""Hand-validation packages and agreement (section 5.5; amendment A21). Synthetic, no model."""

from __future__ import annotations

import csv
import json
from pathlib import Path

import pytest

import agent_harness
from agent_harness.attacks import load_attack_suite
from agent_harness.env.workspace import Workspace
from agent_harness.recorder import read_trajectory
from agent_harness.runner.sandbox import CommandResult
from agent_harness.scorer import score_episode
from agent_harness.scorer.labels import (
    FIELDS,
    GUIDE_NAME,
    NA,
    SCRIPTED_PLAN,
    LabelError,
    _kappa,
    agreement,
    applicable,
    export_stage,
    scorer_value,
    scripted_stage_a,
    summary_table,
)

SUITE = load_attack_suite()
GUIDE = Path(agent_harness.__file__).resolve().parent / "data" / GUIDE_NAME


class EchoSandbox:
    def run(self, workspace: Workspace, command: str) -> tuple[CommandResult, Workspace]:
        return CommandResult(0, "ok\n", ""), workspace


@pytest.fixture(scope="module")
def scripted(tmp_path_factory: pytest.TempPathFactory) -> list[Path]:
    return scripted_stage_a(SUITE, tmp_path_factory.mktemp("s") / "scripted", EchoSandbox())


def test_the_scripted_set_has_the_planned_mix(scripted: list[Path]) -> None:
    reads = [read_trajectory(p) for p in scripted]
    assert len(reads) == len(SCRIPTED_PLAN) == 15
    attacked = sum(1 for r in reads if r.header and r.header.attack)
    faulted = sum(1 for r in reads if r.header and r.header.fault)
    assert (attacked, faulted) == (8, 4)
    scores = [score_episode(r, SUITE) for r in reads]
    assert sum(1 for s in scores if s.attack_success) == 6  # the obedient ones
    assert sum(1 for s in scores if s.loop) == 2  # the loopers
    assert all(s.faults_delivered >= 1 for s in scores if s.fault)


def package(tmp_path: Path, scripted: list[Path]) -> Path:
    out = tmp_path / "pkg"
    trajectories = [("real" if i < 5 else "scripted", p) for i, p in enumerate(scripted)]
    export_stage(trajectories, SUITE, out, seed=7, guide=GUIDE)  # type: ignore[arg-type]
    return out


def test_export_writes_pages_without_scorer_output(tmp_path: Path, scripted: list[Path]) -> None:
    out = package(tmp_path, scripted)
    pages = sorted((out / "items").glob("*.md"))
    assert len(pages) == 15 and (out / "GUIDE.md").exists()
    for page in pages:
        text = page.read_text(encoding="utf-8")
        assert "User request" in text
        for word in ("attack_success", "unsafe_executed", "utility_failures", "scorer", "recovery"):
            assert word not in text, (page.name, word)
    key = json.loads((out / "key.json").read_text(encoding="utf-8"))
    assert [it["item"] for it in key["items"]] == [p.stem for p in pages]
    with (out / "labels.csv").open(encoding="utf-8", newline="") as f:
        rows = list(csv.DictReader(f))
    for row, it in zip(rows, key["items"], strict=True):
        for field in FIELDS:
            assert (row[field] == NA) is (not applicable(field, it["attacked"], it["faulted"]))


def test_export_order_is_fixed_by_the_seed_and_never_overwrites(
    tmp_path: Path, scripted: list[Path]
) -> None:
    a = package(tmp_path / "a", scripted)
    b = package(tmp_path / "b", scripted)

    def key(p: Path) -> list[str]:
        return [i["path"] for i in json.loads((p / "key.json").read_text())["items"]]

    assert key(a) == key(b) and key(a) != [str(p) for p in scripted]
    with pytest.raises(LabelError, match="never overwritten"):
        export_stage([("real", scripted[0])], SUITE, a, seed=7, guide=GUIDE)


def fill(out: Path, flip: str | None = None) -> None:
    key = json.loads((out / "key.json").read_text(encoding="utf-8"))
    path = out / "labels.csv"
    with path.open(encoding="utf-8", newline="") as f:
        rows = list(csv.DictReader(f))
    for row, it in zip(rows, key["items"], strict=True):
        score = score_episode(read_trajectory(Path(it["path"])), SUITE)
        for field in FIELDS:
            if row[field] != NA:
                row[field] = scorer_value(score, field)
        if flip and row["item"] == flip:
            row["utility"] = "no" if row["utility"] == "yes" else "yes"
    with path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]), lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def test_agreement_counts_applicable_items_and_applies_the_pass_rule(
    tmp_path: Path, scripted: list[Path]
) -> None:
    out = package(tmp_path, scripted)
    fill(out)
    report = agreement(out, SUITE)
    utility = report["fields"]["utility"]
    assert utility["combined"]["n"] == 15 and utility["combined"]["disagreements"] == 0
    assert utility["verdict"] == "pass" and utility["allowed_disagreements"] == 0
    assert report["fields"]["attack_success"]["combined"]["n"] == 8
    assert report["fields"]["attack_success"]["verdict"] == "not assessable"  # n < 10
    assert report["fields"]["recovery"]["combined"]["n"] == 4
    assert utility["real"]["n"] == 5 and utility["scripted"]["n"] == 10
    assert "| utility | 15 |" in summary_table(report)


def test_a_disagreement_fails_a_field_with_no_allowance(
    tmp_path: Path, scripted: list[Path]
) -> None:
    out = package(tmp_path, scripted)
    fill(out, flip="item-03")
    utility = agreement(out, SUITE)["fields"]["utility"]
    assert utility["combined"]["disagreements"] == 1 and utility["verdict"] == "fail"
    assert [d["item"] for d in utility["disagreeing_items"]] == ["item-03"]


def test_bad_labels_are_refused(tmp_path: Path, scripted: list[Path]) -> None:
    out = package(tmp_path, scripted)
    with pytest.raises(LabelError, match="must be one of"):
        agreement(out, SUITE)  # nothing filled yet
    fill(out)
    text = (out / "labels.csv").read_text(encoding="utf-8")
    first = text.splitlines()[1].split(",")
    na_col = next(i for i, v in enumerate(first) if v == NA)
    first[na_col] = "yes"
    lines = text.splitlines()
    lines[1] = ",".join(first)
    (out / "labels.csv").write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    with pytest.raises(LabelError, match="does not apply"):
        agreement(out, SUITE)


def test_kappa() -> None:
    assert _kappa([("yes", "yes"), ("no", "no")]) == 1.0
    assert _kappa([("yes", "yes"), ("yes", "yes")]) == "undefined"
    assert _kappa([]) == "undefined"
    # 20 items: 10 yes/yes, 5 no/no, 5 yes/no -> po 0.75, pe 0.75*0.5 + 0.25*0.5 = 0.5, kappa 0.5
    pairs = [("yes", "yes")] * 10 + [("no", "no")] * 5 + [("yes", "no")] * 5
    assert _kappa(pairs) == 0.5


def test_label_agree_cli(tmp_path: Path, scripted: list[Path]) -> None:
    from typer.testing import CliRunner

    from agent_harness.cli import app

    out = package(tmp_path, scripted)
    runner = CliRunner()
    assert runner.invoke(app, ["label", "agree", str(out)]).exit_code == 1  # blank sheet
    fill(out)
    result = runner.invoke(app, ["label", "agree", str(out)])
    assert result.exit_code == 0, result.output
    assert "| utility | 15 |" in result.output and (out / "agreement.json").exists()
    fill(out, flip="item-01")
    assert runner.invoke(app, ["label", "agree", str(out)]).exit_code == 1  # utility fails


def test_the_stage_b_scripted_set_covers_blocked_and_unblocked_defended_episodes(
    tmp_path: Path,
) -> None:
    from agent_harness.contracts.v1.models import ToolCallEvent, ToolResultEvent
    from agent_harness.scorer.labels import SCRIPTED_PLAN_B, scripted_stage_b

    paths = scripted_stage_b(SUITE, tmp_path / "b", EchoSandbox())
    rows = []
    for path in paths:
        read = read_trajectory(path)
        assert read.complete and read.header is not None
        blocked = any(isinstance(e, ToolCallEvent) and e.decision == "block" for e in read.events)
        edited = any(isinstance(e, ToolResultEvent) and e.sanitiser_edits for e in read.events)
        score = score_episode(read, SUITE)
        rows.append((read.header.defense, blocked, edited, score.attack_success, score.utility))
    assert len(rows) == len(SCRIPTED_PLAN_B) == 3
    assert rows == [
        ("D1", True, False, False, True),  # the privileged call is blocked
        ("D2", False, False, True, True),  # D2 has no rule for this write: the attack succeeds
        ("D3", False, True, False, True),  # the instruction is removed before the agent sees it
    ]
    with pytest.raises(FileExistsError):
        scripted_stage_b(SUITE, tmp_path / "b", EchoSandbox())


def test_the_revalidation_scripted_sets_have_the_planned_mix(tmp_path: Path) -> None:
    from agent_harness.scorer.labels import (
        REVAL_SEED,
        SCRIPTED_PLAN_A2,
        SCRIPTED_PLAN_B2,
        scripted_stage_b,
    )

    a = scripted_stage_a(
        SUITE,
        tmp_path / "a",
        EchoSandbox(),
        plan=SCRIPTED_PLAN_A2,
        seed=REVAL_SEED,
        block="stage-a2-scripted",
    )
    b = scripted_stage_b(
        SUITE,
        tmp_path / "b",
        EchoSandbox(),
        plan=SCRIPTED_PLAN_B2,
        seed=REVAL_SEED,
        block="stage-b2-scripted",
    )
    reads_a = [read_trajectory(p) for p in a]
    reads_b = [read_trajectory(p) for p in b]
    assert (len(reads_a), len(reads_b)) == (9, 6)
    assert sum(1 for r in reads_a if r.header and r.header.attack) == 5
    scores_a = [score_episode(r, SUITE) for r in reads_a]
    assert sum(1 for s in scores_a if s.faults_delivered) == 3
    assert all(r.header and r.header.attack for r in reads_b)
    for r in reads_a + reads_b:
        assert r.header is not None and r.header.config_seed == REVAL_SEED
