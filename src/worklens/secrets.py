"""Secret lookup/storage: environment -> OS keyring -> config file fallback."""

from __future__ import annotations

import os
from typing import Literal

import keyring

from worklens.config import Config

SecretName = Literal["telegram_token", "anthropic_key", "openai_key"]

_SERVICE = "worklens"
_ENV: dict[str, str] = {
    "telegram_token": "WORKLENS_TELEGRAM_TOKEN",
    "anthropic_key": "ANTHROPIC_API_KEY",
    "openai_key": "WORKLENS_OPENAI_API_KEY",
}


def _file_value(name: SecretName, cfg: Config) -> str | None:
    if name == "telegram_token":
        return cfg.telegram.bot_token
    if name == "anthropic_key":
        return cfg.llm.anthropic.api_key
    return cfg.llm.openai_compat.api_key


def _set_file_value(name: SecretName, value: str, cfg: Config) -> None:
    if name == "telegram_token":
        cfg.telegram.bot_token = value
    elif name == "anthropic_key":
        cfg.llm.anthropic.api_key = value
    else:
        cfg.llm.openai_compat.api_key = value


def get_secret(name: SecretName, cfg: Config) -> str | None:
    """Return env var, else keyring entry, else config-file value (never raises)."""
    env = os.environ.get(_ENV[name])
    if env:
        return env
    try:
        stored = keyring.get_password(_SERVICE, name)
    except Exception:
        stored = None
    if stored:
        return stored
    return _file_value(name, cfg)


def set_secret(name: SecretName, value: str, cfg: Config) -> Literal["keyring", "file"]:
    """Store a secret in the keyring, falling back to the in-memory ``cfg`` field.

    On "file" the value is only set on ``cfg``; the CALLER must call ``save_config``
    to persist it. On "keyring" ``cfg`` is not modified.
    """
    try:
        keyring.set_password(_SERVICE, name, value)
        return "keyring"
    except Exception:
        _set_file_value(name, value, cfg)
        return "file"


def secret_source(name: SecretName, cfg: Config) -> Literal["env", "keyring", "file"] | None:
    """Where ``get_secret`` would find ``name`` (None = not set). Never returns the value."""
    if os.environ.get(_ENV[name]):
        return "env"
    try:
        if keyring.get_password(_SERVICE, name):
            return "keyring"
    except Exception:
        pass
    return "file" if _file_value(name, cfg) else None
