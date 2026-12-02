import os
import sys
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path

import keyring
import keyring.backends.fail
import pytest
from keyring.backend import KeyringBackend

from worklens.config import (
    Config,
    Consent,
    ScheduleConfig,
    claude_projects_dir,
    config_path,
    consent_valid,
    data_dir,
    default_output_dir,
    load_config,
    save_config,
)
from worklens.secrets import get_secret, set_secret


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


@pytest.fixture(autouse=True)
def _isolate(monkeypatch: pytest.MonkeyPatch) -> Iterator[MemoryKeyring]:
    for var in (
        "WORKLENS_TELEGRAM_TOKEN",
        "ANTHROPIC_API_KEY",
        "WORKLENS_OPENAI_API_KEY",
        "CLAUDE_CONFIG_DIR",
    ):
        monkeypatch.delenv(var, raising=False)
    previous = keyring.get_keyring()
    mem = MemoryKeyring()
    keyring.set_keyring(mem)
    yield mem
    keyring.set_keyring(previous)


def test_defaults_match_spec() -> None:
    cfg = Config()
    assert cfg.time.idle_gap_minutes == 15
    assert cfg.time.tail_minutes == 2
    assert cfg.time.timezone is None
    assert cfg.catch_up_max == 4
    assert cfg.report.language == "vi"
    assert cfg.report.sections.blockers is True
    assert cfg.report.sections.next_steps is True
    assert cfg.report.sections.appendix is False
    assert cfg.notify.send_empty is True
    assert cfg.llm.provider == "claude_cli"
    assert cfg.llm.budget_tokens == 60000
    assert cfg.llm.claude_cli.timeout_s == 600
    assert cfg.llm.anthropic.model == "claude-sonnet-5-5"
    assert cfg.redact.extra_patterns == []
    assert cfg.projects.deny_projects == []
    assert len(cfg.schedules) == 1
    s = cfg.schedules[0]
    got = (s.name, s.period, s.weekday, s.at, s.enabled)
    assert got == ("weekly", "week", "mon", "08:30", True)
    assert s.created_at.tzinfo is not None
    assert s.created_at.utcoffset() == UTC.utcoffset(None)


def test_schedule_validation() -> None:
    now = datetime.now(UTC)
    with pytest.raises(ValueError):
        ScheduleConfig(name="x", period="week", at="25:00", created_at=now)
    with pytest.raises(ValueError):
        ScheduleConfig(name="x", period="week", at="8:30", created_at=now)
    with pytest.raises(ValueError):
        ScheduleConfig(name="x", period="week", at="08:30", weekday="funday", created_at=now)


def test_roundtrip_toml(tmp_path: Path) -> None:
    path = tmp_path / "sub" / "config.toml"
    cfg = Config()
    cfg.claude_dir = str(tmp_path / "claude")
    cfg.report.author = "Sơn"
    cfg.projects.aliases = {"a": "b"}
    cfg.llm.provider = "openai_compat"
    cfg.llm.openai_compat.base_url = "http://localhost:11434/v1"
    cfg.llm.external_consent = Consent(
        provider="openai_compat",
        base_url="http://localhost:11434/v1",
        accepted_at=datetime(2026, 12, 1, 1, 2, 3, tzinfo=UTC),
    )
    save_config(cfg, path)
    loaded = load_config(path)
    assert loaded == cfg
    assert loaded.telegram.bot_token is None


def test_load_missing_returns_defaults(tmp_path: Path) -> None:
    cfg = load_config(tmp_path / "nope.toml")
    assert cfg.catch_up_max == 4


def test_claude_dir_env_override(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "envdir"))
    assert claude_projects_dir(Config()) == tmp_path / "envdir" / "projects"


def test_claude_dir_default(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    assert claude_projects_dir(Config()) == tmp_path / ".claude" / "projects"


def test_claude_dir_config_shapes(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "ignored"))
    with_projects = tmp_path / "a"
    (with_projects / "projects").mkdir(parents=True)
    assert claude_projects_dir(Config(claude_dir=str(with_projects))) == with_projects / "projects"
    direct = tmp_path / "b"
    direct.mkdir()
    assert claude_projects_dir(Config(claude_dir=str(direct))) == direct


def test_paths_use_platformdirs() -> None:
    assert config_path().name == "config.toml"
    assert "worklens" in str(config_path())
    assert isinstance(data_dir(), Path)
    assert default_output_dir(Config()).name == "WorkLens"
    assert default_output_dir(Config(report={"output_dir": "/x/y"})) == Path("/x/y")  # type: ignore[arg-type]


