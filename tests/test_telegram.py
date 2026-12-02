from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest

from worklens.notify.telegram import NotifyError, TelegramClient

TOKEN = "123456789:" + "AAH-fake_token_for_tests_only_0123456789"
GH = "ghp_" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8"


def make(
    handler: Any, sleeps: list[float] | None = None, **kw: Any
) -> tuple[TelegramClient, list[httpx.Request]]:
    seen: list[httpx.Request] = []

    def h(req: httpx.Request) -> httpx.Response:
        seen.append(req)
        return handler(req)  # type: ignore[no-any-return]

    http = httpx.Client(transport=httpx.MockTransport(h))
    rec = sleeps if sleeps is not None else []
    return TelegramClient(TOKEN, http=http, sleep=rec.append, **kw), seen


def ok(result: Any = True) -> httpx.Response:
    return httpx.Response(200, json={"ok": True, "result": result})


def test_send_document_multipart(tmp_path: Path) -> None:
    pdf = tmp_path / "r.pdf"
    pdf.write_bytes(b"%PDF-1.4 hello")
    c, seen = make(lambda r: ok())
    c.send_document("42", pdf, "cap")
    req = seen[0]
    assert req.url.path == f"/bot{TOKEN}/sendDocument"
    body = req.read()
    assert b'name="document"; filename="r.pdf"' in body
    assert b"%PDF-1.4 hello" in body
    assert b'name="chat_id"' in body and b"42" in body
    assert b'name="caption"' in body and b"cap" in body
    assert b"parse_mode" not in body


def test_caption_truncated_and_redacted(tmp_path: Path) -> None:
    pdf = tmp_path / "r.pdf"
    pdf.write_bytes(b"x")
    c, seen = make(lambda r: ok())
    c.send_document("1", pdf, f"key {GH} " + "word " * 500)
    body = seen[0].read().decode()
    assert GH not in body
    cap = body.split('name="caption"')[1].split("\r\n\r\n", 1)[1].split("\r\n--")[0]
    assert len(cap) <= 1024 and cap.endswith("…")


def test_caption_redacted_then_truncated(tmp_path: Path) -> None:
    pdf = tmp_path / "r.pdf"
    pdf.write_bytes(b"x")
    for pad in range(1000, 1030):
        c, seen = make(lambda r: ok())
        c.send_document("1", pdf, "a" * pad + " " + GH + " tail" * 5)
        body = seen[0].read().decode()
        assert GH[:10] not in body
        assert "ghp_a1B2" not in body


def test_oversize_document_rejected(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pdf = tmp_path / "big.pdf"
    pdf.write_bytes(b"x")
    monkeypatch.setattr("worklens.notify.telegram.MAX_DOCUMENT_BYTES", 0)
    c, seen = make(lambda r: ok())
    with pytest.raises(NotifyError):
        c.send_document("1", pdf, "c")
    assert seen == []


def test_retry_on_429_then_success() -> None:
    n = {"i": 0}

    def h(r: httpx.Request) -> httpx.Response:
        n["i"] += 1
        if n["i"] == 1:
            return httpx.Response(
                429,
                json={"ok": False, "description": "slow", "parameters": {"retry_after": 7}},
            )
        return ok()

    sleeps: list[float] = []
    c, seen = make(h, sleeps)
    c.send_message("1", "hi")
    assert len(seen) == 2 and sleeps == [7]


def test_retry_after_capped() -> None:
    n = {"i": 0}

    def h(r: httpx.Request) -> httpx.Response:
        n["i"] += 1
        if n["i"] == 1:
            return httpx.Response(429, json={"ok": False, "parameters": {"retry_after": 9999}})
        return ok()

    sleeps: list[float] = []
    c, _ = make(h, sleeps)
    c.send_message("1", "hi")
    assert sleeps == [60]


def test_4xx_raises_without_retry() -> None:
    c, seen = make(lambda r: httpx.Response(400, json={"ok": False, "description": "bad chat"}))
    with pytest.raises(NotifyError, match="bad chat"):
        c.send_message("1", "hi")
    assert len(seen) == 1


def test_5xx_retried_then_raises_after_4_attempts() -> None:
    sleeps: list[float] = []
    c, seen = make(lambda r: httpx.Response(502, text="bad gateway"), sleeps)
    with pytest.raises(NotifyError) as ei:
        c.send_message("1", "hi")
    assert len(seen) == 4 and sleeps == [1, 2, 4]
    assert TOKEN not in str(ei.value)


def test_transport_error_message_has_no_token() -> None:
    def h(r: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError(f"boom {r.url}")

    c, seen = make(h)
    with pytest.raises(NotifyError) as ei:
        c.send_message("1", "hi")
    assert len(seen) == 4
    assert TOKEN not in str(ei.value) and "AAH-fake" not in repr(ei.value)
    assert ei.value.__cause__ is None and ei.value.__context__ is None


def test_token_not_in_exception_message() -> None:
    c, _ = make(lambda r: httpx.Response(401, json={"ok": False, "description": f"bad {TOKEN}"}))
    with pytest.raises(NotifyError) as ei:
        c.send_message("1", "hi")
    assert TOKEN not in str(ei.value)
    assert TOKEN not in repr(c) and TOKEN not in str(c)


def test_ok_false_raises() -> None:
    c, _ = make(lambda r: httpx.Response(200, json={"ok": False, "description": "nope"}))
    with pytest.raises(NotifyError, match="nope"):
        c.send_message("1", "hi")


def test_long_message_split() -> None:
    c, seen = make(lambda r: ok())
    text = "\n".join(f"line {i:04d} " + "x" * 90 for i in range(100))
    c.send_message("1", text)
    texts = [json.loads(r.read())["text"] for r in seen]
    assert len(texts) >= 3 and all(len(t) <= 4096 for t in texts)
    assert "".join(texts).replace("\n", "") == text.replace("\n", "")
    assert "parse_mode" not in json.loads(seen[0].read())


def test_message_redacted_with_options() -> None:
    c, seen = make(lambda r: ok(), redact_opts=(["PROJ-\\d+"], True))
    c.send_message("1", f"PROJ-12 a@b.com {GH}")
    t = json.loads(seen[0].read())["text"]
    assert "PROJ-12" not in t and "a@b.com" not in t and GH not in t


def test_get_me() -> None:
    c, _ = make(lambda r: ok({"username": "my_bot"}))
    assert c.get_me() == "my_bot"


def test_discover_chat_id_private_only() -> None:
    calls: list[dict[str, Any]] = []

    def h(r: httpx.Request) -> httpx.Response:
        calls.append(json.loads(r.read() or b"{}"))
        if len(calls) == 1:

            def upd(i: int, text: str, cid: int, typ: str, key: str = "message") -> dict[str, Any]:
                return {"update_id": i, key: {"text": text, "chat": {"id": cid, "type": typ}}}

            ups = [
                upd(1, "/start", -100, "group"),
                upd(2, "/start", 5, "private"),
                upd(3, "hello", 6, "private"),
                upd(4, "/start x", 7, "private"),
                upd(5, "/start", 8, "channel", "channel_post"),
            ]
            return ok(ups)
        return ok([])

    c, _ = make(h)
    assert c.discover_chat_id(timeout_s=5) == "7"
    assert all(call.get("timeout", 0) <= 30 for call in calls)


def test_discover_chat_id_timeout() -> None:
    t = {"now": 0.0}

    def clock() -> float:
        t["now"] += 10
        return t["now"]

    c, seen = make(lambda r: ok([]), clock=clock)
    assert c.discover_chat_id(timeout_s=35) is None
    assert 1 <= len(seen) <= 4
