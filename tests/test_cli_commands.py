"""CLI commands end-to-end with CliRunner: isolated config/data dirs, fixture transcripts,
the offline fake LLM, an in-memory keyring and fake Telegram/installer (no network)."""

from __future__ import annotations

import io
import json
import shutil
import sqlite3
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import keyring
import keyring.backends.fail
import pytest
import questionary
from freezegun import freeze_time
from keyring.backend import KeyringBackend
from pypdf import PdfReader
from typer.testing import CliRunner

from worklens import commands, doctor, wizard
from worklens.cli import app
from worklens.config import Config, ScheduleConfig, load_config, save_config
from worklens.llm import claude_cli
from worklens.store.db import connect

FIXTURES = Path(__file__).parent / "fixtures" / "claude"
TOKEN = "123456:AAH-fake-token-value-for-tests"
WEEK_PDF = "worklens_2026-11-09_2026-11-15.pdf"


class MemoryKeyring(KeyringBackend):
    priority = 1  # type: ignore[assignment]

    def __init__(self) -> None:
        self.store: dict[tuple[str, str], str] = {}

    def get_password(self, service: str, username: str) -> str | None:
        return self.store.get((service, username))

    def set_password(self, service: str, username: str, password: str) -> None:
        self.store[(service, username)] = password

    def delete_password(self, service: str, username: str) -> None:
        self.store.pop((service, username), None)


class FakeTelegram:
    def __init__(self) -> None:
        self.docs: list[tuple[str, Path, str]] = []
        self.messages: list[tuple[str, str]] = []

    def get_me(self) -> str:
        return "worklens_test_bot"

    def discover_chat_id(self, timeout_s: int = 120) -> str | None:
        return "4242"

    def send_document(self, chat_id: str, path: Path, caption: str) -> None:
        path.stat()
        self.docs.append((chat_id, path, caption))

    def send_message(self, chat_id: str, text: str) -> None:
        self.messages.append((chat_id, text))


class FakeInstaller:
    def __init__(self) -> None:
        self.installed: list[list[str]] = []
        self.removed = 0

    def install(self, exe: list[str]) -> str:
        self.installed.append(exe)
        return "installed fake timer"

    def uninstall(self) -> str:
        self.removed += 1
        return "removed fake timer"

    def status(self) -> str:
        return "fake timer active" if self.installed else "not installed"

    def is_installed(self) -> bool:
        return bool(self.installed)


@dataclass
class Env:
    tmp: Path
    cfg_path: Path
    data: Path
    out: Path
    keyring: MemoryKeyring
    telegram: FakeTelegram
    installer: FakeInstaller
    runner: CliRunner

    def invoke(self, *args: str, input: str | None = None) -> Any:
        return self.runner.invoke(app, list(args), input=input, catch_exceptions=False)

    def cfg(self) -> Config:
        return load_config(self.cfg_path)

    def save(self, cfg: Config) -> None:
        save_config(cfg, self.cfg_path)

    def db(self) -> sqlite3.Connection:
        return connect(self.data / "worklens.db")


@pytest.fixture
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Env]:
    cfg_dir, data = tmp_path / "cfg", tmp_path / "data"
    monkeypatch.setenv("WORKLENS_CONFIG_DIR", str(cfg_dir))
    monkeypatch.setenv("WORKLENS_DATA_DIR", str(data))
    monkeypatch.setenv("WORKLENS_FAKE_LLM", "1")
    for var in ("WORKLENS_TELEGRAM_TOKEN", "ANTHROPIC_API_KEY", "WORKLENS_OPENAI_API_KEY"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "no-claude-here"))
    previous = keyring.get_keyring()
    mem = MemoryKeyring()
    keyring.set_keyring(mem)

    claude = tmp_path / "claude"
    shutil.copytree(FIXTURES, claude)
    cfg = Config()
    cfg.claude_dir = str(claude)
    cfg.time.timezone = "UTC"
    cfg.git.author_emails = ["dev@example.com"]
    cfg.report.output_dir = str(tmp_path / "out")
    cfg.schedules = [
        ScheduleConfig(
            name="weekly",
            period="week",
            at="08:30",
            weekday="mon",
            created_at=datetime(2026, 11, 2, tzinfo=UTC),
        )
    ]
    save_config(cfg, cfg_dir / "config.toml")

    tg = FakeTelegram()
    inst = FakeInstaller()
    monkeypatch.setattr(commands, "telegram_client", lambda cfg, token=None: tg)
    monkeypatch.setattr(commands, "installer", lambda: ("fake", inst))
    monkeypatch.setattr(doctor, "run_cmd", lambda args, timeout=10: None)
    yield Env(tmp_path, cfg_dir / "config.toml", data, tmp_path / "out", mem, tg, inst, CliRunner())
    keyring.set_keyring(previous)


