from __future__ import annotations

import asyncio
import json
import subprocess
from pathlib import Path

import pytest

from vault_mcp.server import Settings, create_server, parse_tokens


def _git(cwd: Path, *args: str) -> str:
    r = subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True, text=True)
    return r.stdout.strip()


def _init_repo(path: Path) -> None:
    _git(path, "init", "-b", "main")
    _git(path, "config", "user.email", "test@example.com")
    _git(path, "config", "user.name", "Test User")


def _call(mcp, tool_name: str, **kwargs):
    async def _run():
        tool = await mcp.get_tool(tool_name)
        return tool.fn(**kwargs)

    return asyncio.run(_run())


def test_parse_tokens():
    tokens = parse_tokens("alice:tok1:rw,bob:tok2:ro,carol:tok3", "wiki")
    assert tokens == {
        "tok1": {"client_id": "alice", "scopes": ["wiki:read", "wiki:write"]},
        "tok2": {"client_id": "bob", "scopes": ["wiki:read"]},
        "tok3": {"client_id": "carol", "scopes": ["wiki:read"]},
    }


def test_root_vault_crud_and_query(tmp_path: Path):
    vault = tmp_path / "vault"
    vault.mkdir()
    _init_repo(vault)
    (vault / "AGENTS.md").write_text("# Guide\nFollow rules.\n")
    (vault / "services").mkdir()
    (vault / "services" / "forge.md").write_text(
        "---\ntype: service\nstate: active\ntags:\n  - mcp\n  - wiki\n---\n# Forge\nNotes here.\n"
    )
    (vault / "services" / "old.md").write_text("---\ntype: service\nstate: deleted\n---\n# Old\n")
    (vault / ".obsidian").mkdir()
    (vault / ".obsidian" / "app.json").write_text("{}")
    _git(vault, "add", ".")
    _git(vault, "commit", "-m", "initial")

    mcp = create_server(Settings(name="testvault", root=vault, push=False))
    assert "Follow rules." in mcp.instructions

    listing = _call(mcp, "list_notes", depth=2)
    assert "AGENTS.md" in listing
    assert "services/" in listing
    assert "forge.md" in listing
    assert ".obsidian" not in listing

    assert "# Forge" in _call(mcp, "read", path="services/forge.md")
    assert "forge.md:" in _call(mcp, "search", query="Notes here")

    rows = json.loads(_call(mcp, "query", where={"type": "service", "state": "!deleted"}, fields=["state"]))
    assert rows == [{"path": "services/forge.md", "state": "active"}]

    rows_any = json.loads(_call(mcp, "query", where={"tags": ["mcp"]}))
    assert len(rows_any) == 1 and rows_any[0]["path"] == "services/forge.md"

    rows_star = json.loads(_call(mcp, "query", where={"tags": "*"}))
    assert len(rows_star) == 1

    write_res = _call(mcp, "write", path="notes/new.md", content="# New\nhello", message="add new")
    assert write_res.startswith("saved notes/new.md (")
    assert _call(mcp, "read", path="notes/new.md") == "# New\nhello\n"

    patch_res = _call(mcp, "patch", path="notes/new.md", find="hello", replace="world", message="update greeting")
    assert patch_res.startswith("patched notes/new.md (")
    assert "world" in _call(mcp, "read", path="notes/new.md")

    with pytest.raises(ValueError, match="matched 0 times"):
        _call(mcp, "patch", path="notes/new.md", find="missing", replace="x", message="bad")

    prop_res = _call(
        mcp,
        "set_properties",
        path="services/forge.md",
        properties={"state": "paused", "owner": "pi"},
        message="pause forge",
    )
    assert prop_res.startswith("updated services/forge.md (")
    updated_text = _call(mcp, "read", path="services/forge.md")
    assert "state: paused" in updated_text
    assert "owner: pi" in updated_text
    assert "# Forge\nNotes here." in updated_text

    log = _call(mcp, "recent", limit=5)
    assert "testvault-mcp: pause forge" in log


def test_subdirectory_vault_isolation_and_readonly_top(tmp_path: Path):
    repo = tmp_path / "homelabbr"
    repo.mkdir()
    _init_repo(repo)
    (repo / "README.md").write_text("top level secret\n")
    wiki = repo / "wiki"
    (wiki / "raw").mkdir(parents=True)
    (wiki / "wiki").mkdir(parents=True)
    (wiki / "AGENTS.md").write_text("# Homelabber Wiki\n")
    (wiki / "raw" / "source.md").write_text("# Immutable Raw\nraw-token-match\n")
    (wiki / "wiki" / "home.md").write_text("---\ntype: index\n---\n# Home\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "repo init")

    mcp = create_server(Settings(name="homelabbr", root=wiki, readonly_top={"raw"}, push=False))

    # Outside subdir cannot be read or written
    with pytest.raises(ValueError, match="outside the vault"):
        _call(mcp, "read", path="../README.md")
    with pytest.raises(ValueError, match="outside the vault"):
        _call(mcp, "write", path="../README.md", content="pwn", message="bad")

    # Search does not leak files outside wiki/
    assert _call(mcp, "search", query="top level secret") == "no matches"
    assert "raw/source.md:" in _call(mcp, "search", query="raw-token-match")

    # raw/ is readable, but writes/patches/frontmatter edits are rejected
    assert "Immutable Raw" in _call(mcp, "read", path="raw/source.md")
    with pytest.raises(ValueError, match="read-only"):
        _call(mcp, "write", path="raw/source.md", content="changed", message="nope")
    with pytest.raises(ValueError, match="read-only"):
        _call(mcp, "patch", path="raw/source.md", find="Immutable", replace="Mutated", message="nope")
    with pytest.raises(ValueError, match="read-only"):
        _call(mcp, "set_properties", path="raw/source.md", properties={"a": 1}, message="nope")

    # Writes inside wiki/ commit properly and recent() shows them
    res = _call(mcp, "write", path="wiki/services/test.md", content="# Service\n", message="add service")
    assert res.startswith("saved wiki/services/test.md (")
    assert "homelabbr-mcp: add service" in _call(mcp, "recent", limit=5)

    # Blocked top dirs and non-writable extensions
    with pytest.raises(ValueError, match="not writable"):
        _call(mcp, "write", path=".obsidian/evil.md", content="x", message="bad")
    with pytest.raises(ValueError, match="only"):
        _call(mcp, "write", path="wiki/script.py", content="print(1)", message="bad")
