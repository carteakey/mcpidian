"""Serialized vault access and Git synchronization for one server instance."""
from __future__ import annotations

import subprocess
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .server import Settings


class VaultRepository:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.root = settings.root
        self._lock = threading.Lock()
        self._last_pull = float("-inf")
        self.git_enabled = (
            settings.git_mode not in ("0", "false")
            and self._run("rev-parse", "--is-inside-work-tree").stdout.strip() == "true"
        )

    def _run(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["git", "-C", str(self.root), *args], capture_output=True, text=True, timeout=120
        )

    def _git(self, *args: str) -> str:
        result = self._run(*args)
        if result.returncode:
            raise RuntimeError(f"git {args[0]} failed: {result.stderr.strip() or result.stdout.strip()}")
        return result.stdout

    def _pull(self) -> None:
        git_dir = Path(self._git("rev-parse", "--absolute-git-dir").strip())
        rebase_dirs = [git_dir / "rebase-merge", git_dir / "rebase-apply"]
        if any(path.exists() for path in rebase_dirs):
            raise RuntimeError("A rebase is already in progress. Finish it before syncing the vault.")
        try:
            self._git("pull", "--rebase", "--quiet")
        except (RuntimeError, subprocess.TimeoutExpired):
            # Only abort a rebase started by this pull. Never reset to upstream.
            if any(path.exists() for path in rebase_dirs):
                self._git("rebase", "--abort")
            raise
        self._last_pull = time.monotonic()

    @contextmanager
    def reading(self) -> Iterator[None]:
        # Hold the lock through the read so a concurrent rebase cannot change its files.
        with self._lock:
            if self.git_enabled and time.monotonic() - self._last_pull >= self.settings.pull_seconds:
                if self._git("remote").strip():
                    self._pull()
            yield

    def edit(self, path: str, transform: Callable[[Path], str], message: str, who: str) -> tuple[str, str]:
        """Resolve and transform the current note under the same lock as pull and commit."""
        with self._lock:
            remote = self.git_enabled and bool(self._git("remote").strip())
            if remote:
                self._pull()
            target = self.resolve(path, for_write=True)
            content = transform(target)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content)
            name = str(target.relative_to(self.root))
            if not self.git_enabled:
                return name, "saved (no git)"

            # Obsidian filenames can contain Git pathspec characters such as brackets.
            spec = f":(literal){name}"
            self._git("add", "--", spec)
            if not self._git("diff", "--cached", "--name-only", "--", spec).strip():
                return name, "no changes"
            vault = self.settings.name
            body = f"{vault}-mcp: {message}\n\nVia {vault} MCP ({who})."
            self._git("commit", "--quiet", "--only", "-m", body, "--", spec)
            if remote and self.settings.push:
                self._push()
            return name, self._git("rev-parse", "--short", "HEAD").strip()

    def _push(self) -> None:
        try:
            if self._run("push", "--quiet").returncode:
                self._pull()
                self._git("push", "--quiet")
        except (RuntimeError, subprocess.TimeoutExpired) as error:
            raise RuntimeError(
                f"Sync failed after local commit. Check Git status and reconcile before retrying. {error}"
            ) from error

    def recent(self, limit: int) -> str:
        if not self.git_enabled:
            return "git history unavailable (MCPIDIAN_GIT=0 or not a git repository)"
        with self.reading():
            out = self._git(
                "log", f"-{max(1, min(limit, 200))}", "--date=short", "--name-only",
                "--format=%n%h %ad %an: %s", "--", ".",
            )
            return out.strip() or "no commits touching this vault"

    def resolve(self, rel: str, *, for_write: bool = False) -> Path:
        root, settings = self.root, self.settings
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
