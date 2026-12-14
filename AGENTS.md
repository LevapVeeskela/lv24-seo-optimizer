# AGENTS.md — contract for AI agents working in this repo

## Start here

1. `README.md` — product, quick start, status (published engine `0.18.1` on PyPI, MCP Registry and npm; see `docs/releases/0.18.1.md`).
2. `docs/ARCHITECTURE.md` — layers, provider envelope, schema v17, report/delivery, release gates.
3. `docs/README.md` — doc map; `docs/architecture/` — four diagrams and their `.mmd` sources.
4. Code entry points: `src/lv24_seo/cli/main.py`, `src/lv24_seo/mcp/registry.py` (tool metadata
   SoT), `src/lv24_seo/core/write_gate.py`, `src/lv24_seo/store/db.py`.

Flow: `providers/` adapters + `crawl/` → `store/` SQLite → `analysis/` + `report/` → `cli/`, `mcp/`,
`automation/`. Verified commands: `uv sync` · `uv run ruff check .` · `uv run mypy src` ·
`uv run pytest -q` · `uv run lv24-seo doctor`. Brain project: `lv24-seo-optimizer`
(`brain open lv24-seo-optimizer`). Never hand-edit `schemas/tools.json` or
`docs/architecture/*.svg|png`; regenerate them.

This file is the canonical instruction set for any coding agent (Claude Code, OpenCode, Codex,
Cursor, Gemini, Aider). `CLAUDE.md` is a pointer to this file — never let the two diverge.

## 1. What this project is

`lv24-seo-optimizer` is a Python package that ships four surfaces over one core:

| Surface | Entry point | Contract |
|---|---|---|
| CLI | `src/lv24_seo/cli/` | every command supports `--json`, returns `{ok,data,meta,warnings}`, stable exit codes |
| MCP server | `src/lv24_seo/mcp/` | 20 stable tools, read-only by default, `structuredContent` + text fallback |
| Skills | `skills/*/SKILL.md` | canonical skill, installed anywhere via `lv24-seo export skills` (editor mirrors planned) |
| Automation | `src/lv24_seo/automation/` | cron / systemd / Task Scheduler generators, email + Telegram delivery |

Single source of truth for tool metadata: `src/lv24_seo/mcp/registry.py`. CLI help, MCP schemas,
`schemas/tools.json` and the docs tables are **generated** from it. Never hand-edit generated files.

## 2. Hard rules

1. **Zero spend.** Default path must work on free tiers only. Do not add a dependency that requires a
   paid account, a card on file, or a paid CI runner. Optional paid adapters are allowed only behind
   an explicit provider key and must degrade gracefully.
2. **Read-only by default.** Any destructive or quota-consuming action (sitemap submit, recrawl
   request, IndexNow submit) requires `--allow-write` (CLI) / `destructiveHint` + confirm token (MCP),
   plus an idempotency key.
3. **Honesty over completeness.** Every bounded response must carry `truncated`, `total`, `data_age`
   and `limitations[]`. Never let an agent claim full coverage when a provider capped the data.
4. **No secrets in the repo, logs, fixtures or tests.** Tokens live in the OS keychain, `0600` files
   outside the repo, or `LV24_SEO_*` env vars. Tests use synthetic fixtures only.
5. **No scraping of SERPs.** Rank tracking uses provider APIs (GSC, Yandex Webmaster), never HTML
   scraping of Google/Yandex result pages.
6. **No vendor resale.** If a paid provider is integrated, the user supplies their own key and the
   data stays local by default; optional cloud review may send only bounded typed evidence with explicit consent.
7. **Windows, macOS and Linux must all work.** No POSIX-only paths in user-facing commands; shell
   snippets in docs come in both bash and PowerShell where relevant.
8. **Deterministic output.** Report and CLI output is stable enough to diff between runs (sorted keys,
   ISO-8601 UTC timestamps, no random ids in visible output).

## 3. Repo layout

