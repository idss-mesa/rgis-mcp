# Changelog

All notable changes to this project are recorded here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow
[SemVer](https://semver.org/).

## [Unreleased]

### Added

- M0 scaffold:
  - Architecture (`DESIGN.md`, D1–D18) and verified GSToRE facts (`RESEARCH.md`).
  - The 2026-12-02 multi-agent research dossier and evidence, with leaked upstream internals redacted.
  - Questions for EDAC.
- Package skeleton adapted from `idss-mesa/ameriflux-mcp`:
  - registry, MCP 2026-07-28 adapter, config, errors, sanitizer, GSToRE route templates and allow-list, stdio and stateless HTTP transports;
  - `rgis_ping`;
  - conformance, transport, config and probe-safety tests.
- `scripts/probe_api.py`, a GET/HEAD-only probe of at most 12 requests with an offline `--selftest`.
- CI: ruff, mypy, pytest on Python 3.11–3.13, MCP conformance, and a leak check.
- Hardening from an independent multi-agent review of the scaffold:
  - **Allow-list:** `check_url` refuses userinfo, non-443 ports, percent-encoded or backslash traversal, and forbidden routes even with a trailing slash. Route parts are validated and quoted. `base_url` must be allow-listed when the config loads.
  - **Error mapping:** an allow-list refusal returns `upstream_forbidden` rather than `internal_error`.
  - **Probe:** it re-checks and counts every redirect hop.
  - **Sanitizer:** it now also removes hostname:port pairs, IPv6 addresses, more server paths, the query DSL, Java frames and class names.
  - **Config:** malformed or non-UTF-8 files exit 2, and `upstream.user_agent_suffix` is honoured.
  - **Tests:** any unexpected network request now fails the test.
  - **Evidence:** fully scrubbed of Elasticsearch internals and local paths.
