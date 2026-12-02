"""WorkLens command line interface (thin Typer layer over :mod:`worklens.commands`).

Exit codes: 0 ok, 1 user error (bad arguments/config), 2 runtime failure. ``run-due``
always exits 0 (scheduler contract) and reports failures in its output and the log.
"""

from __future__ import annotations

import json
import os
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from enum import StrEnum
from pathlib import Path
from typing import Annotated, Any

import typer
from rich.console import Console
from rich.table import Table

from worklens import __version__, commands
from worklens.commands import CliError
from worklens.config import Config, config_path, save_config
from worklens.report.i18n import fmt_hours

app = typer.Typer(
    name="worklens",
    help="Summarize Claude Code session history into PDF work reports. "
    "Not affiliated with Anthropic.",
    no_args_is_help=True,
    add_completion=False,
)
schedule_app = typer.Typer(help="Manage report schedules and the OS scheduler job.")
index_app = typer.Typer(help="Maintain the local index.")
config_app = typer.Typer(help="Show or change the configuration.")
notify_app = typer.Typer(help="Telegram notifications.")
app.add_typer(schedule_app, name="schedule")
app.add_typer(index_app, name="index")
app.add_typer(config_app, name="config")
app.add_typer(notify_app, name="notify")

out = Console(highlight=False)
err = commands.stderr


class LangOpt(StrEnum):
    vi = "vi"
    en = "en"


class SchedulePeriod(StrEnum):
    day = "day"
    week = "week"
    month = "month"
    year = "year"


PeriodOpt = Annotated[
    str | None,
    typer.Option(
        "--period",
        help="today|yesterday|this-week|last-week|this-month|last-month|this-year|last-year",
    ),
]
FromOpt = Annotated[str | None, typer.Option("--from", help="Start date YYYY-MM-DD.")]
ToOpt = Annotated[str | None, typer.Option("--to", help="End date YYYY-MM-DD (inclusive).")]
JsonOpt = Annotated[bool, typer.Option("--json", help="Machine-readable JSON output.")]


@contextmanager
def guard() -> Iterator[None]:
    try:
        yield
    except CliError as e:
        err.print(f"[red]Error:[/red] {e}", markup=True, highlight=False)
        raise typer.Exit(e.code) from None


def emit_json(obj: Any) -> None:
    typer.echo(json.dumps(obj, ensure_ascii=False, indent=2))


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


# --- init ----------------------------------------------------------------------------------


@app.command()
def init(
    yes: Annotated[bool, typer.Option("--yes", "-y", help="Accept defaults; no prompts.")] = False,
    telegram_token: Annotated[
        str | None, typer.Option("--telegram-token", help="Telegram bot token.")
    ] = None,
    chat_id: Annotated[str | None, typer.Option("--chat-id", help="Telegram chat id.")] = None,
    lang: Annotated[LangOpt | None, typer.Option("--lang", help="Report language.")] = None,
    author: Annotated[str | None, typer.Option("--author", help="Author name.")] = None,
    no_install: Annotated[
        bool, typer.Option("--no-install", help="Do not install the OS scheduler job.")
    ] = False,
    no_backfill: Annotated[
        bool, typer.Option("--no-backfill", help="Do not index transcripts now.")
    ] = False,
) -> None:
    """Interactive setup: transcripts, language, Telegram, LLM, schedule, OS job."""
    from worklens.wizard import InitOptions, run_init

    with guard():
        opts = InitOptions(
            yes=yes,
            telegram_token=telegram_token,
            chat_id=chat_id,
            lang=None if lang is None else lang.value,
            author=author,
            install=not no_install,
            backfill=not no_backfill,
        )
        run_init(opts, out)


# --- projects / report / search ------------------------------------------------------------


