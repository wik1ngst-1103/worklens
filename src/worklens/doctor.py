"""``worklens doctor``: read-only diagnostics with a hint for every problem.

Nothing here changes the system: settings files are only read, and fixes (such as
``loginctl enable-linger``) are suggested, never run.
"""

from __future__ import annotations

import getpass
import json
import os
import shutil
import sqlite3
import subprocess
import sys
from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from worklens import commands
from worklens.config import Config, claude_projects_dir, config_path, consent_valid
from worklens.ingest.incremental import LAST_INGEST_KEY
from worklens.ingest.locate import iter_transcript_files
from worklens.llm import ClaudeNotFound, resolve_claude_command
from worklens.notify.telegram import NotifyError
from worklens.secrets import SecretName, get_secret, secret_source
from worklens.store import repo

CLEANUP_MIN_DAYS = 60
CLAUDE_DEFAULT_CLEANUP_DAYS = 30


@dataclass(frozen=True)
class Check:
    """``ok``: True = fine, False = problem, None = warning / unknown."""

    name: str
    ok: bool | None
    detail: str
    hint: str = ""

    def as_json(self) -> dict[str, Any]:
        return asdict(self)


def run_cmd(args: list[str], timeout: float = 10) -> Any:
    """Run a command, returning the CompletedProcess or None if it cannot run."""
    try:
        return subprocess.run(
            args,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None


def _claude_dir(cfg: Config) -> Check:
    path = claude_projects_dir(cfg)
    if not path.is_dir():
        return Check(
            "claude_dir",
            False,
            f"{path} not found",
            "Set the Claude Code directory: worklens config set claude_dir <path>",
        )
    n = sum(1 for _ in iter_transcript_files(path))
    if n == 0:
        return Check("claude_dir", None, f"{path}: no transcripts yet", "Use Claude Code first.")
    return Check("claude_dir", True, f"{path} ({n} transcript files)")


def _claude_cli(cfg: Config) -> Check:
    needed = cfg.llm.provider == "claude_cli"
    try:
        argv = resolve_claude_command(cfg)
    except ClaudeNotFound as e:
        detail = str(e).split(". ")[0]
        return Check(
            "claude_cli",
            False if needed else None,
            detail + ("" if needed else " (not needed by the current provider)"),
            "Install Claude Code, or set its full path: "
            "worklens config set llm.claude_cli.path <path to claude>",
        )
    shown = " ".join(argv)
    proc = run_cmd([*argv, "--version"])
    if proc is None or proc.returncode != 0:
        return Check(
            "claude_cli", None, f"found {shown}, but `--version` failed", "Run `claude --version`."
        )
    version = (proc.stdout or "").strip().splitlines()
    return Check("claude_cli", True, f"{shown} ({version[0] if version else 'version unknown'})")


def _git() -> Check:
    git = shutil.which("git")
    if git is None:
        return Check("git", None, "git not found", "Install git to list commits in reports.")
    return Check("git", True, git)


def _telegram(cfg: Config) -> Check:
    token = get_secret("telegram_token", cfg)
    if not token:
        return Check("telegram", False, "bot token not set", "Run `worklens init`.")
    client = commands.telegram_client(cfg, token)
    try:
        username = client.get_me()
    except (NotifyError, OSError) as e:
        return Check("telegram", False, f"getMe failed: {e}", "Check the token and network.")
    if not cfg.telegram.chat_id:
        return Check(
            "telegram",
            False,
            f"@{username}, but chat_id is not set",
            "Run `worklens init` and send /start to the bot.",
        )
    return Check("telegram", True, f"@{username}, chat_id set")


def _scheduler() -> Check:
    name, mod = commands.installer()
    if mod.is_installed():
        return Check("scheduler", True, f"{name} job installed")
    return Check(
        "scheduler", False, f"{name} job not installed", "Run `worklens schedule install`."
    )


def _config_file(cfg: Config, error: str | None = None) -> Check:
    path = config_path()
    if error is not None:
        return Check("config_file", False, error, f"Fix or remove {path}.")
    if not path.exists():
        return Check("config_file", None, f"{path} does not exist", "Run `worklens init`.")
    if sys.platform != "win32":
        mode = path.stat().st_mode & 0o777
        if mode & 0o077:
            return Check("config_file", False, f"{path} mode {mode:o}", f"Run: chmod 600 {path}")
    names: tuple[SecretName, ...] = ("telegram_token", "anthropic_key", "openai_key")
    in_file = [n for n in names if secret_source(n, cfg) == "file"]
    if in_file:
        return Check(
            "config_file",
            None,
            f"secrets stored in the config file: {', '.join(in_file)}",
            "No OS keyring was available; keep the file private (mode 600).",
        )
    return Check("config_file", True, str(path))


def _claude_config_dir(cfg: Config) -> Path:
    if cfg.claude_dir:
        base = Path(cfg.claude_dir).expanduser()
        return base.parent if base.name == "projects" else base
    env = os.environ.get("CLAUDE_CONFIG_DIR")
    return Path(env).expanduser() if env else Path.home() / ".claude"


def _claude_config_env(cfg: Config) -> Check | None:
    """$CLAUDE_CONFIG_DIR is set here but not saved: scheduled runs would not see it."""
    env = os.environ.get("CLAUDE_CONFIG_DIR")
    if not env or cfg.claude_dir:
        return None
    return Check(
        "claude_config_env",
        None,
        f"CLAUDE_CONFIG_DIR={env} is set in this shell but not saved in the config; "
        "scheduled runs do not inherit it and would read ~/.claude instead",
        f"Save it: worklens config set claude_dir {env}, then re-run worklens schedule install "
        "(the job then gets CLAUDE_CONFIG_DIR from the saved claude_dir)",
    )


def _cleanup_period(cfg: Config) -> Check:
    settings = _claude_config_dir(cfg) / "settings.json"
    days: int | None = None
    if settings.is_file():
        try:
            raw = json.loads(settings.read_text(encoding="utf-8")).get("cleanupPeriodDays")
            days = int(raw) if raw is not None else None
        except (OSError, ValueError, TypeError, AttributeError):
            days = None
    effective = CLAUDE_DEFAULT_CLEANUP_DAYS if days is None else days
    if effective < CLEANUP_MIN_DAYS:
        shown = f"{days}" if days is not None else f"unset (default ~{effective})"
        return Check(
            "cleanup_period",
            None,
            f"Claude Code deletes transcripts after {shown} days",
            f'Set "cleanupPeriodDays" to at least {CLEANUP_MIN_DAYS} (e.g. 365) in {settings} '
            "so transcripts survive until they are indexed.",
        )
    return Check("cleanup_period", True, f"cleanupPeriodDays = {effective}")


def _store(conn: sqlite3.Connection) -> list[Check]:
    out: list[Check] = []
    raw = repo.get_meta(conn, LAST_INGEST_KEY)
    if not raw:
        out.append(Check("bad_lines", None, "never indexed", "Run `worklens index backfill`."))
    else:
        meta = json.loads(raw)
        bad = int(meta.get("bad_lines", 0))
        at = str(meta.get("at", "?"))[:19]
        if bad:
            out.append(
                Check(
                    "bad_lines",
                    None,
                    f"{bad} malformed transcript lines skipped in the last ingest ({at})",
                    "Usually harmless (partially written lines).",
                )
            )
        else:
            out.append(Check("bad_lines", True, f"no malformed lines in the last ingest ({at})"))
    earliest = repo.earliest_ingested(conn)
    if earliest is None:
        out.append(
            Check("data_since", None, "no sessions indexed", "Run `worklens index backfill`.")
        )
    else:
        out.append(Check("data_since", True, f"data since {earliest.date().isoformat()}"))
    return out


def _consent(cfg: Config) -> Check:
    if consent_valid(cfg):
        return Check("consent", True, f"provider {cfg.llm.provider}")
    return Check(
        "consent",
        False,
        f"external provider {cfg.llm.provider} not confirmed",
        f"Run: worklens config set llm.provider {cfg.llm.provider}",
    )


def _linger() -> Check | None:
    if not sys.platform.startswith("linux"):
        return None
    name, _ = commands.installer()
    if name != "systemd":
        return None
    user = getpass.getuser()
    proc = run_cmd(["loginctl", "show-user", user, "-p", "Linger"])
    if proc is not None and proc.returncode == 0 and "Linger=yes" in (proc.stdout or ""):
        return Check("linger", True, "systemd linger enabled")
    return Check(
        "linger",
        None,
        "systemd linger is off: reports only run while you are logged in",
        f"Optional: loginctl enable-linger {user}",
    )


def _safe(name: str, fn: Callable[[], Check | None]) -> Check | None:
    try:
        return fn()
    except Exception as e:  # a broken check must not hide the others
        return Check(name, False, f"check failed: {type(e).__name__}", "")


def run_checks(
    cfg: Config, conn: sqlite3.Connection | None = None, *, config_error: str | None = None
) -> list[Check]:
    """All checks. ``config_error``: the config file failed to load and ``cfg`` is the
    default config; reported as a failed ``config_file`` check, the rest still run."""
    own = conn is None
    out: list[Check | None] = [
        _safe("claude_dir", lambda: _claude_dir(cfg)),
        _safe("claude_config_env", lambda: _claude_config_env(cfg)),
        _safe("claude_cli", lambda: _claude_cli(cfg)),
        _safe("git", _git),
        _safe("telegram", lambda: _telegram(cfg)),
        _safe("scheduler", _scheduler),
        _safe("config_file", lambda: _config_file(cfg, config_error)),
        _safe("cleanup_period", lambda: _cleanup_period(cfg)),
        _safe("consent", lambda: _consent(cfg)),
        _safe("linger", _linger),
    ]
    try:
        c = commands.open_store() if conn is None else conn
        try:
            out += _store(c)
        finally:
            if own:
                c.close()
    except Exception as e:
        out.append(Check("store", False, f"database unavailable: {type(e).__name__}"))
    return [c for c in out if c is not None]
