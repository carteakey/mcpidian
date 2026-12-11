# vault-mcp

Generalized git-backed Obsidian vault MCP server using [FastMCP](https://gofastmcp.com/) (Streamable HTTP + stdio). Extracted from Forge MCP so the same server binary/package can expose any Obsidian vault — including vaults stored in a subdirectory of an existing Git repository (e.g., `homelabbr/wiki`).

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
| `recent` | read | Recent git commits touching `VAULT_ROOT` |

Every write pulls `--rebase`, commits as `<VAULT_NAME>-mcp: <message>` (with `Via <VAULT_NAME> MCP (<client>).`), and pushes. On a push conflict it retries once with `pull --rebase`; if rebase conflicts, it aborts and resets cleanly so nothing half-merged is saved.

## Configuration

| Variable | Fallback | Default | Purpose |
| --- | --- | --- | --- |
| `VAULT_NAME` | — | `vault` | MCP server name, scope prefix (`<name>:read`, `<name>:write`), commit prefix |
| `VAULT_ROOT` | `FORGE_ROOT` | cwd | Path to the vault root (strict sandbox boundary; can be a git subdir) |
| `VAULT_DESCRIPTION` | — | auto | Preamble prepended to the instructions file |
| `VAULT_INSTRUCTIONS_FILE` | — | `AGENTS.md` | Vault-relative markdown guide sent as MCP instructions |
| `VAULT_TOKENS` | `FORGE_TOKENS` | `""` | Comma-separated `client:token:rw\|ro` entries |
| `VAULT_HOST` | `FORGE_HOST` | `127.0.0.1` | Bind host for HTTP transport |
| `VAULT_PORT` | `FORGE_PORT` | `8790` | Bind port for HTTP transport |
| `VAULT_HTTP_PATH` | — | `/mcp` | Streamable HTTP endpoint path |
| `VAULT_ALLOWED_HOSTS` | `FORGE_ALLOWED_HOSTS` | `""` | Extra `Host` headers allowed (e.g. Tailscale MagicDNS FQDN) |
| `VAULT_BLOCKED_TOP` | — | `.git,.obsidian,tools,.agents,.claude` | Top-level dirs blocked from writes and listings (`.git` always blocked from reads) |
| `VAULT_READONLY_TOP` | — | `""` | Top-level dirs readable/searchable but rejected on write (e.g. `raw`) |
| `VAULT_WRITABLE_EXT` | — | `.md,.base,.canvas` | Allowed file extensions for writes |
| `VAULT_PUSH` | `FORGE_PUSH` | `1` | Set `0` to commit locally without pushing |
| `VAULT_PULL_SECONDS` | `FORGE_PULL_SECONDS` | `60` | Minimum seconds between `git pull --rebase` on reads |
| `VAULT_ALLOW_NO_AUTH` | `FORGE_ALLOW_NO_AUTH` | `0` | Set `1` for local unauthenticated HTTP testing on localhost |
| `VAULT_GIT` | — | `auto` | Set `0` to disable git operations |

## Deployment Example (Subdirectory Vault on Linux + Tailscale Serve)

1. Clone and install:
   ```sh
   git clone https://github.com/carteakey/vault-mcp.git ~/services/vault-mcp
   cd ~/services/vault-mcp && uv sync
   ```
2. Create `~/.config/homelabbr-mcp/env` (`chmod 600`):
   ```sh
   VAULT_NAME=homelabbr
   VAULT_ROOT=/home/pi/repos/homelabbr/wiki
   VAULT_HOST=127.0.0.1
   VAULT_PORT=8791
   VAULT_ALLOWED_HOSTS=raspberrypi-1.llama-alnair.ts.net
   VAULT_READONLY_TOP=raw
   VAULT_TOKENS=yeti:<hex-token>:rw,m1:<hex-token>:rw
   ```
3. Run via `systemd --user` (see `deploy/systemd/vault-mcp.service`) and expose over Tailscale Serve:
   ```sh
   tailscale serve --bg --set-path /homelabbr-mcp http://127.0.0.1:8791
   ```
   The MCP endpoint is then reachable on the tailnet at `https://raspberrypi-1.llama-alnair.ts.net/homelabbr-mcp/mcp`.