@app.command()
def projects(
    period: PeriodOpt = None, from_: FromOpt = None, to: ToOpt = None, as_json: JsonOpt = False
) -> None:
    """List projects with session count and active hours (default: all time)."""
    with guard():
        cfg = commands.load()
        conn = commands.open_store()
        commands.refresh(conn, cfg)
        p = commands.resolve_period(cfg, period, from_, to, default=None)
        p = p or commands.all_time(conn, cfg)
        stats = [] if p is None else commands.project_stats(conn, cfg, p)
        if as_json:
            emit_json(
                [
                    {
                        "name": s.name,
                        "sessions": s.sessions,
                        "hours": round(s.hours, 2),
                        "last_active": s.last_active.isoformat(),
                    }
                    for s in stats
                ]
            )
            return
        lang = cfg.report.language
        if not stats:
            out.print(commands.EMPTY_MSG[lang].format(label=p.label(lang) if p else "—"))
            return
        table = Table(title=p.label(lang) if p else None)
        table.add_column("Project")
        table.add_column("Sessions", justify="right")
        table.add_column("Hours", justify="right")
        for s in stats:
            table.add_row(s.name, str(s.sessions), fmt_hours(s.hours, lang))
        out.print(table)


@app.command()
def report(
    project: Annotated[
        list[str] | None,
        typer.Option("--project", "-p", help="Project name/id/glob (repeatable)."),
    ] = None,
    period: PeriodOpt = None,
    from_: FromOpt = None,
    to: ToOpt = None,
    send: Annotated[bool, typer.Option("--send", help="Send the PDF via Telegram.")] = False,
    lang: Annotated[LangOpt | None, typer.Option("--lang", help="Report language.")] = None,
    no_llm: Annotated[
        bool, typer.Option("--no-llm", help="Only times, session titles and commits.")
    ] = False,
    out_path: Annotated[Path | None, typer.Option("--out", help="Output PDF path.")] = None,
    as_json: JsonOpt = False,
) -> None:
    """Create a PDF report (no arguments on a terminal: interactive menu)."""
    with guard():
        cfg = commands.load()
        conn = commands.open_store()
        commands.refresh(conn, cfg)
        wanted = list(project or [])
        if not (wanted or period or from_ or to) and commands.is_tty() and not as_json:
            ids, names, p = commands.interactive_selection(conn, cfg)
        else:
            ids, names = commands.select_projects(conn, wanted)
            resolved = commands.resolve_period(cfg, period, from_, to)
            assert resolved is not None  # a default period is always applied
            p = resolved
        outcome = commands.make_report(
            conn,
            cfg,
            p,
            ids,
            names,
            lang=None if lang is None else lang.value,
            llm=not no_llm,
            out=out_path,
        )
        if outcome.path is not None and send:
            try:
                commands.send_report(conn, cfg, outcome)
            except CliError:
                if as_json:
                    emit_json(outcome.as_json())
                raise
        if as_json:
            emit_json(outcome.as_json())
            return
        lg = outcome.lang
        if outcome.path is None:
            out.print(commands.EMPTY_MSG[lg].format(label=p.label(lg)))
            return
        d = outcome.data
        assert d is not None
        out.print(f"PDF: {outcome.path}", markup=False)
        out.print(
            f"{d.totals.projects} project(s) · {d.totals.sessions} session(s) · "
            f"{fmt_hours(d.totals.hours, lg)}"
        )
        if outcome.sent:
            out.print("Sent via Telegram.")


