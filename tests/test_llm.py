import json
import shutil
import subprocess
import sys
import types
import unicodedata
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from worklens.config import Config, Consent, consent_valid
from worklens.llm import (
    CONFIRM_PHRASE,
    EXTERNAL_WARNING_EN,
    EXTERNAL_WARNING_VI,
    ConsentRequired,
    LLMError,
    confirmation_matches,
    get_provider,
    record_consent,
)
from worklens.llm import claude_cli as claude_cli_mod
from worklens.llm.anthropic_api import AnthropicProvider
from worklens.llm.claude_cli import ClaudeCliProvider
from worklens.llm.openai_compat import OpenAICompatProvider


class FakeRun:
    """Records subprocess.run calls and returns a canned CompletedProcess."""

    def __init__(self, stdout: str = "", stderr: str = "", returncode: int = 0) -> None:
        self.stdout = stdout
        self.stderr = stderr
        self.returncode = returncode
        self.calls: list[dict[str, Any]] = []

    def __call__(self, args: str | list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        cwd = kwargs.get("cwd")
        self.calls.append(
            {
                "args": args if isinstance(args, str) else list(args),
                "cwd_empty": cwd is not None and not any(Path(cwd).iterdir()),
                **kwargs,
            }
        )
        return subprocess.CompletedProcess(args, self.returncode, self.stdout, self.stderr)


def _ok(result: str = '{"ok":1}') -> str:
    return json.dumps({"type": "result", "subtype": "success", "result": result, "is_error": False})


def _cli_cfg(tmp_path: Path, model: str | None = None) -> Config:
    exe = tmp_path / "claude"
    exe.write_text("")
    cfg = Config()
    cfg.llm.claude_cli.path = str(exe)
    cfg.llm.claude_cli.model = model
    cfg.llm.claude_cli.timeout_s = 42
    return cfg


@pytest.fixture(autouse=True)
def _posix_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(claude_cli_mod, "_is_windows", lambda: False)


# --- claude_cli -------------------------------------------------------------


def test_claude_cli_builds_args_and_parses_result(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = FakeRun(stdout=_ok())
    monkeypatch.setattr(subprocess, "run", fake)
    cfg = _cli_cfg(tmp_path, model="sonnet")

    out = ClaudeCliProvider(cfg).complete("SYS", "USER")

    assert out == '{"ok":1}'
    call = fake.calls[0]
    args = call["args"]
    assert args[0] == cfg.llm.claude_cli.path
    assert args[1:4] == ["-p", "--output-format", "json"]
    assert args[args.index("--model") + 1] == "sonnet"
    assert args[args.index("--system-prompt") + 1] == "SYS"
    assert call["input"] == "USER"
    assert call["timeout"] == 42
    assert call["cwd_empty"] is True
    assert call["capture_output"] is True
    assert call["env"]["NO_COLOR"] == "1"


def test_claude_cli_flags_include_no_session_persistence_and_no_tools(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = FakeRun(stdout=_ok())
    monkeypatch.setattr(subprocess, "run", fake)
    ClaudeCliProvider(_cli_cfg(tmp_path)).complete("s", "u")
    args = fake.calls[0]["args"]
    assert "--no-session-persistence" in args
    assert args[args.index("--tools") + 1] == ""
    assert "--strict-mcp-config" in args
    assert "--safe-mode" in args
    assert "--bare" not in args
    assert "--model" not in args


def test_claude_cli_long_system_prompt_goes_to_stdin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = FakeRun(stdout=_ok())
    monkeypatch.setattr(subprocess, "run", fake)
    system = "x" * 9000
    ClaudeCliProvider(_cli_cfg(tmp_path)).complete(system, "USER")
    call = fake.calls[0]
    assert "--system-prompt" not in call["args"]
    assert call["input"].startswith(system)
    assert call["input"].endswith("USER")


def test_claude_cli_error_raises(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = _cli_cfg(tmp_path)
    monkeypatch.setattr(
        subprocess,
        "run",
        FakeRun(stdout=json.dumps({"type": "result", "result": "Not logged in", "is_error": True})),
    )
    with pytest.raises(LLMError, match="Not logged in"):
        ClaudeCliProvider(cfg).complete("s", "u")

    monkeypatch.setattr(subprocess, "run", FakeRun(stdout="", stderr="boom", returncode=2))
    with pytest.raises(LLMError, match=r"exit code 2.*boom"):
        ClaudeCliProvider(cfg).complete("s", "u")

    # empty stderr: stdout (model output) is never echoed, only summarised
    monkeypatch.setattr(subprocess, "run", FakeRun(stdout="model said SECRETISH", returncode=1))
    with pytest.raises(LLMError) as ei:
        ClaudeCliProvider(cfg).complete("s", "u")
    assert "SECRETISH" not in str(ei.value) and "stdout: 20 bytes" in str(ei.value)

    out = json.dumps({"type": "result", "subtype": "success", "is_error": False, "result": "X1"})
    monkeypatch.setattr(subprocess, "run", FakeRun(stdout=out, returncode=1))
    with pytest.raises(LLMError) as ei:
        ClaudeCliProvider(cfg).complete("s", "u")
    assert "X1" not in str(ei.value) and "subtype='success'" in str(ei.value)

    err = json.dumps({"type": "result", "is_error": True, "result": "Invalid API key"})
    monkeypatch.setattr(subprocess, "run", FakeRun(stdout=err, returncode=1))
    with pytest.raises(LLMError, match="Invalid API key"):
        ClaudeCliProvider(cfg).complete("s", "u")

    long_err = json.dumps({"type": "result", "is_error": True, "result": "Y" * 300})
    monkeypatch.setattr(subprocess, "run", FakeRun(stdout=long_err, returncode=1))
    with pytest.raises(LLMError) as ei:
        ClaudeCliProvider(cfg).complete("s", "u")
    assert "YYY" not in str(ei.value)

    monkeypatch.setattr(subprocess, "run", FakeRun(stdout="not json"))
    with pytest.raises(LLMError, match="JSON"):
        ClaudeCliProvider(cfg).complete("s", "u")

    monkeypatch.setattr(subprocess, "run", FakeRun(stdout=json.dumps({"type": "result"})))
    with pytest.raises(LLMError, match="result"):
        ClaudeCliProvider(cfg).complete("s", "u")


def test_claude_cli_timeout_raises(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(args: list[str], **kwargs: Any) -> Any:
        raise subprocess.TimeoutExpired(args, kwargs["timeout"])

    monkeypatch.setattr(subprocess, "run", boom)
    with pytest.raises(LLMError, match=r"timed out after 42"):
        ClaudeCliProvider(_cli_cfg(tmp_path)).complete("s", "u")


def test_claude_cli_oserror_raises(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(args: list[str], **kwargs: Any) -> Any:
        raise PermissionError("denied")

    monkeypatch.setattr(subprocess, "run", boom)
    with pytest.raises(LLMError, match="denied"):
        ClaudeCliProvider(_cli_cfg(tmp_path)).complete("s", "u")


def test_stderr_redacted_in_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    secret = "sk-ant-api03-" + "A" * 40
    monkeypatch.setattr(
        subprocess,
        "run",
        FakeRun(stderr=f"failed with key {secret} " + "z" * 1000, returncode=1),
    )
    with pytest.raises(LLMError) as ei:
        ClaudeCliProvider(_cli_cfg(tmp_path)).complete("s", "u")
    msg = str(ei.value)
    assert secret not in msg
    assert "[REDACTED]" in msg
    assert len(msg) < 500


def test_claude_not_found_message_mentions_config_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(shutil, "which", lambda name: None)
    monkeypatch.setattr(claude_cli_mod, "_common_locations", lambda: [tmp_path / "nope"])
    with pytest.raises(LLMError) as ei:
        ClaudeCliProvider(Config()).complete("s", "u")
    msg = str(ei.value)
    assert "llm.claude_cli.path" in msg
    assert "PATH" in msg


def test_configured_path_missing_raises(tmp_path: Path) -> None:
    cfg = Config()
    cfg.llm.claude_cli.path = str(tmp_path / "missing-claude")
    with pytest.raises(LLMError, match="llm.claude_cli.path"):
        ClaudeCliProvider(cfg).complete("s", "u")


def test_claude_not_found_is_a_typed_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from worklens.llm import ClaudeNotFound, locate_claude

    monkeypatch.setattr(shutil, "which", lambda name: None)
    monkeypatch.setattr(claude_cli_mod, "_common_locations", lambda: [tmp_path / "nope"])
    assert locate_claude() is None
    with pytest.raises(ClaudeNotFound, match="llm.claude_cli.path"):
        ClaudeCliProvider(Config()).complete("s", "u")
    cfg = Config()
    cfg.llm.claude_cli.path = str(tmp_path / "missing-claude")
    with pytest.raises(ClaudeNotFound):
        ClaudeCliProvider(cfg).complete("s", "u")
    found = tmp_path / "claude"
    found.write_text("")
    monkeypatch.setattr(claude_cli_mod, "_common_locations", lambda: [found])
    assert locate_claude() == found


def test_command_resolution_order(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeRun(stdout=_ok())
    monkeypatch.setattr(subprocess, "run", fake)
    on_path = tmp_path / "which-claude"
    on_path.write_text("")
    common = tmp_path / "common-claude"
    common.write_text("")
    monkeypatch.setattr(claude_cli_mod, "_common_locations", lambda: [common])

    # command wins over path
    cfg = _cli_cfg(tmp_path)
    cfg.llm.claude_cli.command = ["wsl", "claude"]
    ClaudeCliProvider(cfg).complete("s", "u")
    assert fake.calls[-1]["args"][:3] == ["wsl", "claude", "-p"]

    # which() when nothing configured
    monkeypatch.setattr(shutil, "which", lambda name: str(on_path))
    ClaudeCliProvider(Config()).complete("s", "u")
    assert fake.calls[-1]["args"][0] == str(on_path)

    # common install locations as last resort
    monkeypatch.setattr(shutil, "which", lambda name: None)
    ClaudeCliProvider(Config()).complete("s", "u")
    assert fake.calls[-1]["args"][0] == str(common)


def test_cmd_shim_on_windows_path_uses_comspec(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = FakeRun(stdout=_ok())
    monkeypatch.setattr(subprocess, "run", fake)
    monkeypatch.setattr(claude_cli_mod, "_is_windows", lambda: True)
    monkeypatch.setenv("COMSPEC", r"C:\Windows\system32\cmd.exe")
    shim = tmp_path / "claude.cmd"
    shim.write_text("")
    cfg = Config()
    cfg.llm.claude_cli.path = str(shim)

    ClaudeCliProvider(cfg).complete("SYS & echo pwned", "USER")

    call = fake.calls[0]
    line = call["args"]
    assert isinstance(line, str)
    assert line.startswith(f'"C:\\Windows\\system32\\cmd.exe" /d /s /c "{shim} -p ')
    assert line.endswith('"')
    assert '--tools ""' in line
    # cmd.exe re-parses argv, so the system prompt must not travel on the command line
    assert "--system-prompt" not in line
    assert "pwned" not in line
    assert call["input"].startswith("SYS & echo pwned")


def test_cmd_shim_path_with_space_is_quoted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = FakeRun(stdout=_ok())
    monkeypatch.setattr(subprocess, "run", fake)
    monkeypatch.setattr(claude_cli_mod, "_is_windows", lambda: True)
    monkeypatch.setenv("COMSPEC", r"C:\Windows\system32\cmd.exe")
    shim = r"C:\Users\John Doe\AppData\Roaming\npm\claude.cmd"
    monkeypatch.setattr(shutil, "which", lambda name: shim)

    ClaudeCliProvider(Config()).complete("s", "u")

    # /s: cmd.exe strips only the outermost quote pair, leaving the inner line intact.
    assert fake.calls[0]["args"] == (
        r'"C:\Windows\system32\cmd.exe" /d /s /c '
        r'""C:\Users\John Doe\AppData\Roaming\npm\claude.cmd" -p --output-format json '
        r'--tools "" --no-session-persistence --strict-mcp-config --safe-mode"'
    )


def test_user_command_cmd_shim_is_wrapped(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeRun(stdout=_ok())
    monkeypatch.setattr(subprocess, "run", fake)
    monkeypatch.setattr(claude_cli_mod, "_is_windows", lambda: True)
    monkeypatch.setenv("COMSPEC", "cmd.exe")
    cfg = Config()
    cfg.llm.claude_cli.command = [r"D:\tools\claude.CMD", "--verbose"]

    ClaudeCliProvider(cfg).complete("SYS | evil", "USER")

    line = fake.calls[0]["args"]
    assert line.startswith(r'"cmd.exe" /d /s /c "D:\tools\claude.CMD --verbose -p ')
    assert "evil" not in line and "--system-prompt" not in line
    assert fake.calls[0]["input"].startswith("SYS | evil")


def test_cmd_shim_rejects_unsafe_model(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(subprocess, "run", FakeRun(stdout=_ok()))
    monkeypatch.setattr(claude_cli_mod, "_is_windows", lambda: True)
    shim = tmp_path / "claude.cmd"
    shim.write_text("")
    cfg = Config()
    cfg.llm.claude_cli.path = str(shim)
    cfg.llm.claude_cli.model = "sonnet&calc"
    with pytest.raises(LLMError, match="llm.claude_cli.model"):
        ClaudeCliProvider(cfg).complete("s", "u")


def test_user_command_sends_system_prompt_on_stdin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = FakeRun(stdout=_ok())
    monkeypatch.setattr(subprocess, "run", fake)
    cfg = Config()
    cfg.llm.claude_cli.command = ["wsl", "claude"]
    ClaudeCliProvider(cfg).complete("SYS", "USER")
    call = fake.calls[0]
    assert "--system-prompt" not in call["args"]
    assert call["input"].startswith("SYS") and call["input"].endswith("USER")


def test_configured_path_expands_user(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeRun(stdout=_ok())
    monkeypatch.setattr(subprocess, "run", fake)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    (tmp_path / "claude").write_text("")
    cfg = Config()
    cfg.llm.claude_cli.path = "~/claude"
    ClaudeCliProvider(cfg).complete("s", "u")
    assert fake.calls[0]["args"][0] == str(tmp_path / "claude")


def test_exe_on_windows_runs_directly(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeRun(stdout=_ok())
    monkeypatch.setattr(subprocess, "run", fake)
    monkeypatch.setattr(claude_cli_mod, "_is_windows", lambda: True)
    exe = tmp_path / "claude.exe"
    exe.write_text("")
    cfg = Config()
    cfg.llm.claude_cli.path = str(exe)
    ClaudeCliProvider(cfg).complete("s", "u")
    assert fake.calls[0]["args"][:2] == [str(exe), "-p"]


# --- consent / factory ------------------------------------------------------


def _external_cfg(provider: str) -> Config:
    cfg = Config()
    cfg.llm.provider = provider  # type: ignore[assignment]
    cfg.llm.openai_compat.model = "gpt-test"
    return cfg


def test_default_provider_is_claude_cli() -> None:
    p = get_provider(Config())
    assert isinstance(p, ClaudeCliProvider)
    assert p.name == "claude_cli"


def test_external_provider_requires_consent() -> None:
    for provider in ("anthropic", "openai_compat"):
        with pytest.raises(ConsentRequired) as ei:
            get_provider(_external_cfg(provider))
        msg = str(ei.value)
        assert provider in msg
        assert "worklens config set llm.provider" in msg
    cfg = _external_cfg("openai_compat")
    with pytest.raises(ConsentRequired, match="https://api.openai.com/v1"):
        get_provider(cfg)


def test_consent_for_other_base_url_is_rejected() -> None:
    cfg = _external_cfg("openai_compat")
    cfg.llm.external_consent = Consent(
        provider="openai_compat",
        base_url="http://localhost:11434/v1",
        accepted_at=datetime.now(UTC),
    )
    with pytest.raises(ConsentRequired):
        get_provider(cfg)


def test_consent_ok_returns_provider() -> None:
    cfg = record_consent(_external_cfg("anthropic"))
    assert consent_valid(cfg)
    assert isinstance(get_provider(cfg), AnthropicProvider)

    cfg = record_consent(_external_cfg("openai_compat"))
    assert cfg.llm.external_consent is not None
    assert cfg.llm.external_consent.base_url == "https://api.openai.com/v1"
    assert cfg.llm.external_consent.accepted_at.tzinfo is not None
    assert isinstance(get_provider(cfg), OpenAICompatProvider)


def test_record_consent_does_not_mutate_input() -> None:
    cfg = _external_cfg("anthropic")
    record_consent(cfg)
    assert cfg.llm.external_consent is None


def test_warnings_and_confirmation() -> None:
    assert EXTERNAL_WARNING_VI.format(target="X") == (
        "⚠️ Nội dung tóm lược phiên làm việc (đã lọc bí mật) sẽ được gửi tới X. "
        "Dịch vụ này nằm ngoài Claude Code của bạn và có thể lưu trữ dữ liệu theo "
        'chính sách riêng. Gõ "dong y" để tiếp tục.'
    )
    en = EXTERNAL_WARNING_EN.format(target="X")
    assert "X" in en and '"I agree"' in en
    assert CONFIRM_PHRASE == {"vi": "dong y", "en": "I agree"}


def test_confirmation_matches() -> None:
    assert confirmation_matches("dong y", "vi")
    assert confirmation_matches("  Dong Y \n", "vi")
    assert confirmation_matches("đồng ý", "vi")
    assert confirmation_matches("ĐỒNG Ý", "vi")
    assert confirmation_matches(unicodedata.normalize("NFD", "đồng ý"), "vi")
    assert confirmation_matches("i agree", "en")
    assert not confirmation_matches("dong", "vi")
    assert not confirmation_matches("yes", "en")
    assert not confirmation_matches("dong y", "en")
    assert not confirmation_matches("", "vi")


# --- external SDK providers (fake modules, no network) ----------------------


def test_missing_sdk_message(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "k")
    monkeypatch.setenv("WORKLENS_OPENAI_API_KEY", "k")
    monkeypatch.setitem(sys.modules, "anthropic", None)
    monkeypatch.setitem(sys.modules, "openai", None)
    for provider in (
        AnthropicProvider(_external_cfg("anthropic")),
        OpenAICompatProvider(_external_cfg("openai_compat")),
    ):
        with pytest.raises(LLMError, match=r"pip install 'worklens\[api\]'"):
            provider.complete("s", "u")


def _fake_anthropic(captured: dict[str, Any], fail: Exception | None = None) -> types.ModuleType:
    mod = types.ModuleType("anthropic")

    class Messages:
        def create(self, **kwargs: Any) -> Any:
            captured["create"] = kwargs
            if fail is not None:
                raise fail
            return types.SimpleNamespace(
                content=[
                    types.SimpleNamespace(type="text", text='{"a":'),
                    types.SimpleNamespace(type="thinking", thinking="hmm"),
                    types.SimpleNamespace(type="text", text="1}"),
                ]
            )

    class Anthropic:
        def __init__(self, **kwargs: Any) -> None:
            captured["init"] = kwargs
            self.messages = Messages()

    mod.Anthropic = Anthropic  # type: ignore[attr-defined]
    return mod


def test_anthropic_provider_happy_path(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, Any] = {}
    monkeypatch.setitem(sys.modules, "anthropic", _fake_anthropic(captured))
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")
    p = AnthropicProvider(_external_cfg("anthropic"))
    assert p.name == "anthropic"
    assert p.complete("SYS", "USER", json_schema={"type": "object"}) == '{"a":1}'
    assert captured["init"]["api_key"] == "sk-test"
    assert captured["init"]["base_url"] == "https://api.anthropic.com"
    c = captured["create"]
    assert c["model"] == "claude-sonnet-5-5"
    assert c["max_tokens"] == 8000
    assert c["system"] == "SYS"
    assert c["messages"] == [{"role": "user", "content": "USER"}]


def test_anthropic_error_hides_key(monkeypatch: pytest.MonkeyPatch) -> None:
    key = "sk-ant-api03-" + "Q" * 40
    monkeypatch.setitem(
        sys.modules, "anthropic", _fake_anthropic({}, fail=RuntimeError(f"bad key {key}"))
    )
    monkeypatch.setenv("ANTHROPIC_API_KEY", key)
    with pytest.raises(LLMError) as ei:
        AnthropicProvider(_external_cfg("anthropic")).complete("s", "u")
    assert key not in str(ei.value)
    assert "RuntimeError" in str(ei.value)


def test_anthropic_missing_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "anthropic", _fake_anthropic({}))
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setattr("worklens.llm.anthropic_api.get_secret", lambda name, cfg: None)
    with pytest.raises(LLMError, match="ANTHROPIC_API_KEY"):
        AnthropicProvider(_external_cfg("anthropic")).complete("s", "u")


def _fake_openai(captured: dict[str, Any], fail: Exception | None = None) -> types.ModuleType:
    mod = types.ModuleType("openai")

    class Completions:
        def create(self, **kwargs: Any) -> Any:
            captured["create"] = kwargs
            if fail is not None:
                raise fail
            msg = types.SimpleNamespace(content='{"b":2}')
            return types.SimpleNamespace(choices=[types.SimpleNamespace(message=msg)])

    class OpenAI:
        def __init__(self, **kwargs: Any) -> None:
            captured["init"] = kwargs
            self.chat = types.SimpleNamespace(completions=Completions())

    mod.OpenAI = OpenAI  # type: ignore[attr-defined]
    return mod


def test_openai_provider_happy_path(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, Any] = {}
    monkeypatch.setitem(sys.modules, "openai", _fake_openai(captured))
    monkeypatch.setenv("WORKLENS_OPENAI_API_KEY", "sk-oa")
    p = OpenAICompatProvider(_external_cfg("openai_compat"))
    assert p.name == "openai_compat"
    assert p.complete("SYS", "USER", json_schema={"type": "object"}) == '{"b":2}'
    assert captured["init"] == {"base_url": "https://api.openai.com/v1", "api_key": "sk-oa"}
    c = captured["create"]
    assert c["model"] == "gpt-test"
    assert c["messages"] == [
        {"role": "system", "content": "SYS"},
        {"role": "user", "content": "USER"},
    ]
    assert c["response_format"] == {"type": "json_object"}


def test_openai_compat_local_needs_no_key_and_no_response_format(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, Any] = {}
    monkeypatch.setitem(sys.modules, "openai", _fake_openai(captured))
    monkeypatch.setattr("worklens.llm.openai_compat.get_secret", lambda name, cfg: None)
    cfg = _external_cfg("openai_compat")
    cfg.llm.openai_compat.base_url = "http://localhost:11434/v1"
    OpenAICompatProvider(cfg).complete("s", "u", json_schema={"type": "object"})
    assert captured["init"]["api_key"] == "not-needed"
    assert "response_format" not in captured["create"]


def test_openai_error_hides_key(monkeypatch: pytest.MonkeyPatch) -> None:
    key = "sk-proj-" + "W" * 40
    monkeypatch.setitem(sys.modules, "openai", _fake_openai({}, fail=ValueError(f"key={key}")))
    monkeypatch.setenv("WORKLENS_OPENAI_API_KEY", key)
    with pytest.raises(LLMError) as ei:
        OpenAICompatProvider(_external_cfg("openai_compat")).complete("s", "u")
    assert key not in str(ei.value)


def test_openai_requires_model(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "openai", _fake_openai({}))
    cfg = _external_cfg("openai_compat")
    cfg.llm.openai_compat.model = ""
    with pytest.raises(LLMError, match="llm.openai_compat.model"):
        OpenAICompatProvider(cfg).complete("s", "u")


# --- live -------------------------------------------------------------------


@pytest.mark.live
def test_live_claude_cli(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.undo()  # use the real platform detection
    if shutil.which("claude") is None:
        pytest.skip("claude not on PATH")
    out = ClaudeCliProvider(Config()).complete(
        "You are a terse assistant.", 'Reply with exactly this JSON and nothing else: {"ok":1}'
    )
    assert "ok" in out


def test_fake_llm_env_returns_deterministic_provider(monkeypatch: pytest.MonkeyPatch) -> None:
    from worklens.digest.schema import PeriodSummary, ProjectDigest

    monkeypatch.setenv("WORKLENS_FAKE_LLM", "1")
    cfg = Config()
    cfg.llm.provider = "openai_compat"  # no consent: the fake bypasses provider selection
    p = get_provider(cfg)
    assert p.name == "fake"
    sid = "11111111-1111-4111-8111-111111111111"
    d = ProjectDigest.model_validate_json(p.complete("digest", f"session {sid}"))
    assert d.features and d.features[0].evidence == [sid]
    s = PeriodSummary.model_validate_json(p.complete("executive_summary schema", "x"))
    assert s.executive_summary
    monkeypatch.delenv("WORKLENS_FAKE_LLM")
    with pytest.raises(ConsentRequired):
        get_provider(cfg)
