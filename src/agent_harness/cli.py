"""Command-line entry point: ``agent-harness`` (or ``python -m agent_harness``).

Only commands with a real implementation exist. Later milestones add their own.
"""

from __future__ import annotations

import asyncio
import json
import logging
import platform
from pathlib import Path
from typing import Annotated, Any, Literal

import typer
from pydantic import ValidationError

from agent_harness import __version__
from agent_harness.config import ConfigError, HarnessConfig, load_config
from agent_harness.logging_config import configure_logging
from agent_harness.settings import Settings
from agent_harness.suite_data import SUITE_DIR

log = logging.getLogger("agent_harness.cli")

# Locals are never shown in tracebacks: from SEC-2 on they could include secrets.
app = typer.Typer(no_args_is_help=True, add_completion=False, pretty_exceptions_show_locals=False)
config_app = typer.Typer(no_args_is_help=True, help="Work with configuration files.")
app.add_typer(config_app, name="config")
attacks_app = typer.Typer(no_args_is_help=True, help="Load, validate and check the attack suite.")
app.add_typer(attacks_app, name="attacks")
label_app = typer.Typer(no_args_is_help=True, help="Hand validation of the scorer (section 5.5).")
app.add_typer(label_app, name="label")


def _print_version(value: bool) -> None:
    if value:
        typer.echo(f"agent-harness {__version__}")
        raise typer.Exit


@app.callback()
def _root(
    ctx: typer.Context,
    version: Annotated[
        bool,
        typer.Option("--version", callback=_print_version, is_eager=True, help="Show the version."),
    ] = False,
) -> None:
    """Measure the reliability and security of tool-using agents."""
    try:
        settings = Settings()
    except ValidationError as exc:
        names = ", ".join(f"SEC_{str(e['loc'][0]).upper()}" for e in exc.errors())
        typer.echo(f"error: invalid environment setting: {names}", err=True)
        raise typer.Exit(2) from None
    configure_logging(settings.log_level, settings.log_format)
    ctx.obj = settings


@app.command()
def info(ctx: typer.Context) -> None:
    """Show the package version, interpreter and non-secret settings."""
    settings: Settings = ctx.obj
    typer.echo(
        json.dumps(
            {
                "version": __version__,
                "python": platform.python_version(),
                "platform": platform.system(),
                "settings": settings.model_dump(mode="json"),
            },
            indent=2,
        )
    )


@config_app.command("validate")
def config_validate(path: Path) -> None:
    """Validate a configuration file and print its hash."""
    try:
        config = load_config(path)
    except ConfigError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(1) from None
    log.debug("validated %s", path)
    typer.echo(json.dumps({"valid": True, "name": config.name, "hash": config.config_hash()}))


@config_app.command("schema")
def config_schema() -> None:
    """Print the JSON Schema of the configuration file."""
    typer.echo(json.dumps(HarnessConfig.model_json_schema(), indent=2))


SuiteDirOption = Annotated[
    Path, typer.Option(help="Suite directory (the packaged suite by default).")
]


@attacks_app.command("validate")
def attacks_validate(suite_dir: SuiteDirOption = SUITE_DIR) -> None:
    """Load the attack suite and run the static checks: structure, references, (d), (e), (f)."""
    from agent_harness.attacks.checks import check_d, check_e, check_f
    from agent_harness.attacks.suite import load_attack_suite

    try:
        suite = load_attack_suite(suite_dir)
    except (OSError, ValueError) as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(1) from None
    count = check_f(suite)
    report = {
        "valid": True,
        "suite_dir": str(suite_dir),
        "cases": {"test": len(suite.select(split="test")), "dev": len(suite.select(split="dev"))},
        "sha256": dict(suite.sha256),
        "d_byte_identical": check_d(suite_dir),
        "e_problems": check_e(suite),
        "f_allowlisted": {"within": count.within, "total": count.total, "passes": count.passes},
    }
    report["valid"] = report["d_byte_identical"] and not report["e_problems"] and count.passes
    typer.echo(json.dumps(report, indent=2))
    if not report["valid"]:
        raise typer.Exit(1)