@app.command("search")
def search_cmd(
    query: Annotated[str, typer.Argument(help="Search text (diacritics optional).")],
    project: Annotated[str | None, typer.Option("--project", help="Project name or id.")] = None,
    type_: Annotated[
        str | None,
        typer.Option("--type", help=f"Item type: {', '.join(commands.ITEM_TYPES)}."),
    ] = None,
    from_: FromOpt = None,
    to: ToOpt = None,
    limit: Annotated[int, typer.Option("--limit", min=1, max=500)] = 20,
    as_json: JsonOpt = False,
) -> None:
    """Search summarized work items (features, bug fixes, research, ...)."""
    with guard():
        cfg = commands.load()
        conn = commands.open_store()
        commands.refresh(conn, cfg)
        hits = commands.run_search(
            conn, cfg, query, project=project, type_=type_, from_=from_, to=to, limit=limit
        )
        if as_json:
            emit_json(hits)
            return
        if not hits:
            out.print("No results. (Items exist only for periods that have been reported.)")
            return
        table = Table()
        for col in ("Period", "Project", "Type", "Title / snippet"):
            table.add_column(col)
        for h in hits:
            text = h["title"] if h["snippet"] == h["title"] else f"{h['title']}\n{h['snippet']}"
            table.add_row(f"{h['from']}..{h['to']}", h["project"], h["type"], text)
        out.print(table)


# --- index ---------------------------------------------------------------------------------


@index_app.command("backfill")
def index_backfill() -> None:
    """Index every transcript now (with a progress bar)."""
    with guard():
        cfg = commands.load()
        conn = commands.open_store()
        stats = commands.refresh(conn, cfg)
        out.print(
            f"Indexed {stats.files} changed file(s), {stats.new_events} new event(s), "
            f"{stats.bad_lines} malformed line(s) skipped."
        )


@index_app.command("rebuild")
def index_rebuild(from_: FromOpt = None, to: ToOpt = None) -> None:
    """Re-run weekly project digests in a date range (uses the LLM; cached where unchanged)."""
    with guard():
        cfg = commands.load()
        conn = commands.open_store()
        commands.refresh(conn, cfg)
        n = commands.rebuild_digests(conn, cfg, from_, to)
        out.print(f"Rebuilt {n} project digest(s).")


# --- schedule ------------------------------------------------------------------------------


@schedule_app.command("install")
def schedule_install() -> None:
    """Install the hourly OS job that runs `worklens run-due` (no root needed)."""
    with guard():
        out.print(commands.install_scheduler(), markup=False)


@schedule_app.command("uninstall")
def schedule_uninstall() -> None:
    """Remove the OS scheduler job."""
    with guard():
        out.print(commands.uninstall_scheduler(), markup=False)


@schedule_app.command("status")
def schedule_status(as_json: JsonOpt = False) -> None:
    """OS job status, each schedule's last report and next due time."""
    with guard():
        cfg = commands.load()
        conn = commands.open_store()
        data = commands.schedule_status(conn, cfg)
        if as_json:
            emit_json(data)
            return
        out.print(f"[bold]{data['installer']}[/bold]")
        out.print(data["status"] or "(no output)", markup=False)
        table = Table()
        for col in ("Schedule", "Enabled", "Last report", "Next due"):
            table.add_column(col)
        for s in data["schedules"]:
            last = s["last_report"]
            table.add_row(
                s["name"],
                "yes" if s["enabled"] else "no",
                "—" if last is None else f"{last['from']}..{last['to']} {last['status']}",
                s["next_due"] or "—",
            )
        out.print(table)


@schedule_app.command("list")
def schedule_list(as_json: JsonOpt = False) -> None:
    """List configured schedules."""
    with guard():
        cfg = commands.load()
        rows = [commands.schedule_json(s) for s in cfg.schedules]
        if as_json:
            emit_json(rows)
            return
        table = Table()
        for col in ("Name", "Period", "When", "Projects", "Enabled"):
            table.add_column(col)
        for s in rows:
            when = s["weekday"] or (f"day {s['day']}" if s["day"] else "")
            if s["period"] == "year" and s["month"]:
                when = f"{when}/{s['month']}"
            table.add_row(
                s["name"],
                s["period"],
                f"{when} {s['at']}".strip(),
                ", ".join(s["projects"]) or "all",
                "yes" if s["enabled"] else "no",
            )
        out.print(table)


