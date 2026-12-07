# braindongle MCP server

`bdongle serve` also speaks MCP at `/mcp` (streamable HTTP). It offers three tools:

- `lessons(cwd, git_remote?, language?, limit?)`: Ryan's live lessons for a working directory.
- `search(query, project?, since?, corrected?, limit?)`: past agent sessions (episodes).
- `remember(text, cwd?, git_remote?, scope?)`: queue a "remember this"; the nightly dream files it as a candidate
  lesson. See what is queued with `bdongle remembered`.

The server URL and the token file are in `hooks/README.md` (*Token and URL*). Below, `<token>` is the contents of
that file and the URL is `http://brain-dongle:8765/mcp`. Every request needs the bearer token.

## Claude Code

    claude mcp add --transport http braindongle http://brain-dongle:8765/mcp --header "Authorization: Bearer <token>"

## Codex CLI

Add to `~/.codex/config.toml`, and export the token in the shell that starts Codex
(`export BDONGLE_TOKEN=$(cat ~/.config/bdongle/token)`):

    [mcp_servers.braindongle]
    url = "http://brain-dongle:8765/mcp"
    bearer_token_env_var = "BDONGLE_TOKEN"

## pi

pi has no built-in MCP client. Install the adapter, `pi install npm:pi-mcp-adapter`, then add to
`~/.config/mcp/mcp.json` (or a project `.mcp.json`):

    {
      "mcpServers": {
        "braindongle": {
          "url": "http://brain-dongle:8765/mcp",
          "headers": { "Authorization": "Bearer ${BDONGLE_TOKEN}" }
        }
      }
    }

Export `BDONGLE_TOKEN` in the shell that starts pi.

## What was checked

Checked on 2026-12-07 against the installed clients:

- Claude Code 2.1.337: `claude mcp add --help` shows the `--transport http` and `--header` forms used above. The
  command was not run against a live session.
- Codex CLI 0.174.0: `codex mcp add braindongle --url ... --bearer-token-env-var BDONGLE_TOKEN`, run with a
  throwaway `CODEX_HOME`, wrote exactly the `[mcp_servers.braindongle]` block above. Codex was not connected to the
  server.
- pi: `pi-mcp-adapter` 2.34.0 is installed. Its README documents the config files, the `mcpServers` key, `url`, and
  `headers` with `${VAR}` interpolation. pi itself was not started and the adapter was not connected to the server.
