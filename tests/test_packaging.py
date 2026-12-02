import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_slash_command_frontmatter() -> None:
    text = (ROOT / "integrations/claude-code/commands/worklens.md").read_text(encoding="utf-8")
    assert text.startswith("---\n")
    front = text.split("---\n")[1]
    keys = {line.split(":", 1)[0] for line in front.splitlines() if ":" in line}
    assert {"description", "argument-hint", "allowed-tools"} <= keys
    assert "allowed-tools: Bash(worklens:*)" in front
    assert "worklens report --period" in text and "--send --json" in text


def test_spec_bundles_fonts_and_prompts() -> None:
    spec = (ROOT / "packaging/worklens.spec").read_text(encoding="utf-8")
    assert "fonts" in spec and "prompts" in spec and "SPECPATH" in spec


def test_pyinstaller_in_dev_group() -> None:
    data = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert "pyinstaller" in data["dependency-groups"]["dev"]
