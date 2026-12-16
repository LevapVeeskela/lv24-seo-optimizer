# Releases

This page is the release runbook for `lv24-seo`. It covers the versioning contract, the tag-driven
PyPI workflow, the quality gate on the release SHA, and rollback and cost.

The pipeline is **release plumbing only**: it verifies the exact tagged commit (lint, types,
offline tests, schema drift, installed-wheel smoke), builds the sdist/wheel, publishes them to
PyPI with OIDC Trusted Publishing, publishes the thin `@lv24/seo` npm launcher with npm OIDC
trusted publishing, and publishes `server.json` to the MCP Registry. No long-lived NPM_TOKEN or
PyPI token exists. Engine `0.18.2` was published on PyPI, MCP Registry and npm on 2026-12-16 by [release run 49923105752](https://github.com/LevapVeeskela/lv24-seo-optimizer/actions/runs/49923105752) (notes: [`releases/0.18.2.md`](releases/0.18.2.md)); Engine `0.18.1` was published on PyPI, MCP Registry and npm on 2026-12-14 by [release run 49411678327](https://github.com/LevapVeeskela/lv24-seo-optimizer/actions/runs/49411678327) (notes: [`releases/0.18.1.md`](releases/0.18.1.md)); `0.18.0` was published the same day, and the original qualified npm archive was recovered by [workflow 49342963279](https://github.com/LevapVeeskela/lv24-seo-optimizer/actions/runs/49342963279). Engine `0.17.0` was published on 2026-12-06; `0.16.0` was published on PyPI on 2026-12-04. `0.15.4` was the earlier build (2026-11-20, notes:
[`releases/0.15.4.md`](releases/0.15.4.md)) on PyPI, npm and the MCP Registry. Desktop `0.9.9` is
the current desktop release, bundles engine `0.15.3`, requires engine `>= 0.15.3`, adds the
read-only Indexing automation card and shows OAuth readiness in the Connect card. `0.15.3` was
the crawl TLS/CJK/email release (2026-11-19, [`releases/0.15.3.md`](releases/0.15.3.md)); `0.15.2` was
the data-access status release (2026-11-18, [`releases/0.15.2.md`](releases/0.15.2.md)); `0.15.1` was
the placeholder client-id guard release (2026-11-18, [`releases/0.15.1.md`](releases/0.15.1.md));
`0.15.0` was
the four-rule-pack release (2026-11-18, [`releases/0.15.0.md`](releases/0.15.0.md)); `0.14.1` was
the hidden Windows scheduled jobs release (2026-11-18, [`releases/0.14.1.md`](releases/0.14.1.md));
`0.14.0` was
the OAuth readiness release (2026-11-18, [`releases/0.14.0.md`](releases/0.14.0.md)); `0.13.1` was
the previous release (2026-11-18, [`releases/0.13.1.md`](releases/0.13.1.md)); `0.13.0` the
OAuth connector release (2026-11-18, [`releases/0.13.0.md`](releases/0.13.0.md)); `0.12.2` the
Yandex 5xx mapping release (2026-11-17, [`releases/0.12.2.md`](releases/0.12.2.md)); `0.12.1` the
indexing client-lifecycle fix (2026-11-17, [`releases/0.12.1.md`](releases/0.12.1.md)); `0.12.0` the
quota-aware indexing automation release (2026-11-17, [`releases/0.12.0.md`](releases/0.12.0.md));
`0.11.0` the full-platform read-depth release (2026-11-17, [`releases/0.11.0.md`](releases/0.11.0.md));
`0.10.0` the Bing URL submission release (2026-11-17, [`releases/0.10.0.md`](releases/0.10.0.md));
`0.9.0` the Bing sitemap/IndexNow release (2026-11-17, [`releases/0.9.0.md`](releases/0.9.0.md));
`0.8.0` the CWV/schedule release (2026-11-16, [`releases/0.8.0.md`](releases/0.8.0.md)), `0.7.0` the
coverage release (2026-11-16, [`releases/0.7.0.md`](releases/0.7.0.md)), `0.6.0` the insights
release, and `0.5.3` the P0 hardening release.

| Artifact | Built by | Published by | Cost |
|---|---|---|---|
| PyPI sdist + wheel (`lv24-seo`) | [release workflow](../.github/workflows/release.yml) `build` job | `publish-pypi` job, OIDC, after the `verify` job passes on the same SHA | $0 (public repo, standard runner) |
| npm launcher (`@lv24/seo`) | `packages/npm` | `publish-npm` job, npm OIDC trusted publishing | $0 (public npm package) |
| `server.json` (MCP Registry) | this repository | `publish-mcp-registry` job, OIDC, automatic after PyPI | $0 |
| GHCR image (optional) | disabled job in `release.yml` | not enabled | public container package storage/egress free; build minutes still count |