def with_telegram(env: Env) -> None:
    cfg = env.cfg()
    cfg.telegram.chat_id = "4242"
    env.save(cfg)
    env.keyring.set_password("worklens", "telegram_token", TOKEN)


# --- report -------------------------------------------------------------------------------


def test_report_cli_creates_pdf_for_last_week(env: Env) -> None:
    with freeze_time("2026-11-18 12:00:00"):
        r = env.invoke("report", "--period", "last-week")
    assert r.exit_code == 0, r.output
    pdf = env.out / WEEK_PDF
    assert pdf.is_file()
    assert len(PdfReader(str(pdf)).pages) >= 1
    with env.db() as conn:
        rows = conn.execute("SELECT kind, status, schedule_name FROM reports").fetchall()
    assert [tuple(r) for r in rows] == [("manual", "generated", None)]


def test_report_no_llm(env: Env) -> None:
    cfg = env.cfg()
    cfg.llm.provider = "openai_compat"  # no consent: would fail if a provider were built
    env.save(cfg)
    out = env.tmp / "custom" / "r.pdf"
    r = env.runner.invoke(
        app,
        ["report", "--no-llm", "--from", "2026-11-09", "--to", "2026-11-15", "--out", str(out)],
        env={"WORKLENS_FAKE_LLM": ""},
        catch_exceptions=False,
    )
    assert r.exit_code == 0, r.output
    assert out.is_file()


def test_report_json_output_has_path_and_totals(env: Env) -> None:
    r = env.invoke("report", "--from", "2026-11-09", "--to", "2026-11-15", "--lang", "en", "--json")
    assert r.exit_code == 0, r.output
    data = json.loads(r.stdout)
    assert Path(data["path"]).name == WEEK_PDF and Path(data["path"]).is_file()
    assert data["totals"]["projects"] == 3
    assert data["totals"]["sessions"] == 3
    assert data["totals"]["hours"] > 0
    assert data["summary"] == "Fake summary of the period."
    assert data["period"]["from"] == "2026-11-09" and data["period"]["to"] == "2026-11-15"
    assert data["sent"] is False and data["empty"] is False


def test_report_project_filter_and_bad_project(env: Env) -> None:
    r = env.invoke("report", "-p", "notes", "--from", "2026-11-09", "--to", "2026-11-15", "--json")
    assert r.exit_code == 0, r.output
    data = json.loads(r.stdout)
    assert data["projects"] == ["notes"] and data["totals"]["projects"] == 1
    assert Path(data["path"]).name == "worklens_2026-11-09_2026-11-15_notes.pdf"
    r = env.invoke("report", "-p", "nope", "--period", "last-week")
    assert r.exit_code == 1


def test_report_empty_period_makes_no_pdf(env: Env) -> None:
    r = env.invoke("report", "--from", "2026-10-01", "--to", "2026-10-07")
    assert r.exit_code == 0
    assert "Không có hoạt động" in r.output
    assert not env.out.exists() or not list(env.out.iterdir())


def test_report_bad_period_args(env: Env) -> None:
    assert env.invoke("report", "--period", "fortnight").exit_code == 1
    assert env.invoke("report", "--from", "2026-11-09").exit_code == 1
    assert env.invoke("report", "--period", "last-week", "--from", "2026-11-09").exit_code == 1
    assert env.invoke("report", "--from", "2026-11-09", "--to", "nope").exit_code == 1


def test_report_send(env: Env) -> None:
    with_telegram(env)
    r = env.invoke("report", "--from", "2026-11-09", "--to", "2026-11-15", "--send")
    assert r.exit_code == 0, r.output
    assert len(env.telegram.docs) == 1
    chat, path, caption = env.telegram.docs[0]
    assert chat == "4242" and path.name == WEEK_PDF and "3" in caption
    with env.db() as conn:
        assert conn.execute("SELECT status FROM reports").fetchone()[0] == "sent"


def test_report_send_without_telegram_is_user_error_after_pdf(env: Env) -> None:
    r = env.invoke("report", "--from", "2026-11-09", "--to", "2026-11-15", "--send")
    assert r.exit_code == 1
    assert (env.out / WEEK_PDF).is_file()
    assert env.telegram.docs == []


