"""LLM providers: Claude Code CLI (default) and consent-gated external APIs."""

from worklens.llm.base import (
    CONFIRM_PHRASE,
    EXTERNAL_WARNING_EN,
    EXTERNAL_WARNING_VI,
    ClaudeNotFound,
    ConsentRequired,
    LLMError,
    LLMProvider,
    confirmation_matches,
)
from worklens.llm.claude_cli import common_locations, locate_claude, resolve_claude_command
from worklens.llm.factory import consent_target, get_provider, record_consent

__all__ = [
    "CONFIRM_PHRASE",
    "EXTERNAL_WARNING_EN",
    "EXTERNAL_WARNING_VI",
    "ClaudeNotFound",
    "ConsentRequired",
    "LLMError",
    "LLMProvider",
    "common_locations",
    "confirmation_matches",
    "consent_target",
    "get_provider",
    "locate_claude",
    "record_consent",
    "resolve_claude_command",
]