See [0.18.2 release notes](releases/0.18.2.md).
It is not published merely by merging main. The release tag and registry publication
are separate, gated operations.

## Versioning policy

Versions follow [Semantic Versioning 2.0.0](https://semver.org/) with the usual pre-1.0 relaxation:

* **`0.MINOR.PATCH` (current).** `MINOR` may contain breaking changes; `PATCH` contains only fixes and
  additive, non-breaking changes. The first public release is `0.1.0`.
* **`1.0.0` and later.** Standard SemVer: breaking changes only in `MAJOR`.

The version must agree in six places, and the release workflow refuses a tag that disagrees with the
package metadata:

1. `pyproject.toml` → `[project] version`
2. `src/lv24_seo/__init__.py` → `__version__`
3. `server.json` → root `version`
4. `server.json` → `packages[0].version`
5. `packages/npm/package.json` → `version`
6. The Git tag `vX.Y.Z`

### What counts as breaking

The public contract is what users and agents can observe:

* **CLI.** Removing or renaming a command, subcommand or flag; changing a flag's meaning or a default
  that changes which data is selected; changing documented exit codes; removing `--json` from a
  command.
* **JSON envelope.** Removing or renaming top-level or per-command keys, changing a value's type or
  nullability, making an optional field required, or changing documented `error.code` values.
  Adding new keys is not breaking.
* **MCP surface.** Tool, resource and prompt names; required input fields, enums and types; output
  fields that consumers read. `schemas/tools.json` is the contract and is regenerated for every
  release. Adding a tool or an optional input is not breaking.
* **Configuration.** Removing or renaming a `seo.toml` key or an `LV24_SEO_*` environment variable;
  changing a default so existing configs behave differently; dropping Python 3.11 (the floor in
  `pyproject.toml`).
* **Stored data.** Dropping or rewriting user data without a migration, or making a newer SQLite
  schema unreadable by an older CLI without saying so.

Not breaking: new commands/tools/config keys with safe defaults, new optional flags, additive JSON
fields, report wording and internal refactors. HTML/Markdown report layout is best-effort; the JSON
envelope and `schemas/tools.json` are the stable surfaces.

Deprecate before removing: announce the change in `CHANGELOG.md`, warn at runtime for at least one
`MINOR` release, then remove it in the next `MINOR` (pre-1.0) or `MAJOR` (post-1.0).

## One-time setup

Complete these before the first tag. They are not automated by `release.yml`.

### 1. PyPI Trusted Publisher

The workflow uses OIDC, not a password or API token. On PyPI, open the project (or add a **pending
publisher** if the project does not exist yet) and configure exactly:

| Field | Value |
|---|---|
| PyPI project name | `lv24-seo` |
| Owner | `LevapVeeskela` |
| Repository name | `lv24-seo-optimizer` |
| Workflow name | `release.yml` |
| Environment name | `pypi` |

The environment name is part of the trust relationship: the workflow declares `environment: pypi`
and the PyPI form must match. A GitHub environment with the same name is created on first use; adding
required reviewers there is optional and free, but it turns every publish into a manual approval. If
you add deployment branch/tag rules to that environment, allow `v*` tags — a branch-only rule blocks
tag deployments.

Do **not** add a `PYPI_API_TOKEN` secret. The publish job has `id-token: write` and nothing else.

`uv.lock` must be committed (`git ls-files --error-unmatch uv.lock`). CI and the local release checks
rely on it for reproducible installs; without it `uv sync` resolves fresh versions and the tested
dependency set can drift from the tagged commit.

### 2. MCP Registry ownership marker

The MCP Registry verifies PyPI ownership by looking for this exact string in the published package
README (PyPI renders `README.md` as the project description; an HTML comment is preserved):

```markdown
<!-- mcp-name: io.github.LevapVeeskela/lv24-seo -->
```

Check it before building the first release:

```bash
grep -F 'mcp-name: io.github.LevapVeeskela/lv24-seo' README.md
```

If the command prints nothing, add the line to `README.md` **before** `uv build` and before tagging.
It must be part of the published `0.1.0` README; adding it in a later patch means the registry cannot
verify `0.1.0` retroactively.

### 3. `mcp-publisher` (manual repair only)

The release workflow publishes the registry entry itself with `mcp-publisher login github-oidc`
(`id-token: write`), so no credential or device flow is needed for a normal release. Install the CLI
locally only when you need to repair the registry without a new release:

Install the official CLI from the
[MCP Registry quickstart](https://modelcontextprotocol.io/registry/quickstart) (Homebrew or the
release archive). Local publishing uses the interactive GitHub device flow and stores its token in
`~/.config/mcp-publisher`; that token expires in roughly 20–30 minutes, which is why CI uses OIDC
instead.

GitHub login grants the `io.github.LevapVeeskela/*` namespace. The server name in `server.json` must
keep exactly one slash and match that namespace. The PyPI package entry passes `mcp serve` through
`packageArguments`, so clients launch `uvx lv24-seo mcp serve` rather than the bare CLI help.

### 4. npm (optional, `@lv24/seo`)

The npm package is a **thin launcher** (`packages/npm`): it forwards every argument to
`uvx --from lv24-seo lv24-seo …`. It contains no SEO logic, so publishing it never requires a Python
release to be repeated.

The `@lv24` organisation already exists (it hosts the `lv24-brain` packages). Authentication uses
**npm Trusted Publishing (OIDC)** — no long-lived token is stored in this repository.

One-time setup (interactive, needs npm 2FA):

```bash
npm login --auth-type=web
npm trust github @lv24/seo \
  --file release.yml \
  --repository LevapVeeskela/lv24-seo-optimizer \
  --allow-publish
```

Notes:

* npm requires CLI **≥ 11.5.1** and Node **≥ 22.14**; the release job pins Node 24 for that reason.
* A freshly created trust relationship must complete its **first publish within 2 days**, otherwise it
  expires and must be recreated.
* `package.json` → `repository.url` must match the GitHub repository exactly (it does).
* Provenance is generated automatically by trusted publishing on a public repo.
* On Windows the launcher only spawns a real `lv24-seo.exe` or an extensionless binary; a
  `lv24-seo.cmd` shim is skipped because Node cannot spawn it with `shell: false` (`EINVAL`).

Fallback if `npm trust` cannot target a package that does not exist yet: publish the first
version locally with a short-lived Granular Access Token (read/write on `@lv24`, 2FA bypass):

```bash
cd packages/npm
npm login
npm publish --access public
```

After the first publish, configure the trusted publisher for future releases and revoke the token.
The first publish **must** complete within 2 days of creating the trust relationship.

npm versions are immutable: publish a new patch version if `0.1.0` already exists. An npm-only fix does
not require a new PyPI release or a new tag — bump `packages/npm/package.json` and publish manually.

## Release checklist

### 0. Preconditions

```bash
git switch main
git pull --ff-only
git ls-files --error-unmatch uv.lock
grep -F 'mcp-name: io.github.LevapVeeskela/lv24-seo' README.md
```

The latest `ci` run on `main` must be green (lint, typecheck, tests, schemas, gitleaks). The tag
workflow does **not** rely on that alone: the `verify` job re-runs lint, types, offline tests,
schema drift and an installed-wheel smoke test on the **exact tagged commit**, and every publish
job needs it. Tag the exact commit whose CI run is green.

### 1. Bump the version and changelog

Update every version field listed in [Versioning policy](#versioning-policy). Then turn the changelog
into a release entry, keeping a fresh empty section on top:

```markdown
## [Unreleased]

## [X.Y.Z] - YYYY-MM-DD

### Added
...
```

Also update `README.md` status/install text if it still says a release is "planned". The npm launcher
(`packages/npm`) is a wrapper only — see the npm section above for its separate publish path.

### 2. Regenerate the MCP schemas

```bash
uv run python -m lv24_seo.mcp.registry --write
uv run python -m lv24_seo.mcp.registry --check
git diff -- schemas/tools.json
```

`--write` renders UTF-8 with LF on every OS (a shell `>` redirect in Windows PowerShell 5.1 would
write UTF-16 and corrupt the file); `--check` exits `1` when the checked-in file drifts from the
registry. The diff must contain only intended MCP surface changes. CI's `schemas` job regenerates
the same content and fails on drift.

### 3. Quality gate

```bash
uv sync --locked --extra dev
uv run pytest -q -m "not live and not network"
uv run ruff check .
uv run ruff format --check .
uv run mypy src
```

`live` and `network` tests require real tokens/internet and are excluded from CI; never run them as
part of a release gate unless you own the provider accounts.

### 4. Build and smoke-test the distributions

```bash
uv build
ls -lh dist/
rm -rf /tmp/wheel-smoke && python3 -m venv /tmp/wheel-smoke
/tmp/wheel-smoke/bin/pip install --quiet dist/lv24_seo-X.Y.Z-py3-none-any.whl
/tmp/wheel-smoke/bin/lv24-seo --help >/dev/null
/tmp/wheel-smoke/bin/lv24-seo export skills --out /tmp/skills-check
```

The isolated venv proves the wheel is whole without the source checkout: entry
point, imports and the packaged skills (`lv24_seo_skills/`). Never validate a
release against the editable install — it hides missing files such as an
unlisted `py.typed`.

### 5. Commit, wait for CI, tag

```bash
git add pyproject.toml uv.lock src/lv24_seo/__init__.py server.json packages/npm/package.json schemas/tools.json CHANGELOG.md README.md README.ru.md
git commit -m "[SEO](release) - vX.Y.Z"
git push origin main
# Wait for the ci workflow on this commit to pass.
git tag -a "vX.Y.Z" -m "vX.Y.Z"
git push origin "vX.Y.Z"
```

Pushing the tag triggers `release.yml`. The build job checks the lockfile, tag and version
alignment, then builds and uploads an artifact for 7 days. The `verify` job checks the same SHA;
only then do the `publish-pypi` / `publish-npm` / `publish-mcp-registry` jobs run. A manual
`workflow_dispatch` is a build-only dry run unless it is run on a `v*` tag ref.

### 6. Watch the workflow

Actions → **release**, or:

```bash
gh run list --workflow release.yml --limit 1
gh run watch <run-id>
```

If the `pypi` environment has required reviewers, approve the deployment. A successful run ends with
the `publish-pypi` job green and “Successfully published” in the upload step. A failed upload cannot
be fixed by re-running the same tag: PyPI versions are immutable (see [Rollback](#rollback)).

### 7. Verify PyPI and `uvx`

```bash
uvx --from lv24-seo==X.Y.Z lv24-seo version
uvx --from lv24-seo lv24-seo version
curl -fsS https://pypi.org/pypi/lv24-seo/json \
  | python -c "import json,sys; print(json.load(sys.stdin)['info']['version'])"
```

Both `uvx` commands must print `X.Y.Z`; the unpinned one proves the new version is the resolver's
default. If `uvx` has a cached older build, add `--refresh`.

### 8. MCP Registry (automatic)

The `publish-mcp-registry` job runs after PyPI accepted the version and publishes `server.json` with
`mcp-publisher login github-oidc` — no device flow, no stored token. It resolves the version from the
tag (or from `server.json` on a manual dispatch), validates the manifest, skips versions that are
already in the registry, and publishes the rest.

Normal release: nothing to do. Watch the job in the same `release` run.

Repair without a new release (for example after a registry outage):

```bash
gh workflow run release.yml --ref main -f publish_registry=true
```

This reads the current `server.json` on `main`, so the version must already exist on PyPI. For a local
repair, `mcp-publisher login github` + `mcp-publisher publish` still works but the token expires fast.

Verify:

```bash
curl -fsS "https://registry.modelcontextprotocol.io/v0/servers?search=io.github.LevapVeeskela%2Flv24-seo"
```

Confirm the registry shows `version` `X.Y.Z`, `isLatest: true` and the package `lv24-seo` version
`X.Y.Z`. If `validate` reports that the `$schema` URL is deprecated, update `server.json` and this
document in the same change; do not publish with a deprecation warning.

### 9. Post-release

* Create GitHub release notes for the tag (optional; PyPI remains the canonical artifact):
  `gh release create vX.Y.Z --title vX.Y.Z --notes-from-tag`.
* Update README install/status text and any docs that still describe the previous version.
* Announce only after PyPI and the registry are verified.

## Rollback

### A bad PyPI release

PyPI files are immutable. You cannot delete and re-upload the same version.

1. **Yank** the release in the PyPI UI: `https://pypi.org/manage/project/lv24-seo/releases/` → select
   the version → **Options → Yank release**, with a reason (for example, “0.1.0: broken MCP stdio
   handshake”). Yanking hides the version from new resolves but keeps it installable by exact pin, so
   existing lockfiles do not break.
2. Fix the defect on `main`, bump **PATCH**, and repeat the checklist. Never reuse the yanked version
   number.
3. If the release is compromised, yank it, rotate any provider credentials that could be affected
   (the pipeline stores no PyPI token), publish a fixed patch and follow `SECURITY.md`.

### Tag rules

**Never move a published tag** (`git tag -f`, `git push --force`). PyPI artifacts, provenance and
users' pins refer to the tagged commit; rewriting the tag makes the release unreproducible.

| Situation | Action |
|---|---|
| Tag pushed; workflow failed before PyPI accepted the upload | Prefer fix-forward with a new PATCH. If the tag was never published and never announced, you may delete the remote tag and re-tag the fixed commit. |
| PyPI accepted the files | Keep the tag. Yank on PyPI and publish a new PATCH. |
| Wrong commit tagged; nothing published | Delete the remote tag and tag the correct commit (no force-move of a published tag). |
| Version already exists on PyPI | Bump PATCH; do not delete or overwrite. |

Deleting a tag that never reached PyPI (use with care, and only before announcement):

```bash
git push origin :refs/tags/vX.Y.Z
```

### MCP Registry

Registry versions are additive: publish a new `server.json` version after the fixed PyPI release;
the previous version remains visible. If a version must be retired, use the publisher's `status`
command (check `mcp-publisher status --help` for the current flags) rather than editing published
metadata in place.

### Data and configuration

The SQLite store under `data/` is user data. Releases must ship forward migrations; there is no
automatic downgrade. Before upgrading, run `lv24-seo backup create --out ABS` (or copy
`data/seo.sqlite3` and its `-wal`/`-shm` sidecars). To roll back a bad CLI, inspect the archive with
`lv24-seo backup restore --to ABS` (new directory, no token) or replace the workspace with
`lv24-seo backup restore --config ABS` (two-phase: plan, then `--allow-write --confirm TOKEN`), or
copy the backup back, then install the previous version explicitly with
`uvx --from lv24-seo==PREVIOUS`. Keep `seo.toml` in version control so config changes are reviewable.

## Cost

The policy is **zero spend**:

* **GitHub Actions:** a public repository with standard `ubuntu-latest` runners is free. This workflow
  uses two short jobs, no matrix, no larger runners, `timeout-minutes: 10` per job and 7-day artifact
  retention. A private repository consumes included minutes and then bills per minute; artifact
  storage beyond the quota is billed too. Check the repository plan before making it private.
* **PyPI:** free. No paid plan, no token secret, OIDC only.
* **MCP Registry:** free. Publishing is automatic after PyPI, so it consumes the same two
  release jobs and no extra minutes beyond them.
* **GHCR (disabled):** public container packages are free to store and pull, but building and pushing
  still consumes Actions minutes. The optional job in `release.yml` stays commented until a Dockerfile
  exists and the first PyPI release is green.
* **No paid features** are enabled: no larger runners, no matrix expansion, no marketplace actions
  with paid tiers, no long-lived registry/PyPI tokens.

GitHub's free-tier terms can change; re-check them before enabling a new job or changing repository
visibility.

## Verify the release plumbing locally

```bash
python -c "import json,pathlib; d=json.loads(pathlib.Path('server.json').read_text(encoding='utf-8')); assert d['name'].count('/') == 1; assert d['packages'][0]['registryType'] == 'pypi'; print('server.json ok:', d['name'], d['version'])"
```

```bash
python -c "import yaml,pathlib; yaml.safe_load(pathlib.Path('.github/workflows/release.yml').read_text(encoding='utf-8')); print('release.yml parses')"
```

PyYAML follows YAML 1.1 and reads the `on:` key as boolean `True`; that is a parser quirk, not an
invalid workflow. GitHub reads YAML 1.2. If `actionlint` is installed, it is the better check:

```bash
actionlint .github/workflows/release.yml
```

`mcp-publisher validate server.json` is the authoritative manifest check; a JSON parse only proves
the file is syntactically valid.

## Recovering a failed npm upload without retagging

If a tagged release qualified its distributions and PyPI succeeded but npm failed, keep the tag and original artifact bytes immutable. After merging a reviewed workflow repair, the repository owner can dispatch the recovery-only mode:

```bash
gh workflow run release.yml --ref main -f recover_npm_run=49330045717 -f recover_npm_tag=v0.18.0
```

Use the original tagged run ID and tag for the affected release, before its artifact retention expires. The recovery checks repository, tag SHA, run identity and successful build, verification and PyPI jobs, then downloads the original qualified tarball, verifies its digest and package identity and compares the public PyPI file inventory with the receipt. A version already present on npm is accepted only if its integrity matches those bytes. Any other registry error fails closed. The retry publishes the absolute local archive path using the existing OIDC trusted publisher; it does not rebuild packages, move tags, change versions or retry PyPI/MCP. The recovery workflow commit and original artifact source commit are distinct and recorded.
