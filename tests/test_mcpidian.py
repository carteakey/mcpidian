from __future__ import annotations

import asyncio
import json
import subprocess
from pathlib import Path

import pytest

from mcpidian.server import Settings, create_server, parse_tokens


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


def test_note_commits_leave_unrelated_index_entries_alone(tmp_path: Path):
    _init_repo(tmp_path)
    wiki = tmp_path / "wiki"
    wiki.mkdir()
    (wiki / "note.md").write_text("original\n")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-m", "initial")
    for name in ("outside.md", "wiki/draft.md", "wiki/1.md"):
        (tmp_path / name).write_text("draft\n")
    _git(tmp_path, "add", ".")
    staged = _git(tmp_path, "diff", "--cached")
    mcp = create_server(Settings(root=wiki))
    result = _call(mcp, "write", path="note.md", content="original", message="noop")
    assert "no changes" in result
    _call(mcp, "write", path="[1].md", content="new", message="literal name")
    assert _git(tmp_path, "show", "--format=", "--name-only", "HEAD") == "wiki/[1].md"
    assert _git(tmp_path, "diff", "--cached") == staged


@pytest.mark.parametrize("conflict", [False, True])
def test_push_race(tmp_path: Path, conflict: bool):
    remote = tmp_path / "remote.git"
    _git(tmp_path, "init", "--bare", "-b", "main", str(remote))
    local = tmp_path / "local"
    local.mkdir()
    _init_repo(local)
    (local / "note.md").write_text("original\n")
    _git(local, "add", ".")
    _git(local, "commit", "-m", "initial")
    _git(local, "remote", "add", "origin", str(remote))
    _git(local, "push", "-u", "origin", "main")

    # A second writer publishes after the MCP commit but before its first push.
    peer = tmp_path / "peer"
    _git(tmp_path, "clone", str(remote), str(peer))
    (peer / ("note.md" if conflict else "other.md")).write_text("peer\n")
    _git(peer, "add", ".")
    _git(peer, "-c", "user.name=Peer", "-c", "user.email=peer@example.com", "commit", "-m", "peer")
    _git(local, "commit", "--allow-empty", "-m", "unpublished work")
    prior = _git(local, "rev-parse", "HEAD")
    hook = local / ".git/hooks/post-commit"
    hook.write_text('#!/bin/sh\nunset GIT_DIR GIT_WORK_TREE GIT_INDEX_FILE\ngit -C ../peer push origin main\n')
    hook.chmod(0o755)

    mcp = create_server(Settings(root=local))
    if conflict:
        with pytest.raises(RuntimeError, match="local commit"):
            _call(mcp, "write", path="note.md", content="mine", message="edit")
        assert _git(local, "rev-parse", "HEAD^") == prior
        assert _git(local, "status", "--porcelain") == ""
        assert _git(local, "branch", "--show-current") == "main"
        assert _git(remote, "show", "main:note.md") == "peer"
    else:
        result = _call(mcp, "write", path="note.md", content="mine", message="edit")
        assert _git(remote, "rev-parse", "--short", "main") in result
        assert (local / "other.md").read_text() == "peer\n"
    assert (local / "note.md").read_text() == "mine\n"


def test_disabled_git_leaves_existing_repo_untouched(tmp_path: Path):
    _init_repo(tmp_path)
    mcp = create_server(Settings(root=tmp_path, git_mode="0"))
    result = _call(mcp, "write", path="dir/a.md", content="first", message="create")
    assert "no git" in result
    _call(mcp, "patch", path="dir/a.md", find="first", replace="second", message="edit")
    assert _call(mcp, "read", path="dir/a.md") == "second\n"
    assert _git(tmp_path, "status", "--porcelain", "-uall") == "?? dir/a.md"


def test_existing_rebase_is_left_to_its_owner(tmp_path: Path):
    _init_repo(tmp_path)
    _git(tmp_path, "remote", "add", "origin", str(tmp_path / "unused.git"))
    note = tmp_path / "note.md"
    note.write_text("base\n")
    _git(tmp_path, "add", ".")
    _git(tmp_path, "commit", "-m", "base")
    _git(tmp_path, "checkout", "-b", "topic")
    note.write_text("topic\n")
    _git(tmp_path, "commit", "-am", "topic")
    _git(tmp_path, "checkout", "main")
    note.write_text("main\n")
    _git(tmp_path, "commit", "-am", "main")
    with pytest.raises(subprocess.CalledProcessError):
        _git(tmp_path, "rebase", "main", "topic")
    conflicts = _git(tmp_path, "ls-files", "--unmerged")
    assert conflicts
    mcp = create_server(Settings(root=tmp_path))
    with pytest.raises(RuntimeError, match="already in progress"):
        _call(mcp, "write", path="note.md", content="overwrite", message="edit")
    assert _git(tmp_path, "ls-files", "--unmerged") == conflicts
    _git(tmp_path, "rebase", "--abort")
