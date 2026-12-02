# MCP server

`worklens mcp` runs a **read-only** [Model Context Protocol](https://modelcontextprotocol.io) server over stdio. It answers from WorkLens' local index, so agents can ask what you worked on without reading transcripts. It never generates reports, never calls an LLM, never writes, and never sends anything to the network.

## Connect it to Claude Code

```bash
claude mcp add worklens -- worklens mcp
claude mcp list
```

Any other MCP client can launch the command `worklens mcp` over stdio. Set `WORKLENS_CONFIG_DIR` / `WORKLENS_DATA_DIR` in the client's environment if you use non-default locations.

## Tools

Dates are local `YYYY-MM-DD` and the end date is inclusive.

| Tool | Arguments | Returns |
|---|---|---|
| `search_work` | `query`, `project?`, `type?`, `from_date?`, `to_date?`, `limit?` (default 20, max 100) | Matching items: features, bug fixes, techniques, research, growth, blockers, next steps. `type` is one of `feature`, `bugfix`, `technique`, `research`, `growth`, `blocker`, `next_step`. Diacritics are optional. |
| `list_projects` | `from_date?`, `to_date?` | Projects with activity: name, sessions, hours (rounded to 0.5). |
| `get_report` | `from_date`, `to_date`, `project?` | The cached digest JSON for exactly that period. If nothing is cached, the answer says which `worklens report` command to run. |
| `time_summary` | `from_date`, `to_date`, `group_by` (`project` or `feature`) | Active hours per project or per feature. |

Projects matching `projects.deny_projects` are hidden from all tools.

## Notes

- Items and digests exist for periods that have been reported (manually or by the scheduler) or indexed with `worklens index rebuild`. A fresh install returns empty results until the first report.
- Results contain redacted summaries only, never raw transcripts. Still, whatever the agent receives goes to that agent's model, so connect only agents you trust with your work history.
