"""mcpidian: generalized git-backed Obsidian & Quartz vault MCP server.

Runs against any Obsidian/Quartz vault directory (`MCPIDIAN_ROOT`), including vaults
nested inside a larger git repository (e.g. `homelabbr/wiki/`). Reads optionally pull
(throttled), writes optionally pull --rebase, commit, and push.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

import yaml
from fastmcp import FastMCP
from fastmcp.server.auth.providers.jwt import StaticTokenVerifier
from fastmcp.server.dependencies import get_access_token


def _env(*names: str, default: str = "") -> str:
    for name in names:
        val = os.environ.get(name)
        if val is not None and val != "":
            return val
    return default


def _parse_csv(raw: str) -> set[str]:
    return {item.strip().strip("/") for item in raw.split(",") if item.strip().strip("/")}


def _parse_ext(raw: str) -> set[str]:
    exts = set()
    for item in raw.split(","):
        item = item.strip().lower()
        if not item:
            continue
        exts.add(item if item.startswith(".") else f".{item}")
    return exts


def parse_tokens(raw: str, vault_name: str) -> dict[str, dict]:
    tokens: dict[str, dict] = {}
    read_scope = f"{vault_name}:read"
    write_scope = f"{vault_name}:write"
    for entry in filter(None, (e.strip() for e in raw.split(","))):
        parts = entry.split(":")
        name = parts[0].strip()
        token = parts[1].strip() if len(parts) > 1 else ""
        scope = parts[2].strip() if len(parts) > 2 else "ro"
        if not name or not token:
            continue
        scopes = [read_scope, write_scope] if scope == "rw" else [read_scope]
        tokens[token] = {"client_id": name, "scopes": scopes}
    return tokens


@dataclass
class Settings:
    name: str = "vault"
    root: Path = field(default_factory=Path.cwd)
    description: str = ""
    instructions_file: str = "AGENTS.md"
    tokens_raw: str = ""
    host: str = "127.0.0.1"
    port: int = 8790
    http_path: str = "/mcp"
    allowed_hosts: list[str] = field(default_factory=list)
    blocked_top: set[str] = field(default_factory=lambda: {".git", ".obsidian", "tools", ".agents", ".claude"})
    readonly_top: set[str] = field(default_factory=set)
    writable_ext: set[str] = field(default_factory=lambda: {".md", ".base", ".canvas"})
    text_ext: set[str] = field(default_factory=lambda: {".md", ".base", ".canvas", ".txt", ".json", ".py", ".csv", ".yaml", ".yml"})
    push: bool = True
    pull_seconds: float = 60.0
    allow_no_auth: bool = False
    git_mode: str = "auto"

    def __post_init__(self) -> None:
        self.root = Path(self.root).resolve()
        self.blocked_top = set(self.blocked_top) | {".git"}

    @classmethod
    def from_env(cls, overrides: dict | None = None) -> Settings:
        ov = {k: v for k, v in (overrides or {}).items() if v is not None}
        name = ov.get("name") or _env("MCPIDIAN_NAME", "VAULT_NAME", default="vault")
        root = Path(ov.get("root") or _env("MCPIDIAN_ROOT", "VAULT_ROOT", "FORGE_ROOT", default=str(Path.cwd()))).resolve()
        host = ov.get("host") or _env("MCPIDIAN_HOST", "VAULT_HOST", "FORGE_HOST", default="127.0.0.1")
        port = int(ov.get("port") or _env("MCPIDIAN_PORT", "VAULT_PORT", "FORGE_PORT", default="8790"))
        http_path = ov.get("http_path") or _env("MCPIDIAN_HTTP_PATH", "VAULT_HTTP_PATH", default="/mcp")
        allowed_raw = _env("MCPIDIAN_ALLOWED_HOSTS", "VAULT_ALLOWED_HOSTS", "FORGE_ALLOWED_HOSTS", default="")
        allowed_hosts = [h.strip() for h in allowed_raw.split(",") if h.strip()]
        blocked_raw = _env("MCPIDIAN_BLOCKED_TOP", "VAULT_BLOCKED_TOP", default=".git,.obsidian,tools,.agents,.claude")
        readonly_raw = _env("MCPIDIAN_READONLY_TOP", "VAULT_READONLY_TOP", default="")
        writable_raw = _env("MCPIDIAN_WRITABLE_EXT", "VAULT_WRITABLE_EXT", default=".md,.base,.canvas")
        push = _env("MCPIDIAN_PUSH", "VAULT_PUSH", "FORGE_PUSH", default="1") != "0"
        pull_seconds = float(_env("MCPIDIAN_PULL_SECONDS", "VAULT_PULL_SECONDS", "FORGE_PULL_SECONDS", default="60"))
        allow_no_auth = _env("MCPIDIAN_ALLOW_NO_AUTH", "VAULT_ALLOW_NO_AUTH", "FORGE_ALLOW_NO_AUTH", default="0") not in (
            "0",
            "",
            "false",
            "False",
        )
        git_mode = _env("MCPIDIAN_GIT", "VAULT_GIT", default="auto").lower()

        return cls(
            name=name,
            root=root,
            description=_env("MCPIDIAN_DESCRIPTION", "VAULT_DESCRIPTION", default=""),
            instructions_file=_env("MCPIDIAN_INSTRUCTIONS_FILE", "VAULT_INSTRUCTIONS_FILE", default="AGENTS.md"),
            tokens_raw=_env("MCPIDIAN_TOKENS", "VAULT_TOKENS", "FORGE_TOKENS", default=""),
            host=host,
            port=port,
            http_path=http_path,
            allowed_hosts=allowed_hosts,
            blocked_top=_parse_csv(blocked_raw),
            readonly_top=_parse_csv(readonly_raw),
            writable_ext=_parse_ext(writable_raw),
            push=push,
            pull_seconds=pull_seconds,
            allow_no_auth=allow_no_auth,
            git_mode=git_mode,
        )


def _detect_git(root: Path, git_mode: str) -> bool:
    if git_mode in ("0", "false"):
        return False
    r = subprocess.run(
        ["git", "-C", str(root), "rev-parse", "--is-inside-work-tree"],
        capture_output=True,
        text=True,
        timeout=15,
    )
    return r.returncode == 0 and r.stdout.strip() == "true"


def split_frontmatter(text: str) -> tuple[dict, str]:
    if text.startswith("---\n"):
        end = text.find("\n---", 4)
        if end != -1:
            try:
                data = yaml.safe_load(text[4:end]) or {}
            except yaml.YAMLError:
                data = {}
            body = text[end + 4 :].lstrip("\n")
            return (data if isinstance(data, dict) else {}), body
    return {}, text


def edit_frontmatter(text: str, changes: dict) -> str:
    """Change only the named top-level properties, leaving every other line byte-for-byte intact."""
    if text.startswith("---\n") and (end := text.find("\n---", 4)) != -1:
        lines, rest = text[4:end].split("\n"), text[end:]
    else:
        lines, rest = [], "\n---\n" + text
    for key, value in changes.items():
        start = next((i for i, line in enumerate(lines) if re.match(rf"{re.escape(key)}\s*:", line)), None)
        new = (
            []
            if value is None
            else yaml.safe_dump({key: value}, sort_keys=False, allow_unicode=True, width=10_000)
            .rstrip("\n")
            .split("\n")
        )
        if start is None:
            lines += new
            continue
        stop = start + 1
        while stop < len(lines) and (lines[stop].startswith((" ", "\t", "- ")) or not lines[stop].strip()):
            stop += 1
        lines[start:stop] = new
    return "---\n" + "\n".join(lines) + rest


def create_server(settings: Settings) -> FastMCP:
    root = settings.root
    git_enabled = _detect_git(root, settings.git_mode)
    tokens = parse_tokens(settings.tokens_raw, settings.name)
    read_scope = f"{settings.name}:read"
    write_scope = f"{settings.name}:write"
    commit_prefix = f"{settings.name}-mcp"

    lock = threading.Lock()
    last_pull = 0.0

    def git(*args: str, check: bool = True) -> str:
        r = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, timeout=120)
        if check and r.returncode != 0:
            raise RuntimeError(f"git {' '.join(args)} failed: {r.stderr.strip() or r.stdout.strip()}")
        return r.stdout

    def has_remote() -> bool:
        return git_enabled and bool(git("remote", check=False).strip())

    def pull(force: bool = False) -> None:
        nonlocal last_pull
        if not git_enabled or not has_remote():
            return
        if not force and time.time() - last_pull < settings.pull_seconds:
            return
        git("pull", "--rebase", "--quiet")
        last_pull = time.time()

    def commit_and_push(paths: list[str], message: str, who: str) -> str:
        if not git_enabled:
            return "saved (no git)"
        git("add", "--", *paths)
        if not git("diff", "--cached", "--name-only", "--", ".").strip():
            return "no changes"
        git("commit", "--quiet", "-m", f"{commit_prefix}: {message}\n\nVia {settings.name} MCP ({who}).")
        sha = git("rev-parse", "--short", "HEAD").strip()
        if settings.push and has_remote():
            r = None
            for _ in range(2):
                r = subprocess.run(["git", "-C", str(root), "push", "--quiet"], capture_output=True, text=True, timeout=120)
                if r.returncode == 0:
                    return sha
                rb = subprocess.run(
                    ["git", "-C", str(root), "pull", "--rebase", "--quiet"],
                    capture_output=True,
                    text=True,
                    timeout=120,
                )
                if rb.returncode != 0:
                    git("rebase", "--abort", check=False)
                    git("reset", "--hard", "--quiet", "@{u}")
                    raise RuntimeError(
                        "Conflict with a newer change to the same note. Nothing was saved; read the note again and retry."
                    )
            stderr = r.stderr.strip() if r else "unknown error"
            raise RuntimeError(f"push failed: {stderr}")
        return sha

    def resolve(rel: str, *, for_write: bool = False) -> Path:
        rel = (rel or "").strip().lstrip("/")
        p = (root / rel).resolve()
        if p != root and root not in p.parents:
            raise ValueError("path is outside the vault")
        parts = p.relative_to(root).parts
        if parts and parts[0] in settings.blocked_top and (for_write or parts[0] == ".git"):
            raise ValueError(f"{parts[0]}/ is not {'writable' if for_write else 'readable'} through the MCP")
        if for_write and parts and parts[0] in settings.readonly_top:
            raise ValueError(f"{parts[0]}/ is read-only through the MCP")
        if for_write and p.suffix.lower() not in settings.writable_ext:
            raise ValueError(f"only {sorted(settings.writable_ext)} files can be written")
        return p

    def relpath(p: Path) -> str:
        return str(p.relative_to(root))

    def notes(folder: str = "") -> list[Path]:
        base = resolve(folder)
        return sorted(
            p
            for p in base.rglob("*.md")
            if not any(part in settings.blocked_top for part in p.relative_to(root).parts)
        )

    def caller() -> tuple[str, list[str]]:
        tok = get_access_token()
        if tok is None:
            return "local", [read_scope, write_scope]
        return tok.client_id, list(tok.scopes or [])

    def require_write() -> str:
        who, scopes = caller()
        if write_scope not in scopes:
            raise PermissionError("this token is read-only")
        return who

    def build_instructions() -> str:
        if settings.description:
            preamble = settings.description.strip()
        elif git_enabled:
            preamble = (
                f"{settings.name} is an Obsidian vault in git. Paths are relative to the vault root. "
                "Every write is a git commit. Follow the operating guide below."
            )
        else:
            preamble = (
                f"{settings.name} is an Obsidian vault. Paths are relative to the vault root. "
                "Follow the operating guide below."
            )
        guide_path = (root / settings.instructions_file).resolve() if settings.instructions_file else None
        guide = ""
        if guide_path and (guide_path == root or root in guide_path.parents) and guide_path.is_file():
            guide = guide_path.read_text()
        return f"{preamble}\n\n{guide}".strip()

    mcp = FastMCP(
        settings.name,
        instructions=build_instructions(),
        auth=StaticTokenVerifier(tokens=tokens) if tokens else None,
    )

    def _ripgrep_fallback(query_str: str, base_dir: Path, limit: int, regex: bool) -> str:
        pattern = re.compile(query_str if regex else re.escape(query_str), re.IGNORECASE)
        out: list[str] = []
        for p in sorted(base_dir.rglob("*")):
            if not p.is_file() or p.suffix.lower() not in {".md", ".base"}:
                continue
            rel_parts = p.relative_to(root).parts
            if any(part in settings.blocked_top for part in rel_parts):
                continue
            try:
                lines = p.read_text(errors="replace").splitlines()
            except OSError:
                continue
            matches_in_file = 0
            for idx, line in enumerate(lines, start=1):
                if pattern.search(line):
                    out.append(f"{relpath(p)}:{idx}: {line.strip()[:240]}")
                    matches_in_file += 1
                    if len(out) >= limit:
                        return "\n".join(out)
                    if matches_in_file >= 5:
                        break
        return "\n".join(out) or "no matches"

    @mcp.tool
    def search(query: str, path: str = "", limit: int = 30, regex: bool = False) -> str:
        """Full-text search over vault notes (case-insensitive). Returns `path:line: text` matches.
        `path` restricts the search to a folder, e.g. "projects/tokemon". Set `regex` for a regular expression."""
        with lock:
            pull()
        target_dir = resolve(path)
        base = relpath(target_dir) if path.strip("/ ") else ""
        if not git_enabled:
            return _ripgrep_fallback(query, target_dir, limit, regex)

        prefix = f"{base}/" if base else ""
        excludes = [f":(exclude){entry}" for entry in sorted(settings.blocked_top) if entry != ".git"]
        cmd = [
            "git",
            "-C",
            str(root),
            "grep",
            "-n",
            "-I",
            "-i",
            "-m",
            "5",
            "-F" if not regex else "-E",
            "-e",
            query,
            "--",
            f"{prefix}*.md",
            f"{prefix}*.base",
            *excludes,
        ]
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
        if r.returncode not in (0, 1):
            raise RuntimeError(r.stderr.strip())
        out = []
        for line in r.stdout.splitlines()[:limit]:
            file, _, rest = line.partition(":")
            num, _, text = rest.partition(":")
            out.append(f"{file}:{num}: {text.strip()[:240]}")
        return "\n".join(out) or "no matches"

    @mcp.tool
    def read(path: str) -> str:
        """Read a note (or .base / text attachment) by its vault-relative path, e.g. "wiki/home.md" or "projects/Muninn.md"."""
        with lock:
            pull()
        p = resolve(path)
        if not p.is_file():
            raise FileNotFoundError(path)
        if p.suffix.lower() not in settings.text_ext:
            return f"{path} is a binary attachment ({p.stat().st_size} bytes); open it in Obsidian or the web UI."
        return p.read_text()

    @mcp.tool
    def list_notes(path: str = "", depth: int = 2) -> str:
        """List folders and notes under `path` (vault root by default), up to `depth` levels."""
        with lock:
            pull()
        base = resolve(path)
        lines = []
        for p in sorted(base.rglob("*")):
            rel = p.relative_to(base)
            if len(rel.parts) > depth or any(
                part in settings.blocked_top or part.startswith(".") for part in p.relative_to(root).parts
            ):
                continue
            if p.is_dir() or p.suffix.lower() in settings.writable_ext:
                lines.append("  " * (len(rel.parts) - 1) + rel.name + ("/" if p.is_dir() else ""))
        return "\n".join(lines) or "empty"

    @mcp.tool
    def query(
        where: dict | None = None,
        folder: str = "",
        fields: list[str] | None = None,
        limit: int = 100,
    ) -> str:
        """Filter notes on frontmatter properties, like a database query.
        `where` maps property -> value. A value starting with "!" means not-equal; a list means any-of; "*" means present.
        Example: where={"type": "service", "state": "active"}, fields=["machine", "tailscale_url"].
        Returns JSON rows with the note path plus the requested fields (all properties if `fields` is omitted)."""
        with lock:
            pull()
        where = where or {}

        def match(props: dict) -> bool:
            for k, want in where.items():
                have = props.get(k)
                vals = have if isinstance(have, list) else [have]
                sval = [str(v) if v is not None else None for v in vals]
                if want == "*":
                    if have in (None, "", []):
                        return False
                elif isinstance(want, list):
                    if not set(map(str, want)) & set(filter(None, sval)):
                        return False
                elif isinstance(want, str) and want.startswith("!"):
                    if want[1:] in sval:
                        return False
                elif str(want) not in sval:
                    return False
            return True

        rows = []
        for p in notes(folder):
            props, _ = split_frontmatter(p.read_text())
            if props and match(props):
                row: dict[str, object] = {"path": relpath(p)}
                row.update({f: props.get(f) for f in fields} if fields else props)
                rows.append(row)
                if len(rows) >= limit:
                    break
        return json.dumps(rows, default=str, ensure_ascii=False, indent=1)

    @mcp.tool
    def write(path: str, content: str, message: str) -> str:
        """Create or replace a note, then commit and push. `message` is a short commit message.
        Prefer `patch` or `set_properties` for small edits."""
        who = require_write()
        with lock:
            pull(force=True)
            p = resolve(path, for_write=True)
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(content if content.endswith("\n") else content + "\n")
            sha = commit_and_push([relpath(p)], message, who)
        return f"saved {relpath(p)} ({sha})"

    @mcp.tool
    def patch(path: str, find: str, replace: str, message: str) -> str:
        """Replace one exact occurrence of `find` with `replace` in a note, then commit and push.
        Fails if `find` is missing or appears more than once."""
        who = require_write()
        with lock:
            pull(force=True)
            p = resolve(path, for_write=True)
            text = p.read_text()
            n = text.count(find)
            if n != 1:
                raise ValueError(f"`find` matched {n} times; it must match exactly once")
            p.write_text(text.replace(find, replace, 1))
            sha = commit_and_push([relpath(p)], message, who)
        return f"patched {relpath(p)} ({sha})"

    @mcp.tool
    def set_properties(path: str, properties: dict, message: str) -> str:
        """Update frontmatter properties of a note (e.g. {"status": "running", "last_reviewed": "2026-12-11"}),
        then commit and push. A null value removes the property. The note body is unchanged."""
        who = require_write()
        with lock:
            pull(force=True)
            p = resolve(path, for_write=True)
            if p.suffix.lower() != ".md" or not p.exists():
                raise FileNotFoundError(path)
            p.write_text(edit_frontmatter(p.read_text(), properties))
            sha = commit_and_push([relpath(p)], message, who)
        return f"updated {relpath(p)} ({sha})"

    @mcp.tool
    def recent(limit: int = 20) -> str:
        """Recently changed notes from git history: commit, date, author, message and files."""
        if not git_enabled:
            return "git history unavailable (MCPIDIAN_GIT=0 or not a git repository)"
        with lock:
            pull()
        out = git(
            "log",
            f"-{max(1, min(limit, 200))}",
            "--date=short",
            "--name-only",
            "--format=%n%h %ad %an: %s",
            "--",
            ".",
        )
        return out.strip() or "no commits touching this vault"

    return mcp


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="mcpidian: generalized git-backed Obsidian & Quartz vault MCP server.")
    parser.add_argument("--transport", choices=["http", "stdio"], default="http")
    parser.add_argument("--root", help="Path to vault root (overrides MCPIDIAN_ROOT / VAULT_ROOT)")
    parser.add_argument("--name", help="Server name (overrides MCPIDIAN_NAME / VAULT_NAME)")
    parser.add_argument("--host", help="Bind host for HTTP transport (overrides MCPIDIAN_HOST)")
    parser.add_argument("--port", type=int, help="Bind port for HTTP transport (overrides MCPIDIAN_PORT)")
    parser.add_argument("--path", dest="http_path", help="HTTP path (overrides MCPIDIAN_HTTP_PATH)")
    args = parser.parse_args(argv)

    settings = Settings.from_env(
        {
            "root": args.root,
            "name": args.name,
            "host": args.host,
            "port": args.port,
            "http_path": args.http_path,
        }
    )

    if args.transport == "stdio":
        mcp = create_server(settings)
        mcp.run(transport="stdio")
        return 0

    tokens = parse_tokens(settings.tokens_raw, settings.name)
    if not tokens and settings.host not in ("127.0.0.1", "localhost"):
        raise SystemExit("Refusing to bind beyond localhost without MCPIDIAN_TOKENS.")
    if not tokens and not settings.allow_no_auth:
        raise SystemExit("Set MCPIDIAN_TOKENS (name:token:rw|ro), or MCPIDIAN_ALLOW_NO_AUTH=1 for local testing.")

    import uvicorn

    mcp = create_server(settings)
    hosts = ["127.0.0.1", "localhost", "127.0.0.1:*", "localhost:*", *settings.allowed_hosts]
    app = mcp.http_app(path=settings.http_path, allowed_hosts=hosts)
    uvicorn.run(app, host=settings.host, port=settings.port, log_level="info")
    return 0
