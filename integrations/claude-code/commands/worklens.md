---
description: Generate a WorkLens work report PDF for a period and send it via Telegram
argument-hint: [last-week|last-month|this-week|...]
allowed-tools: Bash(worklens:*)
---

Generate a work report with WorkLens.

1. Choose the period: use `$ARGUMENTS` if it is not empty, otherwise use `last-week`.
2. Run this command with that period:

   `worklens report --period <period> --send --json`

3. Parse the JSON output and reply with a summary of at most 5 lines: the period, the projects, total hours and sessions, whether the report was sent, and the PDF path (the `path` key). If `empty` is true, say there was no activity in that period and no PDF was created.
4. If the command fails, show the error message briefly and suggest running `worklens doctor`.

Never paste the contents of the PDF, the config file, or any token or secret.
