# Releasing rgis-mcp

This is the single checklist for releases and for making the repository public. Every
outward step (push, tag, visibility, repository variables, PyPI, the MCP registry, the
featuring pull requests, anything sent to EDAC) is done **by the owner, by hand**. Nothing
in this repository does any of them automatically.

rgis-mcp is an independent client by IDSS-MESA at the University of New Mexico. It is not
operated or endorsed by EDAC.

## How the gates work

| What | Runs when | Publishes when |
|---|---|---|
| `.github/workflows/ci.yml` | every push and PR | never: tests, the dist checks and an offline Docker smoke only |
| `.github/workflows/release.yml` `verify` | a pushed `v*` tag, or a manual run | never: tests, build, `check_release --tag`, `check_dist`, `twine check` |
| `release.yml` `publish-pypi`, `github-release` | after `verify` | **all** of: `github.event.repository.visibility == 'public'`; the repository variable `PUBLISH_ENABLED` is `true`; a `v*` tag on `main` (or a manual run whose `confirm` is exactly `publish <tag>`); the `pypi` environment's reviewer approves |
| `.github/workflows/docs.yml` deploy | push to `main` | **all** of: visibility is `public`; the repository variable `RGIS_DOCS_DEPLOY` is `true`; ref `main`; not a pull request |

Both gates compare `visibility` as a string, so they fail closed if the field is missing.
While the repository is private, a pushed tag (v0.1.0 included) runs `verify` only; the step
summary reads `publish=false (visibility=private, PUBLISH_ENABLED=unset, event=push)`.

No container image is pushed anywhere. The MCP registry entry is published by hand.

## Every release (private or public)

1. Make sure the `## [Unreleased]` section of CHANGELOG.md lists the changes.
2. Set the version everywhere at once:

   ```bash
   uv run python scripts/bump_version.py X.Y.Z --date YYYY-MM-DD --dry-run   # review the diff
   uv run python scripts/bump_version.py X.Y.Z --date YYYY-MM-DD
   ```

   It edits `src/rgis_mcp/__init__.py`, `server.json` (both versions), `CITATION.cff`
   (`version`, `date-released`) and CHANGELOG.md (Unreleased moves under a dated heading).
   It refuses (exit 2, nothing written) a version that is not newer, an existing section, an
   empty Unreleased section or a bad date. If the tag date slips, re-date with
   `bump_version.py --date YYYY-MM-DD` (no version).
3. Check locally:

   ```bash
   uv run python scripts/check_release.py
   uv build && uv run python scripts/check_dist.py dist
   uv run pytest -q
   ```

4. The owner commits, opens the PR and merges it once CI is green.
5. The owner tags the merge commit on `main` and pushes the tag:
   `git tag -a vX.Y.Z -m "rgis-mcp X.Y.Z" && git push origin vX.Y.Z`.
   While private, this runs `verify` only. v0.1.0 is tagged after three green nightly live
   checks (`.github/workflows/live.yml`).

## Going public (once, in this order)

Tick each item; do not skip ahead.

1. **EDAC awareness.** Done: the owner confirmed on 2026-12-06 that EDAC knows about
   rgis-mcp, so no Q9 note or acknowledgement wait is needed (research/questions.md).
2. **Q1 decision (licence).** The owner decides whether Q1 (RGIS terms of use and
   redistribution) must be answered before going public, and records the decision in
   DESIGN.md §8 and research/questions.md so the two agree. **Done (2026-12-14): the owner
   decided to go public before Q1 is answered.** Until Q1 is settled:
   - the sdist ships no tests or recorded fixtures (`pyproject.toml` sdist `include`,
     enforced by `scripts/check_dist.py`);
   - the licence block stays `"status": "unverified"` (D10).
3. **History scan.** Making the repository public publishes every commit, not just the
   current tree that CI's leak-check greps. Run:

   ```bash
   python3 scripts/check_history.py
   ```

   It reads the leak regex and exemptions from the `leak-check` step of ci.yml and scans
   every blob of every commit on every ref (decompressing `*.gz`), plus commit messages and
   annotated tags. It must print `history clean` (done 2026-12-14: clean, 9 commits). If it reports findings, stop: the history
   has to be rewritten (an owner decision) before the visibility flip, then re-run the scan.
4. **Owner review of `research/`.** Read the dossier, `evidence.json`, the probe output,
   `questions.md`, any EDAC email draft, and the RESEARCH.md wording about what the upstream
   error pages expose (E20). Remove or reword anything that should not be public, then re-run
   step 3.
5. **README.** In the commit that goes public, update the README status block for the
   public release. The `publish-pypi` job refuses a README that still contains a
   `prerelease-banner` marker or a repository-relative link (PyPI freezes the description
   at upload).