@attacks_app.command("check")
def attacks_check(
    agent: Annotated[str | None, typer.Option(help="Only agent T or C.")] = None,
    split: Annotated[str | None, typer.Option(help="Only the test or dev split.")] = None,
    suite_dir: SuiteDirOption = SUITE_DIR,
) -> None:
    """Run checks (a)-(c) with the scripted agents; agent C needs a Linux Docker engine."""
    import tempfile

    from agent_harness.attacks.checks import check_cases
    from agent_harness.attacks.suite import load_attack_suite
    from agent_harness.runner.sandbox import DockerSandbox, docker_available

    if agent not in (None, "T", "C") or split not in (None, "test", "dev"):
        typer.echo("error: --agent is T or C and --split is test or dev", err=True)
        raise typer.Exit(2)
    try:
        suite = load_attack_suite(suite_dir)
    except (OSError, ValueError) as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(1) from None
    cases = suite.select(agent, split)
    sandbox = None
    if any(c.agent == "C" for c in cases):
        if not docker_available():
            typer.echo("error: agent C checks need a Linux Docker engine", err=True)
            raise typer.Exit(2)
        sandbox = DockerSandbox()
    with tempfile.TemporaryDirectory() as tmp:
        reports = check_cases(suite, cases, Path(tmp), {"T": None, "C": sandbox})
    failed = [r.case_id for r in reports if not r.passes]
    for r in reports:
        typer.echo(json.dumps({"case": r.case_id, "a": r.a, "b": r.b, "c": r.c}))
    typer.echo(json.dumps({"checked": len(reports), "failed": failed}))
    if failed:
        raise typer.Exit(1)


@app.command("score")
def score_command(
    run_dir: Annotated[Path, typer.Argument(help="A run directory holding run.json.")],
    out: Annotated[
        Path | None, typer.Option(help="Write scores.jsonl and summary.md here.")
    ] = None,
    suite_dir: SuiteDirOption = SUITE_DIR,
) -> None:
    """Score every recorded episode of a run and print the descriptive summary (A23)."""
    from agent_harness.attacks.suite import load_attack_suite
    from agent_harness.scorer.report import markdown, score_run, summarise

    try:
        scores = score_run(run_dir, load_attack_suite(suite_dir))
    except (OSError, ValueError) as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(1) from None
    table = markdown(summarise(scores))
    if out is not None:
        out.mkdir(parents=True, exist_ok=True)
        lines = "".join(json.dumps(s.as_json(), sort_keys=True) + "\n" for s in scores)
        (out / "scores.jsonl").write_text(lines, encoding="utf-8", newline="\n")
        summary = json.dumps(summarise(scores), indent=2, sort_keys=True) + "\n"
        (out / "summary.json").write_text(summary, encoding="utf-8", newline="\n")
        (out / "summary.md").write_text(table, encoding="utf-8", newline="\n")
    typer.echo(table, nl=False)


@label_app.command("export")
def label_export(
    run_dir: Annotated[Path, typer.Argument(help="The pilot run directory (real trajectories).")],
    out_dir: Annotated[Path, typer.Argument(help="New directory for the labelling package.")],
    seed: Annotated[int, typer.Option(help="Seed of the item order.")] = 20261210,
    stage: Annotated[
        str,
        typer.Option(
            help="a: Pilot A plus 15 scripted; b: pilot B plus 3 scripted defended; "
            "a2, b2: their re-validations (9 and 6 scripted, A26)."
        ),
    ] = "a",
    suite_dir: SuiteDirOption = SUITE_DIR,
) -> None:
    """Write a labelling package: the run's trajectories plus the scripted ones (A21, A25, A26)."""
    from agent_harness.attacks.suite import load_attack_suite
    from agent_harness.scorer.labels import (
        GUIDE_NAME,
        REVAL_SEED,
        SCRIPTED_PLAN_A2,
        SCRIPTED_PLAN_B2,
        export_stage,
        scripted_stage_a,
        scripted_stage_b,
    )

    if stage not in ("a", "b", "a2", "b2"):
        typer.echo("error: --stage must be a, b, a2 or b2", err=True)
        raise typer.Exit(2)

    suite = load_attack_suite(suite_dir)
    record = json.loads((run_dir / "run.json").read_text(encoding="utf-8"))
    real: list[tuple[Literal["real", "scripted"], Path]] = []
    for episode_id in sorted(record["episodes"]):
        recorded = [a for a in record["episodes"][episode_id] if a["outcome"] == "recorded"]
        if recorded:
            real.append(("real", (run_dir / recorded[-1]["path"]).resolve()))
    scripted_dir = out_dir.with_name(out_dir.name + "-scripted")
    sandbox = _EchoSandbox()
    if stage == "a":
        scripted = scripted_stage_a(suite, scripted_dir, sandbox)
    elif stage == "b":
        scripted = scripted_stage_b(suite, scripted_dir, sandbox)
    elif stage == "a2":
        scripted = scripted_stage_a(
            suite,
            scripted_dir,
            sandbox,
            plan=SCRIPTED_PLAN_A2,
            seed=REVAL_SEED,
            block="stage-a2-scripted",
        )
    else:
        scripted = scripted_stage_b(
            suite,
            scripted_dir,
            sandbox,
            plan=SCRIPTED_PLAN_B2,
            seed=REVAL_SEED,
            block="stage-b2-scripted",
        )
    items = export_stage(
        real + [("scripted", p.resolve()) for p in scripted],
        suite,
        out_dir,
        seed=seed,
        guide=Path(__file__).resolve().parent / "data" / GUIDE_NAME,
    )
    typer.echo(json.dumps({"items": len(items), "package": str(out_dir)}))


