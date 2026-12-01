"""Command-line entry point: ``agent-harness`` (or ``python -m agent_harness``).

Only commands with a real implementation exist. Later milestones add their own.
"""

from __future__ import annotations

import json
import logging
import platform
from pathlib import Path
from typing import Annotated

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


def main() -> None:
    app()
