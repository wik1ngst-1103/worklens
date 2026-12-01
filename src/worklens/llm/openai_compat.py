"""Optional external provider: any OpenAI-compatible chat API (OpenAI, OpenRouter, Ollama...)."""

from __future__ import annotations

from typing import Any
from urllib.parse import urlparse

from worklens.config import Config
from worklens.llm.base import LLMError, import_sdk, safe_error_text
from worklens.secrets import get_secret


class OpenAICompatProvider:
    """Chat completions via the official ``openai`` SDK. Only constructed after consent."""

    name = "openai_compat"

    def __init__(self, cfg: Config) -> None:
        self._cfg = cfg

    def complete(self, system: str, user: str, *, json_schema: dict[str, Any] | None = None) -> str:
        sdk: Any = import_sdk("openai")
        oc = self._cfg.llm.openai_compat
        if not oc.model:
            raise LLMError("No model configured: set llm.openai_compat.model.")
        key = get_secret("openai_key", self._cfg)
        kwargs: dict[str, Any] = {
            "model": oc.model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
        }
        if json_schema is not None and urlparse(oc.base_url).hostname == "api.openai.com":
            kwargs["response_format"] = {"type": "json_object"}
        try:
            # Local servers such as Ollama accept any key.
            client = sdk.OpenAI(base_url=oc.base_url, api_key=key or "not-needed")
            resp = client.chat.completions.create(**kwargs)
            content = resp.choices[0].message.content
        except Exception as e:
            detail = safe_error_text(str(e), secrets=(key,))
            raise LLMError(f"OpenAI-compatible API error ({type(e).__name__}): {detail}") from None
        if not isinstance(content, str):
            raise LLMError("OpenAI-compatible API returned no text content")
        return content
