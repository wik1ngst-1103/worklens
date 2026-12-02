"""``worklens init``: the setup wizard.

Every step can be skipped (empty answer / "no") and the wizard can be re-run: answers
default to the current configuration, and the config is saved after each step so an
interrupted run keeps what was already set. ``--yes`` accepts defaults without asking
(for automation and tests); the other flags pre-answer individual steps.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from rich.console import Console

from worklens import commands
from worklens.config import (
    Config,
    ScheduleConfig,
    claude_projects_dir,
    config_path,
    consent_valid,
    save_config,
)
from worklens.ingest.incremental import ingest_incremental
from worklens.ingest.locate import iter_transcript_files
from worklens.llm import CONFIRM_PHRASE, confirmation_matches, locate_claude, record_consent
from worklens.notify.telegram import NotifyError
from worklens.secrets import get_secret, set_secret

WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


class Cancelled(Exception):
    """The user pressed Ctrl-C / Esc in a prompt."""


@dataclass(frozen=True)
class InitOptions:
    yes: bool = False
    telegram_token: str | None = None
    chat_id: str | None = None
    lang: str | None = None
    author: str | None = None
    install: bool = True
    backfill: bool = True


class Wizard:
    def __init__(self, cfg: Config, opts: InitOptions, console: Console) -> None:
        self.cfg = cfg
        self.opts = opts
        self.out = console

    # -- prompt helpers (never called with --yes) ---------------------------------------

    def _ask(self, question: Any) -> Any:
        answer = question.ask()
        if answer is None:
            raise Cancelled
        return answer

    def confirm(self, text: str, default: bool = True) -> bool:
        if self.opts.yes:
            return default
        import questionary

        return bool(self._ask(questionary.confirm(text, default=default)))

    def text(self, text: str, default: str = "", *, secret: bool = False) -> str:
        import questionary

        q = questionary.password(text) if secret else questionary.text(text, default=default)
        return str(self._ask(q)).strip()

    def select(self, text: str, choices: list[str], default: str) -> str:
        import questionary

        return str(self._ask(questionary.select(text, choices=choices, default=default)))

    def save(self) -> None:
        save_config(self.cfg)

    def step(self, title: str) -> None:
        self.out.print(f"\n[bold]{title}[/bold]")

    # -- steps --------------------------------------------------------------------------

    def claude_dir(self) -> None:
        self.step("1. Claude Code transcripts")
        path = claude_projects_dir(self.cfg)
        n = sum(1 for _ in iter_transcript_files(path))
        self.out.print(f"Found {n} transcript files in {path}")
        if self.opts.yes or (n and self.confirm("Use this directory?")):
            self._persist_claude_dir()
            return
        answer = self.text("Claude Code directory (contains projects/; empty = keep)")
        if answer:
            self.cfg.claude_dir = answer
            n = sum(1 for _ in iter_transcript_files(claude_projects_dir(self.cfg)))
            self.out.print(f"{n} transcript files found there.")

    def _persist_claude_dir(self) -> None:
        """Save the confirmed directory when it came from $CLAUDE_CONFIG_DIR: the scheduled
        job (systemd/cron/Task Scheduler) does not inherit the shell's environment."""
        env = os.environ.get("CLAUDE_CONFIG_DIR")
        if self.cfg.claude_dir or not env:
            return
        self.cfg.claude_dir = env
        self.out.print(f"Saved claude_dir = {env} (from CLAUDE_CONFIG_DIR).", markup=False)

    def language(self) -> None:
        self.step("2. Report language")
        if self.opts.lang:
            self.cfg.report.language = self.opts.lang  # type: ignore[assignment]  # cli-validated
        elif not self.opts.yes:
            lang = self.select("Language", ["vi", "en"], self.cfg.report.language)
            self.cfg.report.language = lang  # type: ignore[assignment]  # from fixed choices
        self.out.print(f"Language: {self.cfg.report.language}")

    def author(self) -> None:
        self.step("3. Author name (shown on reports)")
        if self.opts.author is not None:
            self.cfg.report.author = self.opts.author
        elif not self.opts.yes:
            self.cfg.report.author = self.text("Your name", self.cfg.report.author)
        self.out.print(f"Author: {self.cfg.report.author or '(none)'}")

    def telegram(self) -> None:
        self.step("4. Telegram (reports are sent to your private chat with your bot)")
        token = self.opts.telegram_token
        if token is None and not self.opts.yes:
            self.out.print(
                "Create a bot with @BotFather (/newbot) and paste its token. "
                "Empty = skip / keep the current one."
            )
            token = self.text("Bot token", secret=True) or None
        if token is None:
            if self.opts.chat_id:
                self.cfg.telegram.chat_id = self.opts.chat_id
            have = "set" if get_secret("telegram_token", self.cfg) else "not set"
            self.out.print(
                f"Telegram unchanged (token {have}, "
                f"chat_id {self.cfg.telegram.chat_id or 'not set'})."
            )
            return
        client = commands.telegram_client(self.cfg, token)
        try:
            username = client.get_me()
        except (NotifyError, OSError) as e:
            self.out.print(f"[red]The token was rejected ({e}); Telegram skipped.[/red]")
            return
        where = set_secret("telegram_token", token, self.cfg)
        place = "OS keyring" if where == "keyring" else "config file"
        self.out.print(f"Bot @{username} OK; token saved in the {place}.")
        chat_id = self.opts.chat_id
        if chat_id is None:
            self.out.print(f"Open Telegram and send /start to @{username} …")
            with self.out.status("Waiting for /start (up to 120 s)"):
                chat_id = client.discover_chat_id(120)
            if chat_id is None:
                self.out.print("[yellow]No /start received; re-run `worklens init` later.[/yellow]")
                return
        self.cfg.telegram.chat_id = str(chat_id)
        self.save()
        try:
            client.send_message(
                self.cfg.telegram.chat_id, commands.TEST_MSG[self.cfg.report.language]
            )
            self.out.print("Test message sent.")
        except (NotifyError, OSError) as e:
            self.out.print(f"[yellow]Test message failed: {e}[/yellow]")

    def llm(self) -> None:
        self.step("5. LLM provider (writes the summaries)")
        if self.opts.yes:
            self.out.print(f"Provider: {self.cfg.llm.provider}")
            return
        found = locate_claude()
        self.out.print(
            "claude_cli (default) uses your Claude Code; "
            + (f"found {found}." if found else "`claude` was NOT found on PATH.")
        )
        old = self.cfg.model_copy(deep=True)
        provider = self.select(
            "Provider", ["claude_cli", "anthropic", "openai_compat"], self.cfg.llm.provider
        )
        self.cfg.llm.provider = provider  # type: ignore[assignment]  # from fixed choices
        if provider == "anthropic":
            self.cfg.llm.anthropic.model = self.text("Model", self.cfg.llm.anthropic.model)
            key = self.text("API key (empty = keep / use ANTHROPIC_API_KEY)", secret=True)
            if key:
                set_secret("anthropic_key", key, self.cfg)
        elif provider == "openai_compat":
            oc = self.cfg.llm.openai_compat
            oc.base_url = self.text("Base URL", oc.base_url)
            oc.model = self.text("Model", oc.model)
            key = self.text("API key (empty = keep / none)", secret=True)
            if key:
                set_secret("openai_key", key, self.cfg)
        if provider != "claude_cli" and not consent_valid(self.cfg):
            lang = self.cfg.report.language
            self.out.print(commands.consent_warning(self.cfg), markup=False)
            answer = self.text(f"[{CONFIRM_PHRASE[lang]}]")
            if not confirmation_matches(answer, lang):
                self.out.print(f"Not confirmed; keeping {old.llm.provider}.")
                self.cfg.llm = old.llm
                return
            self.cfg = record_consent(self.cfg)
        self.out.print(f"Provider: {self.cfg.llm.provider}")

    def schedule(self) -> None:
        self.step("6. Schedule")
        if not self.cfg.schedules:
            self.cfg.schedules.append(
                ScheduleConfig(
                    name="weekly",
                    period="week",
                    at="08:30",
                    weekday="mon",
                    created_at=datetime.now(UTC),
                )
            )
        for s in self.cfg.schedules:
            when = s.weekday or (f"day {s.day}" if s.day else "")
            self.out.print(f"  {s.name}: every {s.period} {when} at {s.at}".rstrip())
        if self.opts.yes or self.confirm("Keep these schedules?"):
            return
        weekly = next((s for s in self.cfg.schedules if s.name == "weekly"), None)
        if weekly is None:
            self.out.print("Use `worklens schedule add/remove` to change other schedules.")
            return
        if weekly.period == "week":
            weekly.weekday = self.select("Weekday", list(WEEKDAYS), weekly.weekday or "mon")
        while True:
            at = self.text("Time (HH:MM, local)", weekly.at)
            try:
                weekly.at = ScheduleConfig(name="x", period="day", at=at).at
                break
            except ValueError:
                self.out.print("Use HH:MM (24h).")

    def backfill(self) -> None:
        self.step("7. Index existing transcripts")
        if not self.opts.backfill or not self.confirm("Index all transcripts now?"):
            self.out.print("Skipped (runs automatically before each report).")
            return
        conn = commands.open_store()
        try:
            with commands.progress_bar("Indexing transcripts", self.out.is_terminal) as cb:
                stats = ingest_incremental(conn, self.cfg, progress=cb)
        finally:
            conn.close()
        self.out.print(f"Indexed {stats.files} files ({stats.new_events} events).")

    def install(self) -> None:
        self.step("8. OS scheduler")
        if not self.opts.install:
            self.out.print("Skipped; run `worklens schedule install` later.")
            return
        from worklens.schedule.installers import worklens_exe

        name, _ = commands.installer()
        cmd = " ".join([*worklens_exe(), "run-due"])
        self.out.print(
            f"Will install a {name} user job running `{cmd}` hourly and at login.", markup=False
        )
        if not self.confirm("Install it?"):
            self.out.print("Skipped; run `worklens schedule install` later.")
            return
        try:
            self.out.print(commands.install_scheduler(), markup=False)
        except commands.CliError as e:
            self.out.print(f"[red]{e}[/red]")


def run_init(opts: InitOptions, console: Console) -> None:
    w = Wizard(commands.load(), opts, console)
    console.print(f"WorkLens setup — config: {config_path()}", markup=False)
    try:
        for step in (w.claude_dir, w.language, w.author, w.telegram, w.llm, w.schedule):
            step()
            w.save()
        w.backfill()
        w.install()
    except Cancelled:  # the interrupted step is not saved; completed steps already are
        raise commands.CliError("Cancelled; completed steps were saved.") from None
    console.print("\nDone. Try: worklens report --period last-week")
