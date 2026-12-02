# Scheduler

Scheduled reports are the core of WorkLens. This page explains how they run and how to fix problems. No administrator or root rights are needed on any OS.

## How it works

1. You define schedules in the config (default: `weekly`, Monday 08:30, enabled). See [configuration](configuration.md#schedules).
2. `worklens schedule install` creates **one** OS job that runs `worklens run-due` every hour and shortly after boot or login.
3. `run-due` takes a lock (`run.lock` in the data directory) so two runs never overlap, indexes new transcript data, then for each enabled schedule finds every period that has **finished**, is past its `at` time, ended after the schedule was created, and has no sent report yet.
4. Due periods are processed from oldest to newest: summary, PDF, Telegram. A period is recorded per `(schedule, period)`, so nothing is sent twice.

The "past period" is computed in your local time zone: `day` is yesterday, `week` is last Monday to this Monday (ISO weeks), `month` is the previous calendar month, `year` is the previous calendar year.

## Catch-up

If the machine was off or asleep at the scheduled time, the next hourly run (or the run after boot or login) produces the missed reports. At most `catch_up_max` (default 4) periods per schedule are processed in one run. Older ones are skipped and a Telegram message lists them, with the command to run any of them manually:

```bash
worklens schedule run weekly --from 2026-10-05 --to 2026-10-11
```

Periods with no activity do not call the LLM; you get a short "no activity" message unless `notify.send_empty = false`. Failed Telegram deliveries are marked `send_failed` and retried by the next run. An error during a scheduled run sends a brief failure notice to Telegram (without sensitive data). If `run-due` cannot start at all (for example the config file cannot be read), the error goes to `logs/worklens.log` in the data directory and, when the bot token is in the keyring or `WORKLENS_TELEGRAM_TOKEN`, one short notice is sent to the chat remembered from the last successful run (`run-due-state.json` in the data directory). A scheduled run never sends a blank PDF.

A delivered period is never sent again, even after you change `time.timezone` (or travel with `timezone` unset) or run `worklens purge`: delivery records are kept by `purge`, matched by the period's local dates, and each schedule remembers the end of the last period it delivered.

## Commands

```bash
worklens schedule install      # create the OS job
worklens schedule status       # OS job state and next due report per schedule
worklens schedule list
worklens schedule add monthly --period month --day 1 --at 09:00
worklens schedule disable weekly
worklens schedule run weekly   # run now (add --from/--to for a specific range)
worklens schedule uninstall    # remove the OS job
worklens run-due               # what the OS job runs; safe to run by hand
```

## Linux

`install` picks the first available mechanism:

- **systemd user timer (preferred).** Units `worklens.service` and `worklens.timer` in `~/.config/systemd/user/`. The timer uses `OnCalendar=hourly`, `Persistent=true` (runs missed activations after the machine was off) and `OnStartupSec=5min`.
  ```bash
  systemctl --user list-timers worklens.timer
  systemctl --user status worklens.service
  journalctl --user -u worklens.service -n 50
  ```
- **User crontab (fallback).** A marked block between `# >>> worklens >>>` and `# <<< worklens <<<` runs hourly and `@reboot`. Other crontab lines are left untouched. Inspect with `crontab -l`.

**Linger.** User timers only run while you have a login session. To run reports when you are not logged in (for example on a server), run once: `loginctl enable-linger "$USER"`. WorkLens only suggests this in `worklens doctor`; it never runs it, because it can require permissions.

## Windows

`install` registers a user-level scheduled task named `WorkLens` with an hourly trigger and an at-logon trigger, and "run as soon as possible after a missed start" enabled.

```powershell
schtasks /Query /TN WorkLens /V /FO LIST
```

You can also open Task Scheduler and look for `WorkLens`.

## Troubleshooting

Start with `worklens doctor`, then `worklens schedule status`. Logs are in `logs/worklens.log` inside the data directory (`~/.local/share/worklens` on Linux, `%LOCALAPPDATA%\worklens\worklens` on Windows).

| Symptom | Likely cause and fix |
|---|---|
| Nothing arrives on Monday | The job is not installed (`schedule status`), or the machine was off and the catch-up has not run yet. Run `worklens run-due` by hand. |
| Works in a terminal, fails when scheduled | The scheduler has a minimal PATH, so `claude` is not found. Set `llm.claude_cli.path` to the full path (`which claude`). |
| Timer stops after logout (Linux) | Enable linger, see above. |
| "consent" message in Telegram | An external provider is configured without valid consent. Run `worklens config set llm.provider <provider>` and confirm, or switch back to `claude_cli`. |
| Telegram error | Check `worklens notify test`; verify the token and `chat_id`. |
| "Skipped N periods" | More than `catch_up_max` periods were missed. Run the listed commands for the ones you still want. |
| Another run is in progress | The lock is held. Wait, or check for a stuck `worklens run-due` process. |
| Wrong period or time | Set `time.timezone` to an IANA name. |
