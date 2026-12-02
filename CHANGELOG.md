# Changelog

All notable changes to this project are documented here. The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.1.0] - Unreleased

### Added

- Tolerant parser for Claude Code transcripts (`~/.claude/projects` or `$CLAUDE_CONFIG_DIR/projects`), read-only, with incremental ingest and lasting storage of redacted session briefs.
- Project merging (git root, worktrees, aliases), active-time estimation with overlap merging, optional git commit evidence.
- Redaction of secrets and absolute paths before anything is stored, sent to an LLM, rendered or sent to Telegram.
- Two-tier digest: session briefs without LLM, then project digests and a period summary; hierarchical digests for long periods; caching; evidence checks against invented content.
- LLM providers: `claude_cli` (default, your own Claude Code), optional `anthropic` and `openai_compat` with explicit, provider-bound consent.
- PDF reports in Vietnamese and English with embedded Noto Sans, charts and optional sections.
- Telegram delivery with retry and resend of failed deliveries.
- Scheduler: `run-due` with catch-up (up to 4 periods per schedule), idempotent per period; installers for systemd `--user`, user crontab and Windows Task Scheduler.
- SQLite FTS5 index with `worklens search`, `index backfill|rebuild`, `purge`.
- Read-only MCP server (`search_work`, `list_projects`, `get_report`, `time_summary`).
- CLI: `init`, `report`, `projects`, `search`, `index`, `schedule`, `config`, `notify`, `doctor`, `run-due`, `purge`, `mcp`.
- Claude Code slash command `/worklens`.
- PyPI package and standalone Linux and Windows binaries via GitHub Releases.
- Open-source documentation set (README in English and Vietnamese, PRIVACY, SECURITY, CONTRIBUTING, docs/).
