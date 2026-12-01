"""LLM providers: Claude Code CLI (default) and consent-gated external APIs."""

from worklens.llm.base import (
    CONFIRM_PHRASE,
    EXTERNAL_WARNING_EN,
    EXTERNAL_WARNING_VI,
    ConsentRequired,
    LLMError,
    LLMProvider,
    confirmation_matches,
)
from worklens.llm.factory import consent_target, get_provider, record_consent

__all__ = [
    "CONFIRM_PHRASE",
    "EXTERNAL_WARNING_EN",
    "EXTERNAL_WARNING_VI",
    "ConsentRequired",
    "LLMError",
    "LLMProvider",
    "confirmation_matches",
    "consent_target",
    "get_provider",
    "record_consent",
]
