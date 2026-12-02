# Configuration reference

WorkLens reads one TOML file.

- Linux: `~/.config/worklens/config.toml`
- Windows: `%LOCALAPPDATA%\worklens\worklens\config.toml` (what `platformdirs.user_config_dir("worklens")` returns on Windows)

Override the folder with `WORKLENS_CONFIG_DIR`. The data directory (database, logs, lock) is `~/.local/share/worklens` on Linux and `%LOCALAPPDATA%\worklens\worklens` on Windows; override it with `WORKLENS_DATA_DIR`.

Manage it with:

```bash
worklens config show            # print the effective config (secrets hidden)
worklens config edit            # open in your editor
worklens config set report.language en
worklens config set projects.deny_projects "private-*,secret-lab"   # lists: comma-separated or JSON
worklens config set telegram.bot_token -                            # secrets: typed hidden or piped on stdin
```

Missing keys use the defaults below. Unknown or invalid values are rejected with an explanation.

## Environment variables

| Variable | Purpose |
|---|---|
| `WORKLENS_CONFIG_DIR` | Folder containing `config.toml` |
| `WORKLENS_DATA_DIR` | Data directory (`worklens.db`, `logs/`, `run.lock`, `run-due-state.json`) |
| `CLAUDE_CONFIG_DIR` | Claude Code's config folder; transcripts are read from its `projects` subfolder. `worklens init` saves it as `claude_dir`, and `worklens schedule install` passes it to the scheduled job (which does not inherit your shell's environment), taken from your shell or, if unset there, from a saved `claude_dir` that contains `projects/`; `worklens doctor` warns if it is set but not saved |
| `WORKLENS_TELEGRAM_TOKEN` | Telegram bot token (wins over keyring and config) |
| `ANTHROPIC_API_KEY` | Key for the `anthropic` provider |
| `WORKLENS_OPENAI_API_KEY` | Key for the `openai_compat` provider |

Secrets are looked up in this order: environment variable, OS keyring, config file.

## Top-level keys

| Key | Default | Meaning |
|---|---|---|
| `claude_dir` | unset | Claude Code directory (or its `projects` folder). Default is `$CLAUDE_CONFIG_DIR` if set, else `~/.claude`. |
| `catch_up_max` | `4` | Max missed periods per schedule processed in one `run-due`; older ones are skipped with a Telegram notice. |

## `[report]`

| Key | Default | Meaning |
|---|---|---|
| `language` | `"vi"` | Report language: `vi` or `en`. |
| `author` | `""` | Name shown as "performed by" in the report header. |
| `output_dir` | unset | Folder for PDFs. Default: `<your Documents>/WorkLens`. |
| `sections.blockers` | `true` | Include "Blockers and risks". |
| `sections.next_steps` | `true` | Include "Plan for the next period". |
| `sections.appendix` | `false` | Include the appendix (session list and commits). |

File names look like `worklens_<from>_<to>[_<projects>].pdf`.

## `[time]`

| Key | Default | Meaning |
|---|---|---|
| `idle_gap_minutes` | `15` | Gaps between events up to this length count as active time; longer gaps are breaks. |
| `tail_minutes` | `2` | Minutes added after the last event of each active stretch. |
| `timezone` | unset | IANA name such as `Asia/Ho_Chi_Minh`. Default: the system time zone. Periods and schedules use it. |

Displayed hours are rounded to 0.5 and marked with `~` because they are estimates. Overlapping sessions (several terminals) are merged, not double counted.

## `[projects]`

| Key | Default | Meaning |
|---|---|---|
| `aliases` | `{}` | Table of `"<path glob>" = "<project name>"`. Matched against the session working directory (forward slashes). Highest priority for merging. |
| `deny_projects` | `[]` | Globs matched against project names or ids (case-insensitive; `\` and `/` are treated alike). Matching projects are never ingested into reports, search or MCP. |

Without an alias, projects are merged by git root (worktrees fold into the main repo), then by the Claude Code worktree path pattern, then by the working directory itself.

## `[git]`

| Key | Default | Meaning |
|---|---|---|
| `author_emails` | `[]` | Commit author emails to include as evidence. Empty means your global git `user.email`. |

## `[llm]`

| Key | Default | Meaning |
|---|---|---|
| `provider` | `"claude_cli"` | `claude_cli`, `anthropic` or `openai_compat`. Anything other than `claude_cli` requires consent. |
| `budget_tokens` | `60000` | Estimated input budget per LLM call; larger inputs are split and merged (map-reduce). |
| `external_consent` | unset | Written for you: `{provider, base_url, accepted_at}`. Valid only while the provider and base URL match. Do not edit by hand; run `worklens config set llm.provider <provider>`, which shows the warning and asks for confirmation. |

### `[llm.claude_cli]`

| Key | Default | Meaning |
|---|---|---|
| `path` | unset | Full path to `claude`. Default: found on PATH (`claude.cmd` or `claude.exe` on Windows). |
| `command` | unset | Full command as a list, e.g. `["wsl", "claude"]` (see the WSL entry in the [FAQ](faq.md)). Overrides `path`. |
| `model` | unset | Model for `--model`. Default: your Claude Code default. |
| `timeout_s` | `600` | Timeout of each call in seconds. |

### `[llm.anthropic]`

| Key | Default | Meaning |
|---|---|---|
| `model` | `"claude-sonnet-5-5"` | Model used with the Anthropic API. |
| `api_key` | unset | Prefer `ANTHROPIC_API_KEY` or the keyring. Needs `worklens[api]`. |

### `[llm.openai_compat]`

| Key | Default | Meaning |
|---|---|---|
| `base_url` | `"https://api.openai.com/v1"` | Any OpenAI-compatible endpoint (OpenAI, OpenRouter, a local Ollama, ...). Changing it voids consent. |
| `model` | `""` | Model name (required for this provider). |
| `api_key` | unset | Prefer `WORKLENS_OPENAI_API_KEY` or the keyring. |

## `[telegram]`

| Key | Default | Meaning |
|---|---|---|
| `bot_token` | unset | Bot token from @BotFather. Prefer `WORKLENS_TELEGRAM_TOKEN` or the keyring (stored there by `init`/`config set` when available). |
| `chat_id` | unset | Your private chat id (found automatically by `worklens init`). |

## `[notify]`

| Key | Default | Meaning |
|---|---|---|
| `send_empty` | `true` | Send a short "no activity" message for periods with no work (no LLM is called). |

## `[redact]`

| Key | Default | Meaning |
|---|---|---|
| `extra_patterns` | `[]` | Extra regular expressions; matches become `[REDACTED]`. Invalid patterns are rejected. |
| `redact_emails` | `false` | Also mask email addresses. |

## `[[schedules]]`

One table per schedule. `worklens init` creates `weekly`.

| Key | Default | Meaning |
|---|---|---|
| `name` | required | Unique name. |
| `period` | required | `day`, `week`, `month` or `year`. |
| `at` | `"08:30"` | Local time `HH:MM` after which a finished period becomes due. |
| `weekday` | unset | `mon` to `sun` (for `week`). |
| `day` | unset | Day of month (for `month` and `year`). |
| `month` | unset | Month number (for `year`). |
| `projects` | `[]` | Limit to these projects; empty means all except `deny_projects`. |
| `enabled` | `true` | Disabled schedules are not run. |
| `created_at` | now | Set automatically; only periods ending after it are due. |

Manage schedules with `worklens schedule add|remove|enable|disable|list`. After changing schedules the OS job does not need reinstalling, because it only calls `run-due`.

Example:

```toml
[[schedules]]
name = "monthly"
period = "month"
day = 1
at = "09:00"
```
