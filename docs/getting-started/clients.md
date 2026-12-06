---
title: "Clients"
description: "Register rgis-mcp over stdio with Claude Code, Claude Desktop, Codex CLI, Gemini CLI, Goose, OpenCode, VS Code or any other client."
type: Guide
tags:
  - getting-started
  - clients
  - claude-code
  - codex
  - gemini
  - goose
generated:
  by: "claude/opus-5.5"
  at: "2026-12-03T00:00:00Z"
sources:
  - id: claude-code-mcp
    resource: "https://docs.claude.com/en/docs/claude-code/mcp"
    title: "Claude Code: MCP"
    author: "team:anthropic"
  - id: codex-mcp
    resource: "https://developers.openai.com/codex/cli/"
    title: "OpenAI Codex CLI"
    author: "team:openai"
  - id: gemini-mcp
    resource: "https://github.com/google-gemini/gemini-cli/blob/main/docs/tools/mcp-server.md"
    title: "Gemini CLI: MCP servers"
    author: "team:google"
  - id: goose-ext
    resource: "https://goose-docs.ai/docs/getting-started/using-extensions"
    title: "Goose: Using extensions"
    author: "team:block"
  - id: opencode-mcp
    resource: "https://opencode.ai/docs/mcp-servers/"
    title: "OpenCode: MCP servers"
    author: "team:opencode"
  - id: vscode-mcp
    resource: "https://code.visualstudio.com/docs/copilot/chat/mcp-servers"
    title: "VS Code: Use MCP servers"
    author: "team:microsoft"
status: draft
stale_after: "2027-06-03T00:00:00Z"
---

# Clients

Local clients start rgis-mcp themselves over **stdio**; a hosted server is reached over
**Streamable HTTP** (see [HTTP](http.md)). The examples use `rgis-mcp` on your `PATH` (see
[Install](install.md)). When a client does not share your shell's `PATH`, use the
absolute path that `command -v rgis-mcp` prints, or `uv` with
`--directory /path/to/rgis-mcp run rgis-mcp` for a development clone. JSON-configured
clients do not expand `~` or `$HOME`.

rgis-mcp needs no account, key or environment variable. Settings such as a different
GSToRE base URL go in the client's `env` block as `RGIS_MCP_<SECTION>__<FIELD>` (see
[Configuration](configuration.md)).

## Claude Code

```bash
claude mcp add rgis -s user -- rgis-mcp
claude mcp list
```

`-s user` makes the server available in every project[^claude-code-mcp].

## Claude Desktop

Edit `claude_desktop_config.json` and restart the app:

- macOS: `~/Library/Application Support/Claude/claude_desktop_config.json`
- Windows: `%APPDATA%\Claude\claude_desktop_config.json`
- Linux: `~/.config/Claude/claude_desktop_config.json`

```json
{
  "mcpServers": {
    "rgis": {
      "command": "/absolute/path/to/rgis-mcp",
      "args": []
    }
  }
}
```

## Codex CLI

```bash
codex mcp add rgis -- rgis-mcp
codex mcp list
```

This writes the server into `~/.codex/config.toml`[^codex-mcp]. Without the CLI, add the
table yourself:

```toml
[mcp_servers.rgis]
command = "/absolute/path/to/rgis-mcp"
args = []
```

## Gemini CLI

```bash
gemini mcp add --scope user rgis rgis-mcp
gemini mcp list
```

or add the entry to `~/.gemini/settings.json`[^gemini-mcp]:

```json
{
  "mcpServers": {
    "rgis": {
      "command": "/absolute/path/to/rgis-mcp",
      "args": []
    }
  }
}
```

## Goose

Add an extension to `~/.config/goose/config.yaml` (Windows:
`%APPDATA%\Block\goose\config\config.yaml`)[^goose-ext], then restart Goose. `goose
configure` then *Add Extension* and *Command-line Extension* does the same interactively.

```yaml
extensions:
  rgis:
    enabled: true
    type: stdio
    name: rgis
    cmd: /absolute/path/to/rgis-mcp
    args: []
    envs: {}
    timeout: 300
```

## OpenCode

Add to `~/.config/opencode/opencode.json`[^opencode-mcp]:

```json
{
  "mcp": {
    "rgis": {
      "type": "local",
      "command": ["/absolute/path/to/rgis-mcp"],
      "enabled": true
    }
  }
}
```

## VS Code

Add to `.vscode/mcp.json` in a workspace, or to your user configuration[^vscode-mcp]:

```json
{
  "servers": {
    "rgis": {
      "type": "stdio",
      "command": "/absolute/path/to/rgis-mcp",
      "args": []
    }
  }
}
```

## Any other stdio client

Run `rgis-mcp` (the same as `rgis-mcp --transport stdio`). The server speaks MCP
2026-07-28. Under stdio, logs go to stderr, so they never mix with the protocol on stdout.

## A hosted server (HTTP)

```bash
claude mcp add --transport http rgis https://rgis-mcp.example.org/mcp
```

All seven tools work over HTTP. The planned raster tool (`rgis_get_raster_subset`, v0.3)
will be stdio-only.

[^claude-code-mcp]: Claude Code: MCP. <https://docs.claude.com/en/docs/claude-code/mcp>
[^codex-mcp]: OpenAI Codex CLI. <https://developers.openai.com/codex/cli/>
[^gemini-mcp]: Gemini CLI: MCP servers. <https://github.com/google-gemini/gemini-cli/blob/main/docs/tools/mcp-server.md>
[^goose-ext]: Goose: Using extensions. <https://goose-docs.ai/docs/getting-started/using-extensions>
[^opencode-mcp]: OpenCode: MCP servers. <https://opencode.ai/docs/mcp-servers/>
[^vscode-mcp]: VS Code: Use MCP servers. <https://code.visualstudio.com/docs/copilot/chat/mcp-servers>
