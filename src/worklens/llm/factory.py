"""Provider selection with the external-data consent gate (spec A3)."""

from __future__ import annotations

import os
from datetime import UTC, datetime

from worklens.config import Config, Consent, consent_valid
from worklens.llm.anthropic_api import AnthropicProvider
from worklens.llm.base import ConsentRequired, LLMProvider
from worklens.llm.claude_cli import ClaudeCliProvider
from worklens.llm.openai_compat import OpenAICompatProvider


def consent_target(cfg: Config) -> tuple[str, str | None]:
    """(provider, base_url) that consent is bound to; base_url only for openai_compat."""
    provider = cfg.llm.provider
    base_url = cfg.llm.openai_compat.base_url if provider == "openai_compat" else None
    return provider, base_url


def record_consent(cfg: Config) -> Config:
    """Return a copy of ``cfg`` with consent for the current provider; caller saves it."""
    provider, base_url = consent_target(cfg)
    new = cfg.model_copy(deep=True)
    new.llm.external_consent = Consent(
        provider=provider, base_url=base_url, accepted_at=datetime.now(UTC)
    )
    return new


def get_provider(cfg: Config) -> LLMProvider:
    """Build the configured provider; external ones require matching consent.

    ``WORKLENS_FAKE_LLM=1`` returns the deterministic offline fake (tests only).
    """
    if os.environ.get("WORKLENS_FAKE_LLM") == "1":
        from worklens.llm._fake import FakeLLM

        return FakeLLM()
    provider, base_url = consent_target(cfg)
    if provider == "claude_cli":
        return ClaudeCliProvider(cfg)
    if not consent_valid(cfg):
        target = f"{provider} ({base_url})" if base_url else provider
        raise ConsentRequired(
            f"Sending data to the external LLM provider {target} has not been confirmed "
            "(or the provider/base_url changed). Run "
            f"`worklens config set llm.provider {provider}` to review the warning and confirm."
        )
    if provider == "anthropic":
        return AnthropicProvider(cfg)
    return OpenAICompatProvider(cfg)
