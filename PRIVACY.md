# Privacy

WorkLens runs entirely on your machine. There is no WorkLens server, account or telemetry. This page explains what it reads, what it stores, and what can leave your computer.

## What WorkLens reads

- Claude Code session transcripts: `$CLAUDE_CONFIG_DIR/projects` if that variable is set, otherwise `~/.claude/projects` (Windows: `%USERPROFILE%\.claude\projects`), or the folder set by `claude_dir`. Access is **read-only**; WorkLens never modifies or deletes them.
- Git history of the projects you worked on, via your local `git` (commits in the report period, filtered by your author emails), when the repository still exists.
- Its own config file.

## What WorkLens stores

Everything lives under your user account:

| What | Where (Linux) | Where (Windows) |
|---|---|---|
| Config | `~/.config/worklens/config.toml` | `%LOCALAPPDATA%\worklens\worklens\config.toml` |
| Data directory (`data_dir`): index database `worklens.db`, logs `logs/worklens.log`, `run.lock`, `run-due-state.json` (Telegram chat id and report language, used to notify you when a scheduled run cannot read the config) | `~/.local/share/worklens` | `%LOCALAPPDATA%\worklens\worklens` |
| Generated PDFs | `~/Documents/WorkLens` (or `report.output_dir`) | `Documents\WorkLens` (or `report.output_dir`) |

Paths follow `platformdirs`. You can relocate them with the `WORKLENS_CONFIG_DIR` and `WORKLENS_DATA_DIR` environment variables.

The database contains:

- **Session briefs**: a compact, already-redacted structure per session (AI title, branch, shortened prompts, changed file names, shortened commands, research queries, errors, active time).
- **Digests and index items**: the LLM summaries (features, bug fixes, techniques, research, blockers, next steps) and their search index.
- Report history, schedule bookkeeping and ingest offsets.

WorkLens does **not** store raw transcripts. It keeps these briefs because Claude Code deletes old transcripts (`cleanupPeriodDays`), and monthly or yearly reports must still work.

Secrets: the Telegram token and optional API keys are kept in the OS keyring when available, otherwise in `config.toml` (mode 600 on POSIX). They can also come from environment variables (`WORKLENS_TELEGRAM_TOKEN`, `ANTHROPIC_API_KEY`, `WORKLENS_OPENAI_API_KEY`).

## What leaves your machine

1. **To your own Claude Code (default).** Redacted summaries are sent to the LLM by running your local `claude -p`. This is the same service and plan you already use; no extra key is involved. Project transcripts are not sent verbatim, and the call runs in an empty temporary directory so project instructions are not loaded.
2. **To an external LLM provider (optional, only with consent).** If you choose `anthropic` or `openai_compat`, redacted session summaries go to that provider (or the `base_url` you set) and may be stored under its own policy. WorkLens shows a warning and asks you to type a confirmation phrase first (`dong y` when the report language is `vi`, `I agree` when it is `en`); the consent is saved for that exact provider and base URL. If either changes, consent is void. Scheduled runs without valid consent send nothing and notify you instead.
3. **To Telegram.** The PDF report and short messages go to the private chat (`chat_id`) you configured, through your own bot, using the Telegram Bot API. Telegram's own privacy terms apply to what you send there.

Nothing else is sent. There is no analytics, crash reporting or update check.

## Redaction

Before text is stored, sent to an LLM, rendered in a PDF or sent to Telegram, it is passed through a redactor that masks: API keys and tokens of common formats (Anthropic, OpenAI-style `sk-`, GitHub, AWS, Slack, JWT), Telegram bot tokens, `password=`/`token:`/`secret` style assignments, PEM private keys, URLs with embedded credentials, long high-entropy strings, optionally email addresses (`redact.redact_emails`), and your own `redact.extra_patterns`. Paths inside the project are made project-relative, paths under your home folder become `~/...`, and other absolute paths that look like file-system paths (under common roots such as `/home`, `/Users`, `/srv`, `/opt`, `/var`, `/tmp`, `/mnt`, a drive letter or a UNC share) are reduced to their file name. Cookie and `Authorization` header values are masked. Projects listed in `projects.deny_projects` are excluded entirely.

**Limits of path redaction.** To avoid mangling URL routes such as `/api/v1/users`, absolute paths under unusual top-level folders (for example `/code/other-project/src/app.py` or `/work/client-x/...`) that belong to a *different* project than the one being summarised are left as they are, and can appear in summaries, the PDF and Telegram captions. The current project's own folder is always replaced by its name, wherever it lives. If you keep projects under such a folder, you can:

- add a pattern to `redact.extra_patterns`, e.g. `worklens config set redact.extra_patterns '/code/\S*'` (masks every path under `/code`), or a client name you never want to appear;
- add sensitive projects to `projects.deny_projects` so they are never indexed, reported or searchable.

Redaction is best-effort. Read a report before sharing it.

## Consent for external LLMs

The default provider (`claude_cli`) needs no extra consent. Any other provider requires `llm.external_consent` matching the current provider and base URL. See [docs/configuration.md](docs/configuration.md).

## Deleting your data

- Delete indexed data older than a date: `worklens purge --before 2026-01-01 --yes` (without `--yes` it refuses and explains what would be deleted). Your Claude Code transcripts are untouched. The list of scheduled reports already delivered (schedule name, period, status, PDF path; no session content) is kept so that purged periods are not sent again.
- Delete everything: uninstall the scheduler (`worklens schedule uninstall`), then remove the data directory, the config file, and the generated PDFs listed above. Remove the keyring entries for the service `worklens` if you used them.
- Revoke the Telegram bot with @BotFather if you no longer want it.