```
src/lv24_seo/
  core/        config, errors, envelopes, rate limiting, http, time
  providers/   gsc, yandex_webmaster, yandex_metrika, bing, crux, psi, ga4 (optional)
  crawl/       fetcher, parsers, rules, link graph, log ingest
  store/       sqlite schema + repositories
  report/      builders, renderers (html/text/md), delivery
  mcp/         server, registry (SoT), resources, prompts
  cli/         Typer commands
  automation/  scheduler generators, GitHub Actions recipes
schemas/       generated JSON schemas (tools.json)
skills/        canonical SKILL.md files
docs/          architecture, limits, guides, plans, research
tests/         unit, contract (recorded fixtures), e2e (network-gated)
```

## 4. How to work

```bash
uv sync                    # install dev env
uv run ruff check .        # lint
uv run ruff format --check .
uv run mypy src            # types
uv run pytest -q           # offline tests only
uv run pytest -q -m live   # requires tokens; never in CI
uv run lv24-seo doctor     # environment self-check
```

Before claiming done:

- `ruff check` + `ruff format --check` + `mypy` + `pytest -q` are green.
- Generated artifacts are regenerated, not edited: `uv run python -m lv24_seo.mcp.registry --write`.
- Docs updated in the same change (command help, tool table, `docs/*`).
- No new required dependency without a note in the PR body explaining why and its license.
- Do not weaken `limitations[]`, truncation reporting or write-gating to make a test pass.

## 5. Change review protocol

- Small, focused commits. Subject format: `[SEO](<area>) - <what changed>`, e.g.
  `[SEO](providers) - add yandex recrawl quota guard`.
- One area per commit: `cli`, `mcp`, `providers`, `crawl`, `report`, `store`, `docs`, `infra`, `tests`.
- PR body: problem, solution, verification commands, and a note about provider limits touched.
- Never commit generated fixtures containing real customer data or personal queries.

## 6. Where decisions live

- Product and architecture decisions: `docs/decisions/ADR-*.md` (append a new ADR, do not rewrite old ones).
- Execution plan and wave status: `docs/plans/2026-11-10-implementation-plan.md`.
- Provider capability matrix: `docs/data-sources.md` — update it in the same PR that touches a provider.
- Brain project: `lv24-seo-optimizer` — record durable decisions and handoffs there (`brain open`,
  `brain decision`, `brain handoff`). Never store tokens or provider data.


## Mandatory post-release rollout (owner rule, 2026-12-04)

Scope: personal LV24 projects with deployed or locally installed components. Corporate
projects retain their own release approval and deployment policies. Publishing a tag,
merging main, or passing CI is not the definition of a completed release.

- Inventory the actual authorized server and local installations before rollout: service
  names, installed versions, executable paths, release artifacts, storage/schema, scheduler
  and dependencies. Use the documented deployment route; never guess a host, SSH target
  or service. If a target does not exist, record N/A with evidence.
- After the release and required approvals, deploy the exact verified released version to
  the server and to local installed instances (including applicable MCP hosts, scheduled
  jobs, Desktop and bundled engine). Rebuild/redeploy dependent components when their
  versioned contracts or bundled runtime change. A source checkout update is not an upgrade
  of an installed runtime. Prefer a staged rollout, server first when compatible, then local.
- Before replacing a running version, preserve a verified backup of configuration and
  persistent state, a rollback artifact and the current version. Stop relevant writers
  before migrations; follow migration and compatibility rules. Never downgrade a migrated
  database in place. Respect owner gates, access controls, maintenance windows and approval
  requirements; this policy is not permission to bypass them or perform provider writes.
- Restart or reload the exact affected services/processes using their supported mechanism.
  Verify the effective running version/build (not just the package or tag), service health,
  logs, read-only smoke checks, scheduler/MCP connectivity and data/schema integrity on
  each applicable target. Use isolated synthetic tests for write paths. Confirm no duplicate
  workers or accidental replays. Roll back safely on failure or stop with a clear blocker.
- Record server and local results separately in Brain and the final handoff: release/tag/SHA,
  target, previous/current runtime versions, backup/rollback reference, restart, health,
  smoke-test results, timestamp and any blockers (no secrets or customer data). Do not say
  "release complete" until both applicable targets are updated, restarted and verified;
  distinguish published, deployed, verified and blocked. If access/approval is missing,
  record the exact remaining action and owner rather than claiming success.
- Keep main synchronized; remove only merged, verified temporary branches/worktrees.
  Preserve unmerged work, recovery evidence and backups.
