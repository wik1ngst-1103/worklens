import re
from pathlib import Path

from typer.main import get_command

from worklens.cli import app

ROOT = Path(__file__).resolve().parent.parent
READMES = ("README.md", "README.vi.md")


def test_docs_exist() -> None:
    for name in (
        *READMES,
        "LICENSE",
        "CODE_OF_CONDUCT.md",
        "SECURITY.md",
        "PRIVACY.md",
        "CONTRIBUTING.md",
        "CHANGELOG.md",
        "docs/configuration.md",
        "docs/scheduler.md",
        "docs/mcp.md",
        "docs/faq.md",
        "docs/images/sample-report-page1.png",
        ".github/PULL_REQUEST_TEMPLATE.md",
        ".github/ISSUE_TEMPLATE/bug_report.yml",
        ".github/ISSUE_TEMPLATE/feature_request.yml",
        ".github/ISSUE_TEMPLATE/config.yml",
    ):
        assert (ROOT / name).is_file(), name


def test_license_is_mit() -> None:
    text = (ROOT / "LICENSE").read_text(encoding="utf-8")
    assert text.startswith("MIT License")
    assert "Copyright (c) 2026 WorkLens contributors" in text


def test_readme_commands_exist() -> None:
    root = get_command(app)
    names = set(getattr(root, "commands", {}))
    assert names
    for readme in READMES:
        text = (ROOT / readme).read_text(encoding="utf-8")
        found = set(re.findall(r"(?:^|`)worklens ([a-z][a-z-]+)", text, re.M))
        for sub in found:
            assert sub in names, f"{readme}: unknown subcommand {sub!r}"


def test_readmes_cross_link_and_disclaimer() -> None:
    en = (ROOT / "README.md").read_text(encoding="utf-8")
    vi = (ROOT / "README.vi.md").read_text(encoding="utf-8")
    assert "README.vi.md" in en and "README.md" in vi
    assert "Not affiliated with Anthropic" in en and "Not affiliated with Anthropic" in vi