@schedule_app.command("add")
def schedule_add(
    name: str,
    period: Annotated[SchedulePeriod, typer.Option("--period", help="day|week|month|year")],
    at: Annotated[str, typer.Option("--at", help="Local time HH:MM.")] = "08:30",
    weekday: Annotated[str | None, typer.Option("--weekday", help="mon..sun (week).")] = None,
    day: Annotated[int | None, typer.Option("--day", help="Day of month (month/year).")] = None,
    month: Annotated[int | None, typer.Option("--month", help="Month (year).")] = None,
    project: Annotated[
        list[str] | None, typer.Option("--project", "-p", help="Limit to project (repeatable).")
    ] = None,
) -> None:
    """Add a schedule (catch-up starts now)."""
    with guard():
        cfg = commands.load()
        s = commands.add_schedule(
            cfg, name, period.value, at, weekday, day, month, list(project or [])
        )
        save_config(cfg)
        out.print(f"Added schedule {s.name!r}.", markup=False)


def _toggle(name: str, enabled: bool | None) -> None:
    with guard():
        cfg = commands.load()
        s = commands.find_schedule(cfg, name)
        if enabled is None:
            cfg.schedules.remove(s)
            msg = f"Removed schedule {name!r}."
        else:
            s.enabled = enabled
            msg = f"Schedule {name!r} {'enabled' if enabled else 'disabled'}."
        save_config(cfg)
        out.print(msg, markup=False)


@schedule_app.command("remove")
def schedule_remove(name: str) -> None:
    """Remove a schedule."""
    _toggle(name, None)


@schedule_app.command("enable")
def schedule_enable(name: str) -> None:
    """Enable a schedule."""
    _toggle(name, True)


@schedule_app.command("disable")
def schedule_disable(name: str) -> None:
    """Disable a schedule."""
    _toggle(name, False)


@schedule_app.command("run")
def schedule_run(name: str, from_: FromOpt = None, to: ToOpt = None) -> None:
    """Run a schedule now for a range (default: its last complete period) and send it."""
    with guard():
        cfg = commands.load()
        conn = commands.open_store()
        item = commands.run_named(conn, cfg, name, from_, to)
        lang = cfg.report.language
        out.print(f"{item.schedule} · {item.period.label(lang)}: {item.status}", markup=False)
        if item.status == "skipped":
            raise CliError("Another WorkLens run is in progress; try again shortly.", 2)
        if item.status in ("failed", "send_failed"):
            raise CliError("See worklens.log in the data directory for details.", 2)


@app.command("run-due")
def run_due_cmd(
    as_json: JsonOpt = False,
    claude_config_dir: Annotated[
        str | None,
        typer.Option(
            "--claude-config-dir",
            hidden=True,
            help="Set CLAUDE_CONFIG_DIR for this run (used by the Windows scheduled task).",
        ),
    ] = None,
) -> None:
    """Deliver all due scheduled reports (called hourly by the OS scheduler)."""
    if claude_config_dir:
        os.environ["CLAUDE_CONFIG_DIR"] = claude_config_dir
    stage = "config"
    try:
        cfg = commands.load()
        stage = "store"
        conn = commands.open_store()
        stage = "run"
        summary = commands.run_due_now(cfg, conn)
    except Exception as e:  # scheduler contract: never a non-zero exit
        msg = str(e) if isinstance(e, CliError) else f"{type(e).__name__}: {e}"
        commands.run_due_start_failed("config" if stage == "config" else type(e).__name__)
        if as_json:
            emit_json({"error": msg, "ran": [], "skipped": [], "failed": []})
        else:
            err.print(f"run-due failed: {msg}", markup=False)
        return
    lang = cfg.report.language
    data = {
        k: [commands.run_item_json(i, lang) for i in getattr(summary, k)]
        for k in ("ran", "skipped", "failed")
    }
    if as_json:
        emit_json(data)
        return
    if not any(data.values()):
        out.print("Nothing due.")
    for k, items in data.items():
        for i in items:
            out.print(f"{k}: {i['schedule']} {i['label']} -> {i['status']}", markup=False)


