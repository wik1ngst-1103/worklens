# WorkLens

**Turn your Claude Code session history into a clean PDF work report and get it on Telegram every week, automatically.**

English | [Tiếng Việt](README.vi.md)

WorkLens reads the session history Claude Code keeps on your machine (read-only), summarizes it with the Claude Code you already use, renders a Vietnamese or English PDF report, and sends it to your private Telegram chat on a schedule. It also keeps a searchable local index of what you did, available from the CLI and through an MCP server.

![Sample WorkLens report, page 1](docs/images/sample-report-page1.png)

*Page 1 of [examples/sample-report.pdf](examples/sample-report.pdf), generated from fake data.*

## Features

- **Scheduler first.** A weekly report (Monday 08:30) is enabled by default. Daily, weekly, monthly and yearly schedules cover exactly the period that just ended. Missed periods are caught up automatically.
- **Manual reports.** Pick one or more projects and a period (`last-week`, `--from/--to`, ...), get a PDF, optionally send it.
- **Standard report layout.** Executive summary, time per project, features, bug fixes, growth, techniques, a "research and learning" section (only when there is evidence in the sessions), blockers, next steps.
- **Searchable index.** `worklens search` and a read-only MCP server so other agents can query your work history.
- **Long-term memory.** Claude Code deletes old transcripts (`cleanupPeriodDays`); WorkLens stores redacted summaries so monthly and yearly reports still work.
- **Privacy by design.** Secrets are redacted before anything leaves the machine. The default LLM is your own `claude -p`. External LLM providers need explicit consent. See [PRIVACY.md](PRIVACY.md).
- **Ubuntu and Windows**, no root or administrator rights needed.

## Install