6. **Switches, in this order.** The publish gates go in place *before* anything can
   publish: GitHub creates an environment that a job names but that does not exist yet, and
   that auto-created environment has **no** reviewer. Until item 4 below is done, push no
   `v*` tag **and run no manual Release dispatch** (a dispatch with `confirm` set for an
   existing tag such as v0.1.0 would otherwise publish without review).
   1. **Visibility:** Settings, General, Danger zone, Change visibility to public.
   2. **`pypi` environment and tag ruleset:** in GitHub, Settings, Environments, create the
      `pypi` environment with the owner as required reviewer (optionally limit its
      deployment tags to `v*`). Then Settings, Rules, add a tag ruleset protecting `v*`.
      Open the environment again and confirm the reviewer is listed.
   3. **PyPI trusted publisher:** on PyPI, add a pending trusted publisher with owner
      `idss-mesa`, repository `rgis-mcp`, workflow `release.yml`, environment `pypi`.
   4. **`PUBLISH_ENABLED`, last:** Settings, Secrets and variables, Actions, Variables:
      `PUBLISH_ENABLED=true`. Only now can `publish-pypi` run, and only after the `pypi`
      reviewer approves. Then release with the steps above (`bump_version.py`, PR, tag).
      Approve the `pypi` deployment when asked, and check the PyPI page.
   5. **`RGIS_DOCS_DEPLOY`:** first set Settings, Pages, Source to "GitHub Actions"; then
      add the variable `RGIS_DOCS_DEPLOY=true`, re-run the Documentation workflow on `main`
      and check `https://idss-mesa.github.io/rgis-mcp/` (pages launch with status draft).
      The site builds with Zensical from `mkdocs.yml` (`requirements-docs.txt` pins it).
   6. **MCP registry:** after PyPI shows the version, from a checkout of the tag:

      ```bash
      mcp-publisher login github
      mcp-publisher publish          # reads server.json (io.github.idss-mesa/rgis-mcp)
      ```

      The owner must be a public member of the idss-mesa organisation, and the PyPI
      description must contain the `<!-- mcp-name: io.github.idss-mesa/rgis-mcp -->`
      marker (README.md). Check the subcommands with `mcp-publisher --help` first.
   7. **Featuring pull requests** (DESIGN.md §7), opened by the owner from drafts the owner
      has reviewed:
      - A.2 `idss-mesa/idss-mesa.github.io`: `okf/concepts/rgis-mcp.md`, the `okf/index.md`
        bullet, the `SUBSITES` entry, the `robots.txt` Sitemap line and a dated
        `okf/log.md` entry; then `python3 scripts/gen_agent_surface.py`.
      - B.1–B.3 `idss-mesa/docs`: `docs/servers/rgis-mcp.md`, the install.sh flag and image
        pre-install decision, and the `llms.txt` regeneration.

To stop publishing at any time, delete `PUBLISH_ENABLED` or `RGIS_DOCS_DEPLOY` (or set them
to anything but `true`). A release already on PyPI can be yanked but not replaced.

## Docker

The image is built locally or in CI; it is not pushed. It runs the stateless HTTP transport
on `0.0.0.0:8080` as uid 10001, with the Host allow-list set to `localhost:8080,127.0.0.1:8080`
by default (fails closed; set `RGIS_MCP_SERVER__PUBLIC_BASE_URL` or
`RGIS_MCP_SERVER__ALLOWED_HOSTS` behind a proxy) and the disk cache on the
`/var/cache/rgis-mcp` volume (capped by `RGIS_MCP_CACHE__DISK_MAX_MB`; one container per
volume).

```bash
docker compose up -d                       # 127.0.0.1:8080/mcp, /healthz, /readyz
docker build -t rgis-mcp:ci .
docker run -d --name rgis --network none --read-only --tmpfs /tmp \
  -e RGIS_MCP_CATALOG__INDEX_REFRESH=false rgis-mcp:ci
V=$(uv run python -c "import rgis_mcp; print(rgis_mcp.__version__)")
docker exec -i rgis python - --expect-version "$V" --expect-host-guard < scripts/docker_smoke.py
```

Pins: the Python base image is pinned by version and digest; the uv image is pinned by
version (`UV_VERSION` in ci.yml and release.yml must equal it). Add the uv `@sha256` digest
when uv is next bumped (`docker buildx imagetools inspect ghcr.io/astral-sh/uv:<version>`).

## Script reference

| Script | Network | What it does |
|---|---|---|
| `scripts/bump_version.py` | none | Sets the version and dates in the four release files. |
| `scripts/check_release.py [--tag vX.Y.Z]` | none | The versions, dates, mcp-name marker and tag agree. |
| `scripts/check_dist.py dist` | none | Wheel and sdist contents, metadata, size, and the ci.yml leak rule. |
| `scripts/check_history.py` | none | The ci.yml leak rule over the whole git history. |
| `scripts/docker_smoke.py` | the local server only | Health, readiness, tools, resources and the host guard of a running container. |
| `scripts/install.sh` | none (`uv sync` if the venv is missing) | Registers this clone's server with Claude Code, Claude Desktop, Codex, Gemini, Goose and OpenCode. |
