"""Optional external provider: Anthropic Messages API (requires the ``api`` extra)."""

from __future__ import annotations

from typing import Any

from worklens.config import Config
from worklens.llm.base import LLMError, import_sdk, safe_error_text
from worklens.secrets import get_secret

_MAX_TOKENS = 8000
# Pinned so consent ("anthropic", base_url=None) always means the official API: the SDK
# would otherwise honour ANTHROPIC_BASE_URL from the environment implicitly.
ANTHROPIC_BASE_URL = "https://api.anthropic.com"


class AnthropicProvider:
    """Send prompts to the Anthropic API. Only constructed after consent (see factory)."""

    name = "anthropic"

    def __init__(self, cfg: Config) -> None:
        self._cfg = cfg

    def complete(self, system: str, user: str, *, json_schema: dict[str, Any] | None = None) -> str:
        sdk: Any = import_sdk("anthropic")
        key = get_secret("anthropic_key", self._cfg)
        if not key:
            raise LLMError(
                "No Anthropic API key: set the ANTHROPIC_API_KEY environment variable, "
                "store it in the OS keyring, or set llm.anthropic.api_key."
            )
        try:
            client = sdk.Anthropic(api_key=key, base_url=ANTHROPIC_BASE_URL)
            resp = client.messages.create(
                model=self._cfg.llm.anthropic.model,
                max_tokens=_MAX_TOKENS,
                system=system,
                messages=[{"role": "user", "content": user}],
            )
            return "".join(
                block.text for block in resp.content if getattr(block, "type", None) == "text"
            )
        except Exception as e:
            detail = safe_error_text(str(e), secrets=(key,))
            raise LLMError(f"Anthropic API error ({type(e).__name__}): {detail}") from None
