# FAQ

## Is WorkLens made by Anthropic?

No. It is an independent open-source project. Not affiliated with Anthropic. Claude and Claude Code are trademarks of their owner.

## Which data leaves my machine?

By default only redacted summaries sent to your own `claude -p`, and the PDF sent to your own Telegram chat. See [PRIVACY.md](../PRIVACY.md).

## Does it use my Claude quota? How much?

With the default provider each report runs `claude -p` on your existing plan, so it consumes your normal usage. WorkLens keeps this small: sessions are first compressed without any LLM into briefs (about 6,000 tokens at most each, prompts cut to 500 characters, at most 30 prompts), the LLM is called once per project per period plus once for the summary, results are cached (re-running the same period costs nothing), and long periods are built from shorter cached digests (year from months, month from weeks). Inputs over `llm.budget_tokens` (60,000) are split and merged. Periods with no activity cost nothing. Use `worklens report --no-llm` for a report with no LLM call at all.

## What does an external provider cost?

If you opt into `anthropic` or `openai_compat`, calls are billed by that provider to your key, with the same token usage pattern as above. You must consent explicitly because summaries leave Claude Code for that service. Install `worklens[api]` for the SDKs.

## Claude Code deletes my old transcripts. What now?

Claude Code removes old session files according to the `cleanupPeriodDays` setting in its `settings.json` (default about 30 days). WorkLens ingests new data every hour and keeps redacted briefs, so reports for older periods keep working. Data that was deleted before WorkLens first indexed it is gone; reports then note "data only available from <date>". Raise `cleanupPeriodDays` (for example to 365) so transcripts survive until indexed; `worklens doctor` warns when it is low. Run `worklens index backfill` after installing to index what exists now.

## My machine was off at the scheduled time

The OS job runs every hour and at boot or login, and WorkLens computes every finished period that has no sent report, so the report arrives the next time the machine is on (up to 4 missed periods per schedule; see [scheduler.md](scheduler.md)). If the machine is only ever on briefly, run `worklens run-due` manually or `worklens report --period last-week --send`.

## Can it send to a company group or channel?

Not in v1. It sends to your private chat with your bot. Forward the PDF yourself after reading it.

## Can I hide a project?

Yes: `projects.deny_projects = ["name-or-glob"]`. Such projects never appear in reports, search or MCP.

## Does it work with Claude Code inside WSL?

WSL is not officially supported in v1 and has no CI. Recommended: install WorkLens inside WSL (it is Linux there) and use its cron fallback. If you run WorkLens on Windows and Claude Code in WSL, configure it manually (replace `Ubuntu` and `<user>`):

```toml
claude_dir = '\\wsl$\Ubuntu\home\<user>\.claude'

[llm.claude_cli]
command = ["wsl", "claude"]
```

Notes: WorkLens does not detect WSL automatically. Git is not called through WSL, so projects are merged only through `projects.aliases` and path patterns. Use TOML single quotes for the UNC path so backslashes stay literal.

## `claude` is not found when scheduled

Schedulers use a minimal PATH. Set `llm.claude_cli.path` to the absolute path of `claude`.

## The report says "no activity" but I worked

Check the period (`worklens projects --period last-week`), the time zone (`time.timezone`), `projects.deny_projects`, and that `claude_dir` points where your transcripts are (`worklens doctor`).

## Search returns nothing

Search covers summarized items, which exist for periods that were reported or rebuilt. Try `worklens index rebuild --from 2026-11-01 --to 2026-11-30` (may call the LLM, uses the cache) or create a report first.

## How do I remove everything?

See "Deleting your data" in [PRIVACY.md](../PRIVACY.md).

## Where do I report bugs?

Open a GitHub issue and paste `worklens doctor --json` (redacted). Security problems: see [SECURITY.md](../SECURITY.md).