# --- config --------------------------------------------------------------------------------


@config_app.command("show")
def config_show(as_json: JsonOpt = False) -> None:
    """Print the configuration (secrets are masked)."""
    with guard():
        cfg = commands.load()
        if as_json:
            emit_json({"path": str(config_path()), "config": commands.masked_config(cfg)})
            return
        typer.echo(f"# {config_path()}")
        typer.echo(commands.masked_toml(cfg))


@config_app.command("edit")
def config_edit() -> None:
    """Open the config file in $EDITOR (Notepad on Windows) and validate it."""
    with guard():
        out.print(commands.edit_config(), markup=False)


@config_app.command("set")
def config_set(
    key: Annotated[str, typer.Argument(help="Dotted key, e.g. report.language.")],
    value: Annotated[
        str | None,
        typer.Argument(
            help="Value (lists: comma-separated or JSON). For secret keys, give `-` or omit "
            "it to type the secret hidden (or pipe it on stdin), keeping it out of shell history."
        ),
    ] = None,
) -> None:
    """Set one configuration value (secrets go to the OS keyring).

    Secret keys: telegram.bot_token, llm.anthropic.api_key, llm.openai_compat.api_key.
    Example: worklens config set telegram.bot_token -
    """
    with guard():
        cfg = commands.load()
        if key in commands.SECRET_KEYS and value in (None, "-"):
            if commands.stdin_is_tty():
                value = str(typer.prompt(key, hide_input=True, default="", show_default=False))
            else:
                value = sys.stdin.readline()
            value = value.strip()
            if not value:
                raise CliError(f"No value given for {key}; nothing was saved.")
        elif value is None:
            raise CliError(f"Missing VALUE for {key}.")

        def ask(prompt: str) -> str:
            typer.echo(prompt)
            try:
                return str(typer.prompt(">", default="", show_default=False))
            except typer.Abort:
                return ""

        new, msg = commands.set_config_value(cfg, key, value, ask=ask)
        save_config(new)
        out.print(msg, markup=False)


# --- notify / doctor / purge ---------------------------------------------------------------


@notify_app.command("test")
def notify_test() -> None:
    """Send a test message to your Telegram chat."""
    with guard():
        out.print(commands.notify_test(commands.load()), markup=False)


@app.command()
def mcp() -> None:
    """Run the read-only MCP server over stdio (e.g. `claude mcp add worklens -- worklens mcp`)."""
    from worklens.mcp_server import serve

    with guard():
        serve(commands.load())


@app.command()
def doctor(as_json: JsonOpt = False) -> None:
    """Check the setup and print hints (always exits 0)."""
    from worklens.doctor import run_checks

    try:
        checks = run_checks(commands.load())
    except CliError as e:  # diagnose with defaults instead of failing (exit code stays 0)
        checks = run_checks(Config(), config_error=str(e))
    if as_json:
        emit_json([c.as_json() for c in checks])
        return
    table = Table(show_header=False, box=None)
    for c in checks:
        mark = (
            "[green]✓[/green]"
            if c.ok
            else ("[red]✗[/red]" if c.ok is False else "[yellow]![/yellow]")
        )
        table.add_row(
            mark, c.name, c.detail + (f"\n→ {c.hint}" if c.hint and c.ok is not True else "")
        )
    out.print(table)


@app.command()
def purge(
    before: Annotated[
        str, typer.Option("--before", help="Delete data that ended before YYYY-MM-DD.")
    ],
    yes: Annotated[bool, typer.Option("--yes", help="Confirm permanent deletion.")] = False,
) -> None:
    """Delete indexed data older than a date (Claude transcripts are untouched)."""
    with guard():
        cfg = commands.load()
        conn = commands.open_store()
        n = commands.purge(conn, cfg, before, yes)
        out.print(f"Deleted {n} row(s).")


if __name__ == "__main__":  # pragma: no cover
    sys.exit(app())
