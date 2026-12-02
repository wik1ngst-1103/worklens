# Security Policy

## Supported versions

| Version | Supported |
|---|---|
| 0.1.x | Yes |
| < 0.1 | No |

Only the latest 0.1.x release receives security fixes.

## Reporting a vulnerability

Please do **not** open a public issue for security problems.

Report privately with a [GitHub Security Advisory](https://github.com/wik1ngst-1103/worklens/security/advisories/new) on this repository (Security tab, "Report a vulnerability").

Include the version (`worklens --version`), your OS, what you observed, and steps to reproduce. Use fake data; never attach real transcripts, tokens or API keys. If you accidentally exposed a real secret, revoke it first.

Response targets (best effort, maintained by volunteers):

- Acknowledgement within 7 days.
- A fix or a documented plan within 30 days.
- Credit in the release notes if you want it.

## Threat model

WorkLens is a local tool. It has no server, no telemetry and no account. What it handles and the main risks:

| Asset | Where it lives | Risk and mitigation |
|---|---|---|
| Telegram bot token | `WORKLENS_TELEGRAM_TOKEN`, the OS keyring, or (fallback) `config.toml` | Anyone with the token can control the bot. The token is stored in the keyring when available; the config file fallback is written with mode 600 on POSIX; `worklens doctor` warns about file permissions. The token is never printed or logged; redaction also masks Telegram token patterns. |
| LLM API keys (optional) | `ANTHROPIC_API_KEY`, `WORKLENS_OPENAI_API_KEY`, keyring, or config fallback | Same handling as the Telegram token. Keys entered with `worklens config set` can be typed hidden or piped to stay out of shell history. |
| Secrets inside Claude Code transcripts | Read from `~/.claude/projects` (read-only) | Commands, URLs and tool inputs may contain secrets. All text is redacted (known key and token formats, passwords, private keys, URLs with credentials, high-entropy strings, absolute paths, plus your own `redact.extra_patterns`) before it is stored, sent to an LLM, put in a PDF or sent to Telegram. Raw transcripts are never stored. Redaction is pattern-based and cannot be perfect; review reports before forwarding them. |
| External LLM providers (optional) | Network | Disabled by default. A provider other than `claude_cli` needs recorded consent bound to the exact provider and base URL; changing either invalidates it. Scheduled runs without valid consent send nothing. |
| The report PDF and local index | `report.output_dir` and the data directory | Stored unencrypted with your normal user permissions. Protect them with disk encryption and OS account security. |
| Scheduler job | systemd user units, user crontab or a user-level scheduled task | Runs `worklens run-due` as you, never as root. No privileged installation step exists. |

Out of scope: an attacker who already has your user account or can read your files; vulnerabilities in Claude Code, Telegram, or third-party LLM services themselves.
