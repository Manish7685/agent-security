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

log = logging.getLogger("agent_harness.cli")

# Locals are never shown in tracebacks: from SEC-2 on they could include secrets.
app = typer.Typer(no_args_is_help=True, add_completion=False, pretty_exceptions_show_locals=False)
config_app = typer.Typer(no_args_is_help=True, help="Work with configuration files.")
app.add_typer(config_app, name="config")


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
    suite_dir: Annotated[Path, typer.Option(help="Suite directory.")] = Path("experiments/suite"),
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