Requires Python 3.11 or newer (not needed for the binaries) and, for the default LLM, a working [Claude Code](https://claude.com/claude-code) install (`claude` on your PATH).

```bash
uv tool install worklens
# or
pipx install worklens
```

Standalone binaries for Linux (`.tar.gz`) and Windows (`.zip`) are attached to each [GitHub Release](https://github.com/wik1ngst-1103/worklens/releases). Unpack and put the `worklens` folder on your PATH.

Optional extras for external LLM providers: `uv tool install "worklens[api]"`.

## Quickstart

```bash
worklens init                          # interactive setup: language, Telegram, LLM, schedule
worklens report --period last-week     # create last week's PDF report now
worklens schedule status               # check the scheduler and the next due report
```

Add `--send` to `report` to also deliver the PDF to Telegram, and `--no-llm` to get a report with only times, session titles and commits.

## Commands

| Command | What it does |
|---|---|
| `worklens init` | Setup wizard: Claude directory, language, author, Telegram, LLM provider, default schedule, OS scheduler job |
| `worklens report` | Create a PDF (interactive menu without arguments). Options: `--project`, `--period`, `--from`, `--to`, `--send`, `--lang`, `--no-llm`, `--out`, `--json` |
| `worklens projects` | List merged projects with sessions and hours (`--period`, `--from`, `--to`, `--json`) |
| `worklens search "<query>"` | Full-text search of summarized work (`--project`, `--type`, `--from`, `--to`, `--limit`, `--json`) |
| `worklens index backfill` / `rebuild` | Index all existing transcripts / rebuild the index for a date range |
| `worklens schedule` | `install`, `uninstall`, `status`, `list`, `add`, `remove`, `enable`, `disable`, `run <name>` |
| `worklens run-due` | Deliver all due scheduled reports (called hourly by the OS scheduler) |
| `worklens config` | `show`, `edit`, `set <key> <value>` |
| `worklens notify test` | Send a test message to your Telegram chat |
| `worklens doctor` | Check the setup and print hints (`--json` for issue reports) |
| `worklens purge --before YYYY-MM-DD` | Permanently delete indexed data older than a date |
| `worklens mcp` | Run the read-only MCP server over stdio |

Run `worklens <command> --help` for all options.

## Configuration

The config file is TOML. Linux: `~/.config/worklens/config.toml`. Windows: `%LOCALAPPDATA%\worklens\worklens\config.toml` (the location chosen by `platformdirs`). Edit it with `worklens config edit` or `worklens config set <key> <value>`.

```toml
claude_dir = ""            # optional; default $CLAUDE_CONFIG_DIR or ~/.claude

[report]
language = "vi"            # vi | en
author = "Nguyễn Văn An"
[report.sections]
blockers = true
next_steps = true
appendix = false

[time]
idle_gap_minutes = 15
tail_minutes = 2

[projects]
deny_projects = ["private-*"]      # never included in reports
[projects.aliases]
"*/repos/shop-api*" = "shop-api"

[llm]
provider = "claude_cli"    # claude_cli | anthropic | openai_compat

[telegram]
chat_id = "123456789"      # the bot token is better kept in WORKLENS_TELEGRAM_TOKEN or the keyring

[[schedules]]
name = "weekly"
period = "week"
at = "08:30"
weekday = "mon"
```

Every key is documented in [docs/configuration.md](docs/configuration.md).

## Scheduling and catch-up

The OS scheduler (systemd `--user` timer, user crontab, or Windows Task Scheduler) runs `worklens run-due` every hour and at login or boot. `run-due` first indexes new transcript data, then lists every finished period of every schedule that has no `sent` report yet and processes them from oldest to newest. If your machine was off at 08:30 on Monday, the report is produced the next time it is on. Reports are idempotent per schedule and period, so nothing is sent twice. At most 4 missed periods per schedule are caught up in one run; older ones are skipped and you get a short Telegram note. Details and troubleshooting: [docs/scheduler.md](docs/scheduler.md).

## Privacy

- Reads: Claude Code transcripts under `~/.claude/projects` (read-only).
- Stores locally: redacted session briefs, digests and the search index in WorkLens' data directory. Never raw transcripts.
- Sends: summaries to your own Claude Code (`claude -p`) by default; to an external LLM only after you consented for that exact provider and URL; the PDF to your own private Telegram chat.
- Redaction (API keys, tokens, passwords, absolute paths, high-entropy strings) runs before anything leaves your machine.
- Path redaction is best-effort: absolute paths of *other* projects under unusual top-level folders (e.g. `/code/...`) may pass through as-is. Use `redact.extra_patterns` or `projects.deny_projects` if that matters to you (see [PRIVACY.md](PRIVACY.md#redaction)).
- Delete everything you want with `worklens purge`.

Full details: [PRIVACY.md](PRIVACY.md). Security reports: [SECURITY.md](SECURITY.md).

## MCP server

```bash
claude mcp add worklens -- worklens mcp
```

Read-only tools: `search_work`, `list_projects`, `get_report`, `time_summary`. See [docs/mcp.md](docs/mcp.md).

## Slash command for Claude Code

Copy [`integrations/claude-code/commands/worklens.md`](integrations/claude-code/commands/worklens.md) into `~/.claude/commands/` (Windows: `%USERPROFILE%\.claude\commands\`). Then `/worklens last-week` creates and sends a report and summarizes the result.

## Troubleshooting

Run `worklens doctor`. It checks the Claude directory, the `claude` CLI, git, the Telegram token, the scheduler job, config permissions and malformed transcript lines, and prints a hint for each problem. More in [docs/faq.md](docs/faq.md).

## Contributing

Contributions are welcome. Read [CONTRIBUTING.md](CONTRIBUTING.md) and the [Code of Conduct](CODE_OF_CONDUCT.md). Changes are listed in [CHANGELOG.md](CHANGELOG.md). Repository: https://github.com/wik1ngst-1103/worklens

## License

[MIT](LICENSE).

## Disclaimer

WorkLens is an independent project. **Not affiliated with Anthropic.** Claude and Claude Code are trademarks of their owner. This project uses no Anthropic logos or branding.
