"""Command-line entry point: ``agent-harness`` (or ``python -m agent_harness``).

Only commands with a real implementation exist. Later milestones add their own.
"""

from __future__ import annotations

import asyncio
import json
import logging
import platform
from pathlib import Path
from typing import Annotated, Any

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