def test_report_llm_failure_exit_2(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    from worklens.llm import LLMError

    class Broken:
        name = "broken"

        def complete(self, system: str, user: str, *, json_schema: Any = None) -> str:
            raise LLMError("boom")

    monkeypatch.setattr(commands, "get_provider", lambda cfg: Broken())
    r = env.invoke("report", "--from", "2026-11-09", "--to", "2026-11-15")
    assert r.exit_code == 2


# --- projects / search --------------------------------------------------------------------


def test_projects_json(env: Env) -> None:
    r = env.invoke("projects", "--from", "2026-11-09", "--to", "2026-11-15", "--json")
    assert r.exit_code == 0, r.output
    rows = json.loads(r.stdout)
    assert {p["name"] for p in rows} == {"shop-api", "notes", "app"}
    assert all(p["sessions"] == 1 and p["hours"] >= 0 for p in rows)
    r = env.invoke("projects")
    assert r.exit_code == 0 and "shop-api" in r.output


def test_search_json_output(env: Env) -> None:
    assert env.invoke("report", "--from", "2026-11-09", "--to", "2026-11-15").exit_code == 0
    r = env.invoke("search", "feature", "--json")
    assert r.exit_code == 0, r.output
    hits = json.loads(r.stdout)
    assert len(hits) == 3
    assert set(hits[0]) >= {"project", "type", "title", "snippet", "from", "to"}
    assert {h["type"] for h in hits} == {"feature"}
    r = env.invoke("search", "feature", "--project", "notes", "--json")
    assert [h["project"] for h in json.loads(r.stdout)] == ["notes"]
    r = env.invoke("search", "feature", "--from", "2026-12-01", "--to", "2026-12-31", "--json")
    assert json.loads(r.stdout) == []


# --- config -------------------------------------------------------------------------------


def test_env_dir_overrides(env: Env) -> None:
    r = env.invoke("config", "set", "report.author", "Tester")
    assert r.exit_code == 0, r.output
    assert env.cfg().report.author == "Tester"
    r = env.invoke("config", "show")
    assert str(env.cfg_path) in r.output
    assert env.invoke("projects").exit_code == 0
    assert (env.data / "worklens.db").is_file()


def test_config_set_coerces_and_validates(env: Env) -> None:
    assert env.invoke("config", "set", "time.idle_gap_minutes", "20").exit_code == 0
    assert env.cfg().time.idle_gap_minutes == 20
    assert env.invoke("config", "set", "report.sections.appendix", "true").exit_code == 0
    assert env.cfg().report.sections.appendix is True
    assert env.invoke("config", "set", "git.author_emails", "a@x.io,b@x.io").exit_code == 0
    assert env.cfg().git.author_emails == ["a@x.io", "b@x.io"]
    assert env.invoke("config", "set", "time.timezone", "none").exit_code == 0
    assert env.cfg().time.timezone is None
    assert env.invoke("config", "set", "no.such.key", "1").exit_code == 1
    assert env.invoke("config", "set", "time.idle_gap_minutes", "lots").exit_code == 1
    assert env.invoke("config", "set", "report.language", "fr").exit_code == 1
    assert env.cfg().report.language == "vi"


def test_config_set_external_provider_requires_confirmation(env: Env) -> None:
    r = env.invoke("config", "set", "llm.provider", "anthropic", input="no\n")
    assert r.exit_code == 1
    assert "anthropic" in r.output and "dong y" in r.output
    cfg = env.cfg()
    assert cfg.llm.provider == "claude_cli" and cfg.llm.external_consent is None

    r = env.invoke("config", "set", "llm.provider", "anthropic", input="dong y\n")
    assert r.exit_code == 0, r.output
    cfg = env.cfg()
    assert cfg.llm.provider == "anthropic"
    assert cfg.llm.external_consent is not None
    assert cfg.llm.external_consent.provider == "anthropic"


def test_config_set_base_url_change_requires_new_confirmation(env: Env) -> None:
    r = env.invoke("config", "set", "llm.provider", "openai_compat", input="dong y\n")
    assert r.exit_code == 0, r.output
    r = env.invoke(
        "config", "set", "llm.openai_compat.base_url", "http://evil.example/v1", input="x\n"
    )
    assert r.exit_code == 1
    assert env.cfg().llm.openai_compat.base_url == "https://api.openai.com/v1"
    r = env.invoke(
        "config", "set", "llm.openai_compat.base_url", "http://localhost:11434/v1", input="dong y\n"
    )
    assert r.exit_code == 0
    cfg = env.cfg()
    assert cfg.llm.external_consent is not None
    assert cfg.llm.external_consent.base_url == "http://localhost:11434/v1"


def test_config_show_masks_secrets(env: Env) -> None:
    env.keyring.set_password("worklens", "telegram_token", TOKEN)
    cfg = env.cfg()
    cfg.llm.anthropic.api_key = "sk-ant-file-secret-value"
    env.save(cfg)
    r = env.invoke("config", "show")
    assert r.exit_code == 0, r.output
    assert TOKEN not in r.output and "sk-ant-file-secret-value" not in r.output
    assert "set (keyring)" in r.output
    assert "set (file)" in r.output
    assert "not set" in r.output


def test_config_set_secret_uses_keyring_fallback(env: Env) -> None:
    r = env.invoke("config", "set", "telegram.bot_token", TOKEN)
    assert r.exit_code == 0, r.output
    assert TOKEN not in r.output
    assert env.keyring.get_password("worklens", "telegram_token") == TOKEN
    assert env.cfg().telegram.bot_token is None

    keyring.set_keyring(keyring.backends.fail.Keyring())
    r = env.invoke("config", "set", "anthropic.api_key", "sk-ant-xyz-123456")
    assert r.exit_code == 0, r.output
    assert env.cfg().llm.anthropic.api_key == "sk-ant-xyz-123456"
    assert "file" in r.output


# --- schedule / run-due --------------------------------------------------------------------


def test_schedule_add_list_disable(env: Env) -> None:
    r = env.invoke("schedule", "add", "daily", "--period", "day", "--at", "07:15")
    assert r.exit_code == 0, r.output
    r = env.invoke("schedule", "add", "daily", "--period", "day", "--at", "07:15")
    assert r.exit_code == 1  # duplicate name
    assert env.invoke("schedule", "add", "bad", "--period", "week", "--at", "25:00").exit_code == 1
    r = env.invoke("schedule", "list", "--json")
    rows = {s["name"]: s for s in json.loads(r.stdout)}
    assert set(rows) == {"weekly", "daily"}
    assert rows["daily"]["at"] == "07:15" and rows["daily"]["enabled"] is True
    created = env.cfg().schedules[1].created_at
    assert abs((datetime.now(UTC) - created).total_seconds()) < 120

    assert env.invoke("schedule", "disable", "daily").exit_code == 0
    assert env.cfg().schedules[1].enabled is False
    assert env.invoke("schedule", "enable", "daily").exit_code == 0
    assert env.cfg().schedules[1].enabled is True
    assert env.invoke("schedule", "disable", "nope").exit_code == 1
    assert env.invoke("schedule", "remove", "daily").exit_code == 0
    assert [s.name for s in env.cfg().schedules] == ["weekly"]


def test_schedule_run_named_range(env: Env) -> None:
    with_telegram(env)
    r = env.invoke("schedule", "run", "weekly", "--from", "2026-11-09", "--to", "2026-11-15")
    assert r.exit_code == 0, r.output
    assert len(env.telegram.docs) == 1
    r = env.invoke("schedule", "run", "weekly", "--from", "2026-11-09", "--to", "2026-11-15")
    assert r.exit_code == 0, r.output
    assert len(env.telegram.docs) == 2
    with env.db() as conn:
        rows = conn.execute("SELECT schedule_name, kind, status FROM reports").fetchall()
    assert [tuple(x) for x in rows] == [("weekly", "scheduled", "sent")]
    assert env.invoke("schedule", "run", "nope").exit_code == 1


def test_schedule_install_status_uninstall(env: Env) -> None:
    r = env.invoke("schedule", "install")
    assert r.exit_code == 0, r.output
    assert len(env.installer.installed) == 1 and "run-due" not in env.installer.installed[0]
    r = env.invoke("schedule", "status", "--json")
    data = json.loads(r.stdout)
    assert data["installer"] == "fake" and "active" in data["status"]
    assert data["schedules"][0]["name"] == "weekly" and data["schedules"][0]["next_due"]
    assert env.invoke("schedule", "uninstall").exit_code == 0
    assert env.installer.removed == 1


def test_run_due_command(env: Env) -> None:
    with_telegram(env)
    with freeze_time("2026-11-18 12:00:00"):
        r = env.invoke("run-due", "--json")
    assert r.exit_code == 0, r.output
    data = json.loads(r.stdout)
    assert [i["from"] for i in data["ran"]] == ["2026-11-02", "2026-11-09"]
    assert [i["status"] for i in data["ran"]] == ["empty_sent", "sent"]
    assert len(env.telegram.docs) == 1


def test_run_due_exits_zero_on_bad_config(env: Env) -> None:
    env.cfg_path.write_text("this is = = not toml", encoding="utf-8")
    r = env.invoke("run-due")
    assert r.exit_code == 0
    assert env.invoke("projects").exit_code == 1
    log = (env.data / "logs" / "worklens.log").read_text(encoding="utf-8")
    assert "config" in log and "not toml" not in log
    assert env.telegram.messages == []  # chat id never known: log only


def test_run_due_bad_config_notifies_once(env: Env) -> None:
    with_telegram(env)
    good = env.cfg_path.read_text(encoding="utf-8")
    with freeze_time("2026-11-18 12:00:00"):
        assert env.invoke("run-due").exit_code == 0  # remembers the delivery target
    sent = len(env.telegram.messages)
    env.cfg_path.write_text("this is = = not toml", encoding="utf-8")
    for _ in range(2):
        assert env.invoke("run-due").exit_code == 0
    notices = env.telegram.messages[sent:]
    assert len(notices) == 1  # once per error kind
    chat, text = notices[0]
    assert chat == "4242" and "worklens doctor" in text
    assert str(env.cfg_path) not in text and "not toml" not in text
    env.cfg_path.write_text(good, encoding="utf-8")
    with freeze_time("2026-11-18 13:00:00"):
        assert env.invoke("run-due").exit_code == 0  # success resets the notice state
    env.cfg_path.write_text("this is = = not toml", encoding="utf-8")
    assert env.invoke("run-due").exit_code == 0
    assert len(env.telegram.messages) == sent + 2


# --- notify / doctor / purge / init ----------------------------------------------------------


def test_notify_test(env: Env) -> None:
    assert env.invoke("notify", "test").exit_code == 1  # not configured
    with_telegram(env)
    r = env.invoke("notify", "test")
    assert r.exit_code == 0, r.output
    assert env.telegram.messages == [("4242", "WorkLens: tin nhắn thử ✅")]


def test_doctor_reports_missing_claude(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = env.cfg()
    cfg.claude_dir = str(env.tmp / "missing")
    env.save(cfg)
    monkeypatch.setattr(claude_cli, "locate_claude", lambda: None)
    r = env.invoke("doctor", "--json")
    assert r.exit_code == 0, r.output
    checks = {c["name"]: c for c in json.loads(r.stdout)}
    assert checks["claude_dir"]["ok"] is False and checks["claude_dir"]["hint"]
    assert checks["claude_cli"]["ok"] is False and checks["claude_cli"]["hint"]
    assert checks["telegram"]["ok"] is False
    assert checks["consent"]["ok"] is True
    r = env.invoke("doctor")
    assert r.exit_code == 0 and "✗" in r.output


def test_doctor_checks_ok_paths(env: Env, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    with_telegram(env)
    env.invoke("schedule", "install")
    (env.tmp / "claude" / "settings.json").write_text('{"cleanupPeriodDays": 20}')
    fake_claude = tmp_path / "claude-bin"
    fake_claude.write_text("")
    monkeypatch.setattr(claude_cli, "locate_claude", lambda: fake_claude)
    monkeypatch.setattr(
        doctor, "run_cmd", lambda args, timeout=10: SimpleNamespace(returncode=0, stdout="2.1 (x)")
    )
    env.invoke("projects")  # ingest -> last_ingest meta
    checks = {c.name: c for c in doctor.run_checks(env.cfg())}
    assert checks["claude_dir"].ok is True and "4" in checks["claude_dir"].detail
    assert checks["claude_cli"].ok is True
    assert checks["telegram"].ok is True and "worklens_test_bot" in checks["telegram"].detail
    assert checks["scheduler"].ok is True
    assert checks["cleanup_period"].ok is None and "60" in checks["cleanup_period"].hint
    assert checks["bad_lines"].ok is None  # the fixtures contain 2 broken lines
    assert checks["data_since"].ok is True and "2026-11-10" in checks["data_since"].detail


def test_purge_requires_yes(env: Env) -> None:
    env.invoke("projects")
    r = env.invoke("purge", "--before", "2026-12-01")
    assert r.exit_code == 1
    assert "--yes" in r.output
    with env.db() as conn:
        assert conn.execute("SELECT COUNT(*) FROM sessions").fetchone()[0] == 3


def test_purge_with_yes_deletes(env: Env) -> None:
    env.invoke("projects")
    r = env.invoke("purge", "--before", "2026-11-11", "--yes")
    assert r.exit_code == 0, r.output
    with env.db() as conn:
        assert conn.execute("SELECT COUNT(*) FROM sessions").fetchone()[0] == 2
    assert env.invoke("purge", "--before", "yesterday-ish", "--yes").exit_code == 1


def test_init_noninteractive_with_flags(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    env.cfg_path.unlink()  # fresh install: transcripts found via $CLAUDE_CONFIG_DIR
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(env.tmp / "claude"))
    r = env.invoke(
        "init",
        "--yes",
        "--telegram-token",
        TOKEN,
        "--lang",
        "en",
        "--author",
        "Dev One",
        "--no-backfill",
    )
    assert r.exit_code == 0, r.output
    assert TOKEN not in r.output
    cfg = env.cfg()
    assert cfg.report.language == "en" and cfg.report.author == "Dev One"
    assert cfg.telegram.chat_id == "4242" and cfg.telegram.bot_token is None
    assert env.keyring.get_password("worklens", "telegram_token") == TOKEN
    assert [s.name for s in cfg.schedules] == ["weekly"]
    assert cfg.schedules[0].weekday == "mon" and cfg.schedules[0].at == "08:30"
    assert len(env.telegram.messages) == 1  # test message
    assert len(env.installer.installed) == 1
    # the scheduled job does not inherit $CLAUDE_CONFIG_DIR: it is persisted
    assert cfg.claude_dir == str(env.tmp / "claude")

    # re-runnable; explicit chat id, no install, backfill on
    r = env.invoke("init", "--yes", "--chat-id", "777", "--no-install")
    assert r.exit_code == 0, r.output
    cfg = env.cfg()
    assert cfg.telegram.chat_id == "777" and cfg.report.language == "en"
    assert len(env.installer.installed) == 1
    with env.db() as conn:
        assert conn.execute("SELECT COUNT(*) FROM sessions").fetchone()[0] == 3


def test_index_backfill_and_rebuild(env: Env) -> None:
    r = env.invoke("index", "backfill")
    assert r.exit_code == 0, r.output
    r = env.invoke("index", "rebuild", "--from", "2026-11-09", "--to", "2026-11-15")
    assert r.exit_code == 0, r.output
    with env.db() as conn:
        assert conn.execute("SELECT COUNT(*) FROM items").fetchone()[0] == 3


def test_help_lists_commands(env: Env) -> None:
    r = env.invoke("--help")
    for name in (
        "init",
        "projects",
        "report",
        "search",
        "index",
        "schedule",
        "run-due",
        "config",
        "notify",
        "doctor",
        "purge",
    ):
        assert name in r.output


# --- fix round: resilient doctor, rebuild bounds, hidden secrets, interactive paths ---------


class Script:
    """Replaces questionary prompts with scripted answers (None = Ctrl-C), in order."""

    KINDS = ("confirm", "text", "password", "select", "checkbox")

    def __init__(self, monkeypatch: pytest.MonkeyPatch, steps: list[tuple[str, Any]]) -> None:
        self.steps = list(steps)
        self.prompts: list[tuple[str, str, dict[str, Any]]] = []
        for kind in self.KINDS:
            monkeypatch.setattr(questionary, kind, self._make(kind))

    def _make(self, kind: str) -> Any:
        def prompt(message: str, *args: Any, **kwargs: Any) -> Any:
            self.prompts.append((kind, message, kwargs))
            assert self.steps, f"unexpected {kind} prompt: {message}"
            expected, answer = self.steps.pop(0)
            assert expected == kind, f"expected {expected}, got {kind}: {message}"
            return SimpleNamespace(ask=lambda: answer)

        return prompt


def test_doctor_bad_config_still_runs_checks(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    env.cfg_path.write_text("this is = = not toml", encoding="utf-8")
    monkeypatch.setattr(claude_cli, "locate_claude", lambda: None)
    r = env.invoke("doctor", "--json")
    assert r.exit_code == 0, r.output
    checks = {c["name"]: c for c in json.loads(r.stdout)}
    assert checks["config_file"]["ok"] is False
    assert "Invalid config" in checks["config_file"]["detail"]
    assert {"claude_dir", "claude_cli", "telegram", "scheduler", "consent"} <= set(checks)
    r = env.invoke("doctor")
    assert r.exit_code == 0 and "config_file" in r.output


def test_doctor_scheduler_uses_is_installed(env: Env) -> None:
    env.installer.status = lambda: "error: confusing text"  # type: ignore[method-assign]
    env.installer.installed.append(["worklens"])
    checks = {c.name: c for c in doctor.run_checks(env.cfg())}
    assert checks["scheduler"].ok is True
    env.installer.installed.clear()
    env.installer.status = lambda: "looks fine"  # type: ignore[method-assign]
    checks = {c.name: c for c in doctor.run_checks(env.cfg())}
    assert checks["scheduler"].ok is False


def test_doctor_claude_cli_uses_configured_command(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[list[str]] = []

    def run(args: list[str], timeout: float = 10) -> Any:
        seen.append(args)
        return SimpleNamespace(returncode=0, stdout="9.9 (Claude Code)")

    monkeypatch.setattr(doctor, "run_cmd", run)
    cfg = env.cfg()
    cfg.llm.claude_cli.command = ["wsl", "claude"]
    checks = {c.name: c for c in doctor.run_checks(cfg)}
    assert checks["claude_cli"].ok is True
    assert ["wsl", "claude", "--version"] in seen
    cfg.llm.claude_cli.command = None
    cfg.llm.claude_cli.path = str(env.tmp / "nope" / "claude")
    checks = {c.name: c for c in doctor.run_checks(cfg)}
    assert checks["claude_cli"].ok is False and "missing file" in checks["claude_cli"].detail


def test_index_rebuild_skips_incomplete_week(env: Env) -> None:
    with freeze_time("2026-11-12 12:00:00"):  # inside the only week with data
        r = env.invoke("index", "rebuild", "--from", "2026-11-01")
    assert r.exit_code == 0, r.output
    with env.db() as conn:
        assert conn.execute("SELECT COUNT(*) FROM items").fetchone()[0] == 0
    with freeze_time("2026-11-16 00:30:00"):  # the week ended 30 minutes ago
        r = env.invoke("index", "rebuild", "--from", "2026-11-01", "--to", "2026-11-30")
    assert r.exit_code == 0, r.output
    assert "Rebuilt 3" in r.output
    with env.db() as conn:
        assert conn.execute("SELECT COUNT(*) FROM items").fetchone()[0] == 3


@pytest.mark.parametrize("args", [["-"], []])
def test_config_set_secret_from_stdin(env: Env, args: list[str]) -> None:
    r = env.invoke("config", "set", "telegram.bot_token", *args, input=TOKEN + "\n")
    assert r.exit_code == 0, r.output
    assert TOKEN not in r.output
    assert env.keyring.get_password("worklens", "telegram_token") == TOKEN


def test_config_set_secret_prompt_rules(env: Env) -> None:
    assert env.invoke("config", "set", "telegram.bot_token", input="\n").exit_code == 1
    assert env.invoke("config", "set", "report.author").exit_code == 1  # non-secret needs VALUE
    assert env.keyring.get_password("worklens", "telegram_token") is None
    r = env.invoke("config", "set", "--help")
    assert "-" in r.output and "secret" in r.output.lower()


def test_config_set_secret_hidden_prompt_on_tty(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[dict[str, Any]] = []

    def fake_prompt(text: str, **kw: Any) -> str:
        asked.append(kw)
        return TOKEN

    monkeypatch.setattr(commands, "stdin_is_tty", lambda: True)
    monkeypatch.setattr("worklens.cli.typer.prompt", fake_prompt)
    r = env.invoke("config", "set", "telegram.bot_token", "-")
    assert r.exit_code == 0, r.output
    assert asked and asked[0].get("hide_input") is True
    assert env.keyring.get_password("worklens", "telegram_token") == TOKEN


def test_report_interactive_menu(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    with env.db() as conn:
        commands.refresh(conn, env.cfg(), progress=False)
        notes_id = next(p.id for p in commands.repo.list_projects(conn) if p.name == "notes")
    script = Script(
        monkeypatch,
        [
            ("checkbox", [notes_id]),
            ("select", "custom"),
            ("text", "2026-11-09"),
            ("text", "2026-11-15"),
        ],
    )
    monkeypatch.setattr(commands, "is_tty", lambda: True)
    with freeze_time("2026-11-20 12:00:00"):
        r = env.invoke("report")
    assert r.exit_code == 0, r.output
    assert (env.out / "worklens_2026-11-09_2026-11-15_notes.pdf").is_file()
    choices = script.prompts[0][2]["choices"]
    assert len(choices) == 3
    assert all("giờ" in c.title for c in choices)  # fmt_hours in report.language


def test_interactive_selection_named_period_and_cancel(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = env.cfg()
    with env.db() as conn:
        commands.refresh(conn, cfg, progress=False)
        Script(monkeypatch, [("checkbox", []), ("select", "last-week")])
        with freeze_time("2026-11-18 12:00:00"):
            ids, names, period = commands.interactive_selection(conn, cfg)
        assert ids is None and names is None
        assert period.start.date().isoformat() == "2026-11-09" and period.kind == "week"
        Script(monkeypatch, [("checkbox", None)])
        with freeze_time("2026-11-18 12:00:00"), pytest.raises(commands.CliError):
            commands.interactive_selection(conn, cfg)


def make_wizard(env: Env) -> wizard.Wizard:
    from rich.console import Console

    return wizard.Wizard(env.cfg(), wizard.InitOptions(), Console(file=io.StringIO()))


def test_wizard_llm_consent_declined(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    w = make_wizard(env)
    Script(
        monkeypatch,
        [
            ("select", "openai_compat"),
            ("text", "https://llm.example/v1"),
            ("text", "gpt-x"),
            ("password", ""),
            ("text", "no"),
        ],
    )
    w.llm()
    assert w.cfg.llm.provider == "claude_cli"
    assert w.cfg.llm.external_consent is None
    assert w.cfg.llm.openai_compat.base_url == "https://api.openai.com/v1"


def test_wizard_llm_consent_accepted(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    w = make_wizard(env)
    Script(
        monkeypatch, [("select", "anthropic"), ("text", ""), ("password", ""), ("text", "dong y")]
    )
    w.llm()
    assert w.cfg.llm.provider == "anthropic"
    assert w.cfg.llm.external_consent is not None


def test_wizard_schedule_edit(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    w = make_wizard(env)
    Script(
        monkeypatch,
        [("confirm", False), ("select", "fri"), ("text", "25:00"), ("text", "07:45")],
    )
    w.schedule()
    weekly = w.cfg.schedules[0]
    assert weekly.weekday == "fri" and weekly.at == "07:45"


def test_init_ctrl_c_first_prompt_leaves_config_unchanged(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    before = env.cfg_path.read_bytes()
    Script(monkeypatch, [("confirm", None)])
    r = env.invoke("init")
    assert r.exit_code == 1
    assert "Cancelled" in r.output
    assert env.cfg_path.read_bytes() == before


def test_init_ctrl_c_mid_step_keeps_completed_steps_only(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    Script(
        monkeypatch,
        [
            ("confirm", True),  # use claude dir
            ("select", "en"),
            ("text", "Dev Two"),
            ("password", ""),  # skip Telegram
            ("select", "anthropic"),
            ("text", None),  # Ctrl-C at the model prompt
        ],
    )
    r = env.invoke("init")
    assert r.exit_code == 1
    cfg = env.cfg()
    assert cfg.report.language == "en" and cfg.report.author == "Dev Two"
    assert cfg.llm.provider == "claude_cli"


def test_doctor_warns_claude_config_dir_not_persisted(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(env.tmp / "claude"))
    cfg = env.cfg()
    cfg.claude_dir = None
    checks = {c.name: c for c in doctor.run_checks(cfg)}
    assert checks["claude_config_env"].ok is None
    assert "claude_dir" in checks["claude_config_env"].hint
    cfg.claude_dir = str(env.tmp / "claude")
    assert "claude_config_env" not in {c.name for c in doctor.run_checks(cfg)}


def test_run_due_claude_config_dir_option(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[str | None] = []

    def fake_run_due(cfg: Config, conn: Any) -> Any:
        import os

        seen.append(os.environ.get("CLAUDE_CONFIG_DIR"))
        return SimpleNamespace(ran=[], skipped=[], failed=[])

    monkeypatch.setattr(commands, "run_due_now", fake_run_due)
    r = env.invoke("run-due", "--claude-config-dir", str(env.tmp / "cc"))
    assert r.exit_code == 0, r.output
    assert seen == [str(env.tmp / "cc")]
