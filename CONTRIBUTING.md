# Contributing to WorkLens

Thanks for helping. By participating you agree to the [Code of Conduct](CODE_OF_CONDUCT.md). Security issues go through [SECURITY.md](SECURITY.md), not public issues.

## Development setup

You need Python 3.11+ and [uv](https://docs.astral.sh/uv/).

```bash
git clone https://github.com/wik1ngst-1103/worklens.git
cd worklens
uv sync --all-extras
uv run worklens --help
```

## Checks (all must pass before a PR)

```bash
uv run pytest -q
uv run ruff check .
uv run mypy src
```

CI runs these on Ubuntu and Windows with Python 3.11, 3.12 and 3.13. Keep code portable: use `pathlib` and `platformdirs`, never hard-code `/` or `~`.

Tests marked `live` call real services and are skipped by default. Never make the default test run touch the network, your real `~/.claude`, your real config, or Telegram. Use `WORKLENS_CONFIG_DIR`, `WORKLENS_DATA_DIR` and `CLAUDE_CONFIG_DIR` pointed at temp directories.

## Commit messages

Use [Conventional Commits](https://www.conventionalcommits.org/): `feat(scope): ...`, `fix: ...`, `docs: ...`, `test: ...`, `refactor: ...`, `build: ...`, `ci: ...`. Keep commits small and focused.

## Test fixtures

Transcript fixtures live in `tests/fixtures/`. Rules:

- **Fake data only.** Invented projects (`shop-api`), people (`Nguyễn Văn An`), paths and obviously fake tokens.
- **Never commit real transcripts**, real project names, real paths, emails, or real keys, even partially or "anonymized". Secret-like strings in tests must be fake and short enough not to trip secret scanners.
- Cover odd shapes on purpose: malformed lines, unknown record types, string `message.content`, sidechains, Windows and `\\wsl$\` paths, deleted working directories.

## Pull request flow

1. Open an issue first for larger changes.
2. Branch from `main`, make your change with tests and docs.
3. Run the three checks above.
4. Open a PR using the template; describe what and why, and note any privacy impact (anything that reads, stores or sends data needs a redaction test).
5. A maintainer reviews. Address comments with new commits; we squash on merge.

## Documentation

User-facing changes update `README.md` and `README.vi.md` together, plus `docs/` and `CHANGELOG.md` (Keep a Changelog format, under `Unreleased`).
