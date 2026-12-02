"""Provider protocol, errors and the external-data consent texts (spec §6.7, A3)."""

from __future__ import annotations

import importlib
import unicodedata
from types import ModuleType
from typing import Any, Literal, Protocol

from worklens.redact import REDACTED, redact_text


class LLMError(Exception):
    """Any failure talking to an LLM provider. Messages never contain prompts or keys."""


class ConsentRequired(LLMError):
    """An external provider is configured but the user has not (re)confirmed consent."""


class ClaudeNotFound(LLMError):
    """No Claude Code CLI executable was found (PATH, usual locations or configured path)."""


class LLMProvider(Protocol):
    name: str

    def complete(
        self, system: str, user: str, *, json_schema: dict[str, Any] | None = None
    ) -> str: ...


EXTERNAL_WARNING_VI = (
    "⚠️ Nội dung tóm lược phiên làm việc (đã lọc bí mật) sẽ được gửi tới {target}. "
    "Dịch vụ này nằm ngoài Claude Code của bạn và có thể lưu trữ dữ liệu theo "
    'chính sách riêng. Gõ "dong y" để tiếp tục.'
)
EXTERNAL_WARNING_EN = (
    "⚠️ Your work-session summaries (secrets filtered) will be sent to {target}. "
    "This service is outside your Claude Code and may store data under its own "
    'policy. Type "I agree" to continue.'
)
CONFIRM_PHRASE: dict[str, str] = {"vi": "dong y", "en": "I agree"}


def confirmation_matches(text: str, lang: Literal["vi", "en"] | str) -> bool:
    """True when ``text`` is the confirmation phrase for ``lang`` (trimmed, case-insensitive).

    Vietnamese also accepts the accented spelling "đồng ý".
    """
    # NFC: Vietnamese IMEs may emit decomposed diacritics ("đồng ý" as base + combining).
    given = unicodedata.normalize("NFC", " ".join(text.split())).casefold()
    phrase = CONFIRM_PHRASE.get(lang)
    if phrase is None or not given:
        return False
    accepted = {phrase.casefold()}
    if lang == "vi":
        accepted.add("đồng ý".casefold())
    return given in accepted


def import_sdk(name: str) -> ModuleType:
    """Lazily import an optional SDK from the ``api`` extra."""
    try:
        return importlib.import_module(name)
    except ImportError as e:
        raise LLMError(
            f"The '{name}' package is not installed. Run: pip install 'worklens[api]'"
        ) from e


def safe_error_text(text: str, *, secrets: tuple[str | None, ...] = (), limit: int = 300) -> str:
    """Scrub known secrets, redact, and truncate text that goes into an error message."""
    for s in secrets:
        if s:
            text = text.replace(s, REDACTED)
    text = redact_text(text[: limit * 8])
    text = " ".join(text.split())
    return text[:limit] + ("…" if len(text) > limit else "")
