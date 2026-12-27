<p align="center">
  <img src="assets/logo.png" alt="mcpidian logo" width="180" />
</p>

# mcpidian

Generalized git-backed Obsidian & Quartz vault MCP server using [FastMCP](https://gofastmcp.com/) (Streamable HTTP + stdio). Extracted from Forge MCP so a single package can expose any Obsidian or Quartz vault — including vaults stored in a subdirectory of an existing Git repository (e.g., `homelabbr/wiki`).

## Tools

| Tool | Access | Description |
| --- | --- | --- |
| `search` | read | Case-insensitive full-text / regex search over `.md` and `.base` files |
| `read` | read | Read a note, `.base`, `.canvas`, or text attachment by vault-relative path |
| `list_notes` | read | Tree listing of folders and vault notes up to `depth` |
| `query` | read | Frontmatter database query (`where`, `folder`, `fields`, `limit`) |
| `write` | write | Create or overwrite a note, then commit and push |
| `patch` | write | Exact single-match find/replace in a note, then commit and push |
| `set_properties` | write | Surgical YAML frontmatter updates without touching the note body |
| `recent` | read | Recent git commits touching `MCPIDIAN_ROOT` |

## Vault access and Git sync

The MCP tools handle permissions and note transformations. `VaultRepository` serializes reads and edits within one server instance. A read holds the lock through the entire operation, so a long search can delay writes. Use a dedicated checkout because the lock cannot coordinate other processes.

With a remote configured, each edit pulls with `--rebase` before resolving the path and computing the new content. Reads refresh at most once per `MCPIDIAN_PULL_SECONDS`. Git can refuse a pull if the checkout has uncommitted work.

Each changed note gets its own commit as `<MCPIDIAN_NAME>-mcp: <message>` with `Via <MCPIDIAN_NAME> MCP (<client>).` Unrelated staged files stay staged. A push publishes the branch, including any earlier local commits. After a failed push, the server pulls with rebase and retries once. The returned commit ID reflects the final local HEAD.

If a rebase conflicts, the server aborts the rebase it started and keeps the local commits. Inspect `git status` and `git log`, reconcile the branch with its upstream, and push before repeating the edit. An unchanged note does not trigger a push.

## Configuration

`VAULT_*` and `FORGE_*` environment variables are supported as fallbacks for backwards compatibility.

| Variable | Fallbacks | Default | Purpose |
| --- | --- | --- | --- |
| `MCPIDIAN_NAME` | `VAULT_NAME` | `vault` | MCP server name, scope prefix (`<name>:read`, `<name>:write`), commit prefix |
| `MCPIDIAN_ROOT` | `VAULT_ROOT`, `FORGE_ROOT` | cwd | Path to the vault root (strict sandbox boundary; can be a git subdir) |
| `MCPIDIAN_DESCRIPTION` | `VAULT_DESCRIPTION` | auto | Preamble prepended to the instructions file |
| `MCPIDIAN_INSTRUCTIONS_FILE` | `VAULT_INSTRUCTIONS_FILE` | `AGENTS.md` | Vault-relative markdown guide sent as MCP instructions |
| `MCPIDIAN_TOKENS` | `VAULT_TOKENS`, `FORGE_TOKENS` | `""` | Comma-separated `client:token:rw\|ro` entries |
| `MCPIDIAN_HOST` | `VAULT_HOST`, `FORGE_HOST` | `127.0.0.1` | Bind host for HTTP transport |
| `MCPIDIAN_PORT` | `VAULT_PORT`, `FORGE_PORT` | `8790` | Bind port for HTTP transport |
| `MCPIDIAN_HTTP_PATH` | `VAULT_HTTP_PATH` | `/mcp` | Streamable HTTP endpoint path |
| `MCPIDIAN_ALLOWED_HOSTS` | `VAULT_ALLOWED_HOSTS`, `FORGE_ALLOWED_HOSTS` | `""` | Extra `Host` headers allowed (e.g. Tailscale MagicDNS FQDN) |
| `MCPIDIAN_BLOCKED_TOP` | `VAULT_BLOCKED_TOP` | `.git,.obsidian,tools,.agents,.claude` | Top-level dirs blocked from writes and listings (`.git` always blocked from reads) |
| `MCPIDIAN_READONLY_TOP` | `VAULT_READONLY_TOP` | `""` | Top-level dirs readable/searchable but rejected on write (e.g. `raw`) |
| `MCPIDIAN_WRITABLE_EXT` | `VAULT_WRITABLE_EXT` | `.md,.base,.canvas` | Allowed file extensions for writes |
| `MCPIDIAN_PUSH` | `VAULT_PUSH`, `FORGE_PUSH` | `1` | Set `0` to commit locally without pushing |
| `MCPIDIAN_PULL_SECONDS` | `VAULT_PULL_SECONDS`, `FORGE_PULL_SECONDS` | `60` | Minimum seconds between `git pull --rebase` on reads |
| `MCPIDIAN_ALLOW_NO_AUTH` | `VAULT_ALLOW_NO_AUTH`, `FORGE_ALLOW_NO_AUTH` | `0` | Set `1` for local unauthenticated HTTP testing on localhost |
| `MCPIDIAN_GIT` | `VAULT_GIT` | `auto` | Set `0` to disable git operations |

## Deployment Example (Subdirectory Vault on Linux + Tailscale Serve)

1. Clone and install:
   ```sh
   git clone https://github.com/carteakey/mcpidian.git ~/services/mcpidian
   cd ~/services/mcpidian && uv sync
   ```
2. Create `~/.config/homelabbr-mcp/env` (`chmod 600`):
   ```sh
   MCPIDIAN_NAME=homelabbr
   MCPIDIAN_ROOT=/home/pi/repos/homelabbr/wiki
   MCPIDIAN_HOST=127.0.0.1
   MCPIDIAN_PORT=8791
   MCPIDIAN_ALLOWED_HOSTS=raspberrypi-1.llama-alnair.ts.net
   MCPIDIAN_READONLY_TOP=raw
   MCPIDIAN_TOKENS=yeti:<hex-token>:rw,m1:<hex-token>:rw
   ```
3. Run via `systemd --user` (see `deploy/systemd/mcpidian.service`) and expose over Tailscale Serve:
   ```sh
   tailscale serve --bg --set-path /homelabbr-mcp http://127.0.0.1:8791
   ```
   The MCP endpoint is then reachable on the tailnet at `https://raspberrypi-1.llama-alnair.ts.net/homelabbr-mcp/mcp`.
