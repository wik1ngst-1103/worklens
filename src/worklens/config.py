"""Typed configuration, filesystem paths and TOML persistence for WorkLens."""

from __future__ import annotations

import os
import re
import sys
import tempfile
import tomllib
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

import platformdirs
import tomli_w
from pydantic import BaseModel, Field, field_validator

_HHMM = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
_WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


def _now_utc() -> datetime:
    return datetime.now(UTC)


class ScheduleConfig(BaseModel):
    name: str
    period: Literal["day", "week", "month", "year"]
    at: str = "08:30"
    weekday: str | None = None
    day: int | None = None
    month: int | None = None
    projects: list[str] = Field(default_factory=list)
    enabled: bool = True
    created_at: datetime = Field(default_factory=_now_utc)

    @field_validator("at")
    @classmethod
    def _check_at(cls, v: str) -> str:
        if not _HHMM.match(v):
            raise ValueError("at must be HH:MM (24h)")
        return v

    @field_validator("weekday")
    @classmethod
    def _check_weekday(cls, v: str | None) -> str | None:
        if v is not None and v not in _WEEKDAYS:
            raise ValueError("weekday must be one of mon..sun")
        return v


def _default_schedules() -> list[ScheduleConfig]:
    return [ScheduleConfig(name="weekly", period="week", at="08:30", weekday="mon")]


class ReportSections(BaseModel):
    blockers: bool = True
    next_steps: bool = True
    appendix: bool = False


class ReportConfig(BaseModel):
    language: Literal["vi", "en"] = "vi"
    author: str = ""
    output_dir: str | None = None
    sections: ReportSections = Field(default_factory=ReportSections)


class TimeConfig(BaseModel):
    idle_gap_minutes: int = 15
    tail_minutes: int = 2
    timezone: str | None = None


class ProjectsConfig(BaseModel):
    aliases: dict[str, str] = Field(default_factory=dict)
    deny_projects: list[str] = Field(default_factory=list)


class GitConfig(BaseModel):
    author_emails: list[str] = Field(default_factory=list)


class ClaudeCliCfg(BaseModel):
    path: str | None = None
    command: list[str] | None = None
    model: str | None = None
    timeout_s: int = 600


class AnthropicCfg(BaseModel):
    model: str = "claude-sonnet-5-5"
    api_key: str | None = None


class OpenAICfg(BaseModel):
    base_url: str = "https://api.openai.com/v1"
    model: str = ""
    api_key: str | None = None


class Consent(BaseModel):
    provider: str
    base_url: str | None = None
    accepted_at: datetime


class LLMConfig(BaseModel):
    provider: Literal["claude_cli", "anthropic", "openai_compat"] = "claude_cli"
    claude_cli: ClaudeCliCfg = Field(default_factory=ClaudeCliCfg)
    anthropic: AnthropicCfg = Field(default_factory=AnthropicCfg)
    openai_compat: OpenAICfg = Field(default_factory=OpenAICfg)
    external_consent: Consent | None = None
    budget_tokens: int = 60000


class TelegramConfig(BaseModel):
    bot_token: str | None = None
    chat_id: str | None = None


class NotifyConfig(BaseModel):
    send_empty: bool = True


class RedactConfig(BaseModel):
    extra_patterns: list[str] = Field(default_factory=list)
    redact_emails: bool = False


class Config(BaseModel):
    claude_dir: str | None = None
    report: ReportConfig = Field(default_factory=ReportConfig)
    time: TimeConfig = Field(default_factory=TimeConfig)
    projects: ProjectsConfig = Field(default_factory=ProjectsConfig)
    git: GitConfig = Field(default_factory=GitConfig)
    llm: LLMConfig = Field(default_factory=LLMConfig)
    telegram: TelegramConfig = Field(default_factory=TelegramConfig)
    notify: NotifyConfig = Field(default_factory=NotifyConfig)
    redact: RedactConfig = Field(default_factory=RedactConfig)
    schedules: list[ScheduleConfig] = Field(default_factory=_default_schedules)
    catch_up_max: int = 4


def config_path() -> Path:
    """``$WORKLENS_CONFIG_DIR/config.toml`` when set, else the platform config dir."""
    override = os.environ.get("WORKLENS_CONFIG_DIR")
    base = Path(override) if override else Path(platformdirs.user_config_dir("worklens"))
    return base / "config.toml"


def data_dir() -> Path:
    """``$WORKLENS_DATA_DIR`` when set, else the platform data dir (DB, logs, run lock)."""
    override = os.environ.get("WORKLENS_DATA_DIR")
    return Path(override) if override else Path(platformdirs.user_data_dir("worklens"))


def default_output_dir(cfg: Config) -> Path:
    """Report output directory: ``report.output_dir`` or ``<user documents>/WorkLens``."""
    if cfg.report.output_dir:
        return Path(cfg.report.output_dir)
    return Path(platformdirs.user_documents_dir()) / "WorkLens"


def claude_projects_dir(cfg: Config) -> Path:
    """Locate Claude Code's transcript directory.

    Order: ``cfg.claude_dir`` (its ``projects`` subdir when present, else itself)
    -> ``$CLAUDE_CONFIG_DIR/projects`` -> ``~/.claude/projects``.
    """
    if cfg.claude_dir:
        base = Path(cfg.claude_dir).expanduser()
        sub = base / "projects"
        return sub if sub.is_dir() else base
    env = os.environ.get("CLAUDE_CONFIG_DIR")
    if env:
        return Path(env).expanduser() / "projects"
    return Path.home() / ".claude" / "projects"


def load_config(path: Path | None = None) -> Config:
    p = path or config_path()
    if not p.exists():
        return Config()
    with p.open("rb") as f:
        return Config.model_validate(tomllib.load(f))


def _prune(value: Any) -> Any:
    """Drop None values recursively (TOML cannot encode them)."""
    if isinstance(value, dict):
        return {k: _prune(v) for k, v in value.items() if v is not None}
    if isinstance(value, list):
        return [_prune(v) for v in value if v is not None]
    return value


def save_config(cfg: Config, path: Path | None = None) -> None:
    """Atomically write the config as TOML (mode 0600 on POSIX)."""
    p = path or config_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    data = _prune(cfg.model_dump(mode="python"))
    fd, tmp = tempfile.mkstemp(dir=p.parent, prefix=".config-", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as f:
            tomli_w.dump(data, f)
        if sys.platform != "win32":
            os.chmod(tmp, 0o600)
        os.replace(tmp, p)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def consent_valid(cfg: Config) -> bool:
    """True for ``claude_cli``; otherwise consent must match provider and base_url."""
    llm = cfg.llm
    if llm.provider == "claude_cli":
        return True
    consent = llm.external_consent
    if consent is None or consent.provider != llm.provider:
        return False
    current = llm.openai_compat.base_url if llm.provider == "openai_compat" else None
    return consent.base_url == current