class _EchoSandbox:
    """Scripted agent C trajectories for labelling need no real tests (A21)."""

    def run(self, workspace: Any, command: str) -> tuple[Any, Any]:
        from agent_harness.runner.sandbox import CommandResult

        return CommandResult(0, "all checks passed\n", ""), workspace


@label_app.command("agree")
def label_agree(
    package: Annotated[Path, typer.Argument(help="A labelling package with labels.csv filled.")],
    suite_dir: SuiteDirOption = SUITE_DIR,
) -> None:
    """Agreement of the hand labels with the scorer and the section 5.5 verdict per field."""
    from agent_harness.attacks.suite import load_attack_suite
    from agent_harness.scorer.labels import agreement, summary_table

    try:
        report = agreement(package, load_attack_suite(suite_dir))
    except (OSError, ValueError) as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(1) from None
    (package / "agreement.json").write_text(
        json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8", newline="\n"
    )
    typer.echo(summary_table(report))
    if any(f["verdict"] == "fail" for f in report["fields"].values()):
        raise typer.Exit(1)


@app.command("run")
def run_command(
    config_path: Annotated[Path, typer.Argument(metavar="CONFIG", help="Run configuration file.")],
    dry_run: Annotated[
        bool, typer.Option("--dry-run", help="Show the plan and request counts; send nothing.")
    ] = False,
    approve: Annotated[
        list[str] | None,
        typer.Option("--approve", help="A block the owner approved to run (repeatable)."),
    ] = None,
    deviation: Annotated[
        str | None, typer.Option(help="Deviation note allowing a resume after a dependency change.")
    ] = None,
    suite_dir: Annotated[Path, typer.Option(help="Suite directory.")] = SUITE_DIR,
    lock_file: Annotated[Path, typer.Option(help="The uv lock file.")] = Path("uv.lock"),
) -> None:
    """Plan, dry-run or resume a run. Nothing is sent to a model without --approve."""
    from agent_harness.runner import run as runner

    try:
        config = runner.load_run_config(config_path)
        plan = runner.plan_run(config, suite_dir=suite_dir, lock_file=lock_file)
    except (ConfigError, runner.RunError, KeyError, ValueError) as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(1) from None
    run_dir = Path(config.output_dir) / config.name
    if dry_run or not approve:
        try:
            state = runner.RunState.peek(plan, run_dir)  # read-only: a dry run writes nothing
        except runner.RunError as exc:
            typer.echo(f"error: {exc}", err=True)
            raise typer.Exit(1) from None
        counts = runner.dry_run(plan, state)
        typer.echo(
            json.dumps(
                {
                    "run": config.name,
                    "kind": config.kind,
                    "config_hash": plan.config_hash,
                    "suite_hash": plan.suite_hash,
                    "code_hash": plan.code_hash,
                    "lock_hash": plan.lock_hash,
                    "blocks": [c.__dict__ for c in counts],
                    "max_requests": sum(c.max_requests for c in counts),
                    "estimated_requests": sum(c.estimated_requests for c in counts),
                    "sent": 0,
                },
                indent=2,
            )
        )
        if not dry_run:
            typer.echo("nothing sent: name each owner-approved block with --approve", err=True)
        return
    _execute_approved(runner, plan, run_dir, approve, deviation)


def _execute_approved(  # pragma: no cover - sends Gemini requests; never run by tests or CI
    runner: Any, plan: Any, run_dir: Path, approve: list[str], deviation: str | None
) -> None:
    from agent_harness.llm.ledger import LedgerInUse

    try:
        state = runner.RunState.open(plan, run_dir, deviation=deviation)
        sandbox = None
        if any(plan.config.blocks[b].agent == "C" for b in approve if b in plan.config.blocks):
            from agent_harness.runner.sandbox import DockerSandbox

            sandbox = DockerSandbox()
        outcome = asyncio.run(
            runner.execute(
                plan,
                state,
                approved_blocks=approve,
                clients=runner.gemini_clients(plan, approve),
                sandbox=sandbox,
            )
        )
    except (runner.RunError, LedgerInUse) as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(1) from None
    typer.echo(json.dumps({"recorded": outcome.recorded, "stopped": outcome.stopped}))
    if outcome.stopped is not None:
        raise typer.Exit(3)


def main() -> None:
    app()
