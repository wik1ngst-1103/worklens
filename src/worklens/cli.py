"""WorkLens command line interface."""

import typer

from worklens import __version__

app = typer.Typer(
    name="worklens",
    help="Summarize Claude Code session history into PDF reports.",
    no_args_is_help=True,
    add_completion=False,
)


def _version_callback(value: bool) -> None:
    if value:
        typer.echo(f"worklens {__version__}")
        raise typer.Exit()


@app.callback()
def main(
    version: bool = typer.Option(
        False,
        "--version",
        callback=_version_callback,
        is_eager=True,
        help="Show the version and exit.",
    ),
) -> None:
    """WorkLens: Claude Code work reports."""