def test_consent_invalidated_when_base_url_changes() -> None:
    cfg = Config()
    assert consent_valid(cfg)  # claude_cli
    cfg.llm.provider = "openai_compat"
    cfg.llm.openai_compat.base_url = "https://a.example/v1"
    assert not consent_valid(cfg)
    cfg.llm.external_consent = Consent(
        provider="openai_compat", base_url="https://a.example/v1", accepted_at=datetime.now(UTC)
    )
    assert consent_valid(cfg)
    cfg.llm.openai_compat.base_url = "https://b.example/v1"
    assert not consent_valid(cfg)


def test_consent_anthropic_and_provider_mismatch() -> None:
    cfg = Config()
    cfg.llm.provider = "anthropic"
    cfg.llm.external_consent = Consent(
        provider="anthropic", base_url=None, accepted_at=datetime.now(UTC)
    )
    assert consent_valid(cfg)
    cfg.llm.provider = "openai_compat"
    assert not consent_valid(cfg)


def test_env_secret_wins_over_file(monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = Config()
    cfg.telegram.bot_token = "file-token"
    assert get_secret("telegram_token", cfg) == "file-token"
    monkeypatch.setenv("WORKLENS_TELEGRAM_TOKEN", "env-token")
    assert get_secret("telegram_token", cfg) == "env-token"
    monkeypatch.setenv("ANTHROPIC_API_KEY", "ak")
    monkeypatch.setenv("WORKLENS_OPENAI_API_KEY", "ok")
    assert get_secret("anthropic_key", cfg) == "ak"
    assert get_secret("openai_key", cfg) == "ok"


def test_keyring_used_and_beats_file(_isolate: MemoryKeyring) -> None:
    cfg = Config()
    cfg.telegram.bot_token = "file-token"
    assert set_secret("telegram_token", "kr-token", cfg) == "keyring"
    assert _isolate.store[("worklens", "telegram_token")] == "kr-token"
    assert get_secret("telegram_token", cfg) == "kr-token"
    assert cfg.telegram.bot_token == "file-token"  # untouched


def test_set_secret_falls_back_to_file_without_backend() -> None:
    keyring.set_keyring(keyring.backends.fail.Keyring())
    cfg = Config()
    assert set_secret("anthropic_key", "v", cfg) == "file"
    assert cfg.llm.anthropic.api_key == "v"
    assert set_secret("openai_key", "w", cfg) == "file"
    assert cfg.llm.openai_compat.api_key == "w"
    assert get_secret("anthropic_key", cfg) == "v"  # no crash on failing keyring


def test_get_secret_survives_keyring_exception(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*_a: object, **_k: object) -> str:
        raise RuntimeError("dbus down")

    monkeypatch.setattr(keyring, "get_password", boom)
    monkeypatch.setattr(keyring, "set_password", boom)
    cfg = Config()
    cfg.telegram.bot_token = "f"
    assert get_secret("telegram_token", cfg) == "f"
    assert set_secret("telegram_token", "g", cfg) == "file"
    assert cfg.telegram.bot_token == "g"


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX modes only")
def test_saved_config_mode_600(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    save_config(Config(), path)
    assert (os.stat(path).st_mode & 0o777) == 0o600
    assert [p.name for p in tmp_path.iterdir()] == ["config.toml"]


def test_roundtrip_anthropic_consent_without_base_url(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    cfg = Config()
    cfg.llm.provider = "anthropic"
    cfg.llm.external_consent = Consent(
        provider="anthropic", base_url=None, accepted_at=datetime(2026, 12, 1, tzinfo=UTC)
    )
    save_config(cfg, path)
    loaded = load_config(path)
    assert loaded == cfg
    assert consent_valid(loaded)


def test_env_dir_overrides(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("WORKLENS_CONFIG_DIR", str(tmp_path / "cfg"))
    monkeypatch.setenv("WORKLENS_DATA_DIR", str(tmp_path / "data"))
    assert config_path() == tmp_path / "cfg" / "config.toml"
    assert data_dir() == tmp_path / "data"
    monkeypatch.setenv("WORKLENS_CONFIG_DIR", "")
    monkeypatch.delenv("WORKLENS_DATA_DIR")
    assert config_path().name == "config.toml" and config_path().parent != tmp_path / "cfg"
    assert data_dir() != tmp_path / "data"


def test_claude_dir_expands_user(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    (tmp_path / "cc" / "projects").mkdir(parents=True)
    assert claude_projects_dir(Config(claude_dir="~/cc")) == tmp_path / "cc" / "projects"
