"""Telegram Bot API client (private-chat notifier).

Security notes: the bot token is part of every request URL, so error messages are always
built by hand (never from httpx exception strings) and httpx errors are re-raised with
``from None``. Everything leaving the machine passes through ``redact_text``. Messages are
sent as plain text (no ``parse_mode``) so user/LLM text cannot break formatting.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import httpx

from worklens.redact import redact_text

log = logging.getLogger(__name__)

MAX_DOCUMENT_BYTES = 50 * 1024 * 1024
CAPTION_LIMIT = 1024
MESSAGE_LIMIT = 4096
MAX_RETRIES = 3
BACKOFF_S = (1.0, 2.0, 4.0)
RETRY_AFTER_CAP_S = 60.0
_ELLIPSIS = "…"


class NotifyError(Exception):
    """Telegram delivery failed. Messages never contain the bot token."""


class TelegramClient:
    def __init__(
        self,
        token: str,
        *,
        http: httpx.Client | None = None,
        redact_opts: tuple[Sequence[str], bool] | None = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._token = token
        self._http = http if http is not None else httpx.Client()
        self._extra, self._emails = redact_opts if redact_opts is not None else ((), False)
        self._sleep = sleep
        self._clock = clock

    def __repr__(self) -> str:
        return "TelegramClient(token=***)"

    __str__ = __repr__

    # -- helpers ------------------------------------------------------------------------

    def _redact(self, text: str) -> str:
        out = redact_text(text, extra_patterns=self._extra, redact_emails=self._emails)
        return out.replace(self._token, "[REDACTED]") if self._token else out

    def _call(
        self,
        method: str,
        *,
        json: dict[str, Any] | None = None,
        data: dict[str, str] | None = None,
        files: dict[str, tuple[str, bytes, str]] | None = None,
        read_timeout: float = 60.0,
    ) -> Any:
        url = f"https://api.telegram.org/bot{self._token}/{method}"
        timeout = httpx.Timeout(connect=10.0, read=read_timeout, write=read_timeout, pool=10.0)
        last = "unknown error"
        for attempt in range(MAX_RETRIES + 1):
            delay = BACKOFF_S[attempt] if attempt < MAX_RETRIES else 0.0
            try:
                resp = self._http.post(url, json=json, data=data, files=files, timeout=timeout)
            except httpx.HTTPError as exc:
                last = f"network error ({type(exc).__name__})"
                log.warning("telegram %s: %s", method, last)
            else:
                status = resp.status_code
                payload = _parse(resp)
                desc = self._redact(str(payload.get("description", ""))) if payload else ""
                if status == 429 or status >= 500:
                    last = f"HTTP {status}" + (f": {desc}" if desc else "")
                    log.warning("telegram %s: HTTP %d", method, status)
                    if status == 429:
                        params = payload.get("parameters") if payload else None
                        ra = params.get("retry_after") if isinstance(params, dict) else None
                        if isinstance(ra, int | float) and not isinstance(ra, bool):
                            delay = min(float(ra), RETRY_AFTER_CAP_S)
                elif status >= 400:
                    raise NotifyError(f"Telegram {method} failed: HTTP {status}: {desc}")
                else:
                    if not payload or payload.get("ok") is not True:
                        raise NotifyError(f"Telegram {method} failed: {desc or 'ok=false'}")
                    return payload.get("result")
            if attempt < MAX_RETRIES:
                self._sleep(delay)
        raise NotifyError(f"Telegram {method} failed after {MAX_RETRIES + 1} attempts: {last}")

    # -- public API ---------------------------------------------------------------------

    def get_me(self) -> str:
        result = self._call("getMe")
        username = result.get("username") if isinstance(result, dict) else None
        if not isinstance(username, str):
            raise NotifyError("Telegram getMe returned no username")
        return username

    def send_document(self, chat_id: str, path: Path, caption: str) -> None:
        if path.stat().st_size > MAX_DOCUMENT_BYTES:
            raise NotifyError(f"{path.name} exceeds the 50 MB Telegram Bot API limit")
        cap = self._redact(caption)
        if len(cap) > CAPTION_LIMIT:
            cap = cap[: CAPTION_LIMIT - 1] + _ELLIPSIS
        self._call(
            "sendDocument",
            data={"chat_id": str(chat_id), "caption": cap},
            files={"document": (path.name, path.read_bytes(), "application/pdf")},
            read_timeout=120.0,
        )

    def send_message(self, chat_id: str, text: str) -> None:
        for chunk in _split(self._redact(text), MESSAGE_LIMIT):
            self._call("sendMessage", json={"chat_id": str(chat_id), "text": chunk})

    def discover_chat_id(self, timeout_s: int = 120) -> str | None:
        deadline = self._clock() + timeout_s
        offset: int | None = None
        while True:
            remaining = deadline - self._clock()
            if remaining <= 0:
                return None
            body: dict[str, Any] = {
                "timeout": max(1, min(30, int(remaining))),
                "allowed_updates": ["message"],
            }
            if offset is not None:
                body["offset"] = offset
            updates = self._call("getUpdates", json=body, read_timeout=60.0)
            found: str | None = None
            for upd in updates if isinstance(updates, list) else []:
                if not isinstance(upd, dict):
                    continue
                uid = upd.get("update_id")
                if isinstance(uid, int):
                    offset = max(offset or 0, uid + 1)
                msg = upd.get("message")
                if not isinstance(msg, dict):
                    continue
                chat = msg.get("chat")
                text = msg.get("text")
                if (
                    isinstance(chat, dict)
                    and chat.get("type") == "private"
                    and isinstance(text, str)
                    and text.startswith("/start")
                    and "id" in chat
                ):
                    found = str(chat["id"])
            if found is not None:
                return found


def _parse(resp: httpx.Response) -> dict[str, Any]:
    try:
        data = resp.json()
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def _split(text: str, limit: int) -> list[str]:
    if not text:
        return [""]
    chunks: list[str] = []
    while len(text) > limit:
        cut = text.rfind("\n", 0, limit) + 1  # include the newline; 0 -> hard cut
        if cut <= 0:
            cut = limit
        chunks.append(text[:cut])
        text = text[cut:]
    if text:
        chunks.append(text)
    return chunks
