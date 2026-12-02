"""Shared PR checkouts: bare mirror per GitHub repo + worktree per PR."""

from __future__ import annotations

import hashlib
import logging
import shutil
import sqlite3
import subprocess
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

from lazyreview.config import Settings
from lazyreview.services.gh import GhError, clone_url

logger = logging.getLogger(__name__)

_locks_guard = threading.Lock()
_pr_locks: dict[int, threading.RLock] = {}
_refcounts: dict[int, int] = {}

# npm/yarn/pnpm installs for large monorepos can take a while.
_DEPS_INSTALL_TIMEOUT_SECONDS = 45 * 60
_DEPS_STAMP_NAME = ".lazyreview-deps-stamp"
_JS_LOCKFILES = (
    "package-lock.json",
    "npm-shrinkwrap.json",
    "yarn.lock",
    "pnpm-lock.yaml",
)


def workspaces_dir(settings: Settings) -> Path:
    path = settings.data_dir / "workspaces"
    path.mkdir(parents=True, exist_ok=True)
    return path


def mirrors_dir(settings: Settings) -> Path:
    path = workspaces_dir(settings) / "mirrors"
    path.mkdir(parents=True, exist_ok=True)
    return path


def prs_worktrees_dir(settings: Settings) -> Path:
    path = workspaces_dir(settings) / "prs"
    path.mkdir(parents=True, exist_ok=True)
    return path


def mirror_key(owner: str, repo: str) -> str:
    safe_owner = owner.replace("/", "_")
    safe_repo = repo.replace("/", "_")
    return f"{safe_owner}__{safe_repo}"


def mirror_path(settings: Settings, owner: str, repo: str) -> Path:
    return mirrors_dir(settings) / f"{mirror_key(owner, repo)}.git"


def worktree_path(settings: Settings, pr_id: int) -> Path:
    return prs_worktrees_dir(settings) / str(pr_id)


def _pr_lock(pr_id: int) -> threading.RLock:
    with _locks_guard:
        lock = _pr_locks.get(pr_id)
        if lock is None:
            lock = threading.RLock()
            _pr_locks[pr_id] = lock
        return lock


def _run_git(args: list[str], *, cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=str(cwd) if cwd else None,
        capture_output=True,
        text=True,
        check=False,
    )


def ensure_mirror(settings: Settings, owner: str, repo: str) -> Path:
    """Create or update a bare mirror for owner/repo. Returns mirror path."""
    dest = mirror_path(settings, owner, repo)
    url = clone_url(owner, repo)
    if not dest.exists():
        dest.parent.mkdir(parents=True, exist_ok=True)
        proc = _run_git(["clone", "--mirror", url, str(dest)])
        if proc.returncode != 0:
            raise GhError(
                f"git clone --mirror failed: {(proc.stderr or proc.stdout).strip()}"
            )
        return dest
    proc = _run_git(["remote", "update", "--prune"], cwd=dest)
    if proc.returncode != 0:
        # Non-fatal if update fails temporarily; callers may still have objects.
        logger.warning(
            "mirror update failed for %s/%s: %s",
            owner,
            repo,
            (proc.stderr or proc.stdout).strip(),
        )
    return dest


def _worktree_is_valid(worktree: Path) -> bool:
    """True when ``worktree`` is a linked git worktree with a live gitdir."""
    if not worktree.is_dir() or not (worktree / ".git").exists():
        return False
    proc = _run_git(["rev-parse", "--is-inside-work-tree"], cwd=worktree)
    return proc.returncode == 0 and proc.stdout.strip() == "true"


def _destroy_worktree_dir(dest: Path, mirror: Path) -> None:
    """Remove a PR checkout directory and drop stale mirror worktree metadata."""
    if not dest.exists():
        return
    if mirror.exists():
        removed = _run_git(["worktree", "remove", "--force", str(dest)], cwd=mirror)
        if removed.returncode != 0:
            shutil.rmtree(dest, ignore_errors=True)
            _run_git(["worktree", "prune"], cwd=mirror)
    else:
        shutil.rmtree(dest, ignore_errors=True)


def _add_pr_worktree(mirror: Path, dest: Path, head_sha: str) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    _run_git(["fetch", "origin", head_sha], cwd=mirror)
    add = _run_git(
        ["worktree", "add", "--force", "--detach", str(dest), head_sha],
        cwd=mirror,
    )
    if add.returncode != 0:
        _run_git(["fetch", "origin", "--tags", "--force"], cwd=mirror)
        add = _run_git(
            ["worktree", "add", "--force", "--detach", str(dest), head_sha],
            cwd=mirror,
        )
    if add.returncode != 0:
        raise GhError(
            f"git worktree add failed: {(add.stderr or add.stdout).strip()}"
        )


def _worktree_head(worktree: Path) -> str | None:
    proc = _run_git(["rev-parse", "HEAD"], cwd=worktree)
    if proc.returncode != 0:
        return None
    sha = (proc.stdout or "").strip()
    return sha or None


def _wipe_lazyreview_artifacts(worktree: Path) -> None:
    """Drop shared review artifacts so a new head cannot reuse stale findings."""
    artifact_dir = worktree / ".lazyreview"
    if artifact_dir.exists():
        shutil.rmtree(artifact_dir, ignore_errors=True)


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _js_install_roots(worktree: Path) -> list[Path]:
    """Return directories that look like JS package roots needing install."""
    roots: list[Path] = []
    root_pkg = worktree / "package.json"
    if root_pkg.is_file():
        roots.append(worktree)
    # One level of nested packages (e.g. functions/, packages/foo).
    try:
        children = sorted(worktree.iterdir())
    except OSError:
        children = []
    for child in children:
        if not child.is_dir() or child.name.startswith("."):
            continue
        if (child / "package.json").is_file() and any(
            (child / name).is_file() for name in _JS_LOCKFILES
        ):
            roots.append(child)
    return roots


def _js_lock_fingerprint(root: Path) -> str:
    parts: list[str] = []
    pkg = root / "package.json"
    if pkg.is_file():
        parts.append(f"package.json:{_file_sha256(pkg)}")
    for name in _JS_LOCKFILES:
        lock = root / name
        if lock.is_file():
            parts.append(f"{name}:{_file_sha256(lock)}")
    return "|".join(parts)


def _js_install_command(root: Path) -> list[str] | None:
    """Pick a frozen install command for this package root, or None if unavailable."""
    if (root / "pnpm-lock.yaml").is_file() and shutil.which("pnpm"):
        return ["pnpm", "install", "--frozen-lockfile"]
    if (root / "yarn.lock").is_file() and shutil.which("yarn"):
        return ["yarn", "install", "--frozen-lockfile"]
    if not shutil.which("npm"):
        return None
    if (root / "package-lock.json").is_file() or (root / "npm-shrinkwrap.json").is_file():
        return ["npm", "ci"]
    return ["npm", "install"]


def _js_deps_current(root: Path) -> bool:
    node_modules = root / "node_modules"
    stamp = node_modules / _DEPS_STAMP_NAME
    if not node_modules.is_dir() or not stamp.is_file():
        return False
    try:
        return stamp.read_text(encoding="utf-8").strip() == _js_lock_fingerprint(root)
    except OSError:
        return False


def _write_js_deps_stamp(root: Path) -> None:
    node_modules = root / "node_modules"
    if not node_modules.is_dir():
        return
    stamp = node_modules / _DEPS_STAMP_NAME
    try:
        stamp.write_text(_js_lock_fingerprint(root) + "\n", encoding="utf-8")
    except OSError:
        logger.warning("failed writing deps stamp under %s", root)


def _install_js_dependencies(root: Path) -> None:
    if _js_deps_current(root):
        return
    cmd = _js_install_command(root)
    if cmd is None:
        logger.warning(
            "skipping JS dependency install in %s: no npm/yarn/pnpm on PATH",
            root,
        )
        return
    logger.info("installing JS dependencies in %s via %s", root, " ".join(cmd))
    try:
        proc = subprocess.run(
            cmd,
            cwd=str(root),
            capture_output=True,
            text=True,
            check=False,
            timeout=_DEPS_INSTALL_TIMEOUT_SECONDS,
        )
    except subprocess.TimeoutExpired:
        logger.warning(
            "JS dependency install timed out after %ss in %s (%s)",
            _DEPS_INSTALL_TIMEOUT_SECONDS,
            root,
            " ".join(cmd),
        )
        return
    except OSError as e:
        logger.warning("JS dependency install failed to start in %s: %s", root, e)
        return
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or "").strip()[-1500:]
        logger.warning(
            "JS dependency install failed in %s (exit %s): %s",
            root,
            proc.returncode,
            err or "(no output)",
        )
        return
    _write_js_deps_stamp(root)
    logger.info("JS dependencies ready in %s", root)


def ensure_worktree_dependencies(worktree: Path) -> None:
    """Install language-toolchain deps when package markers are present.

    Soft-fails on missing toolchains or install errors so checkout/review can
    still proceed with code reading. Idempotent via lockfile fingerprint stamps.
    """
    for root in _js_install_roots(worktree):
        _install_js_dependencies(root)


def _fetch_sha_into_mirror(mirror: Path, head_sha: str) -> None:
    fetch = _run_git(["fetch", "origin", head_sha], cwd=mirror)
    if fetch.returncode != 0:
        fetch = _run_git(["fetch", "origin", "--tags", "--force"], cwd=mirror)
    if fetch.returncode != 0:
        raise GhError(
            f"git fetch {head_sha} failed: "
            f"{(fetch.stderr or fetch.stdout).strip()}"
        )


def _checkout_sha(worktree: Path, head_sha: str, *, mirror: Path | None = None) -> None:
    """Move a linked worktree to head_sha via mirror fetch + hard reset."""
    if mirror is not None and mirror.exists():
        try:
            _fetch_sha_into_mirror(mirror, head_sha)
        except GhError:
            # Fall through to worktree-local fetch before failing checkout.
            logger.warning(
                "mirror fetch failed for %s; trying worktree fetch", head_sha
            )
    fetch = _run_git(["fetch", "origin", head_sha], cwd=worktree)
    if fetch.returncode != 0:
        _run_git(["fetch", "origin", "--tags", "--force"], cwd=worktree)
    checkout = _run_git(["checkout", "--force", "--detach", head_sha], cwd=worktree)
    if checkout.returncode != 0:
        checkout = _run_git(["checkout", "--force", head_sha], cwd=worktree)
    if checkout.returncode != 0 and mirror is not None and mirror.exists():
        _fetch_sha_into_mirror(mirror, head_sha)
        checkout = _run_git(["checkout", "--force", "--detach", head_sha], cwd=worktree)
        if checkout.returncode != 0:
            checkout = _run_git(["checkout", "--force", head_sha], cwd=worktree)
    if checkout.returncode != 0:
        raise GhError(
            f"git checkout {head_sha} failed: "
            f"{(checkout.stderr or checkout.stdout).strip()}"
        )
    reset = _run_git(["reset", "--hard", head_sha], cwd=worktree)
    if reset.returncode != 0:
        raise GhError(
            f"git reset --hard {head_sha} failed: "
            f"{(reset.stderr or reset.stdout).strip()}"
        )
    actual = _worktree_head(worktree)
    if actual != head_sha:
        raise GhError(
            f"worktree HEAD is {actual or '(unknown)'}, expected {head_sha}"
        )


def ensure_pr_worktree(
    settings: Settings,
    pr: dict[str, Any],
    head_sha: str,
    *,
    conn: sqlite3.Connection | None = None,
) -> Path:
    """Ensure a worktree for the PR exists at head_sha. Returns worktree path."""
    pr_id = int(pr["id"])
    owner = str(pr["owner"])
    repo = str(pr["repo"])
    if not head_sha:
        raise GhError("head_sha is required for PR worktree")

    with _pr_lock(pr_id):
        mirror = ensure_mirror(settings, owner, repo)
        dest = worktree_path(settings, pr_id)
        previous_head: str | None = None
        if _worktree_is_valid(dest):
            previous_head = _worktree_head(dest)
            if previous_head == head_sha:
                # Already at target; still clear dirty tracked files.
                _run_git(["reset", "--hard", head_sha], cwd=dest)
            else:
                try:
                    _checkout_sha(dest, head_sha, mirror=mirror)
                except GhError:
                    _destroy_worktree_dir(dest, mirror)
                    _add_pr_worktree(mirror, dest, head_sha)
                    _checkout_sha(dest, head_sha, mirror=mirror)
        else:
            _destroy_worktree_dir(dest, mirror)
            _add_pr_worktree(mirror, dest, head_sha)
            _checkout_sha(dest, head_sha, mirror=mirror)

        if previous_head is not None and previous_head != head_sha:
            _wipe_lazyreview_artifacts(dest)

        actual = _worktree_head(dest)
        if actual != head_sha:
            raise GhError(
                f"worktree HEAD is {actual or '(unknown)'}, expected {head_sha}"
            )

        # Install package-manager deps so verify/review can run repo checks.
        ensure_worktree_dependencies(dest)

        if conn is not None:
            conn.execute(
                """
                UPDATE prs
                SET workspace_path = ?,
                    workspace_status = 'active',
                    workspace_delete_after = NULL,
                    mirror_key = ?
                WHERE id = ?
                """,
                (str(dest), mirror_key(owner, repo), pr_id),
            )
            conn.commit()
        return dest


def refresh_pr_worktree(
    settings: Settings,
    pr: dict[str, Any],
    head_sha: str,
    *,
    conn: sqlite3.Connection | None = None,
) -> Path:
    """Fetch and reset the PR worktree to head_sha."""
    return ensure_pr_worktree(settings, pr, head_sha, conn=conn)


def acquire_worktree(pr_id: int) -> None:
    with _locks_guard:
        _refcounts[pr_id] = _refcounts.get(pr_id, 0) + 1


def release_worktree(pr_id: int) -> None:
    with _locks_guard:
        cur = _refcounts.get(pr_id, 0)
        if cur <= 1:
            _refcounts.pop(pr_id, None)
        else:
            _refcounts[pr_id] = cur - 1


def worktree_in_use(pr_id: int) -> bool:
    with _locks_guard:
        return _refcounts.get(pr_id, 0) > 0


@contextmanager
def hold_worktree(
    settings: Settings,
    pr: dict[str, Any],
    head_sha: str,
    *,
    conn: sqlite3.Connection | None = None,
) -> Iterator[Path]:
    """Ensure worktree at head_sha and hold a refcount for the duration."""
    pr_id = int(pr["id"])
    path = ensure_pr_worktree(settings, pr, head_sha, conn=conn)
    acquire_worktree(pr_id)
    try:
        yield path
    finally:
        release_worktree(pr_id)


def queue_workspace_deletion(conn: sqlite3.Connection, pr_id: int) -> None:
    """Mark the PR workspace for async deletion (terminal PR)."""
    conn.execute(
        """
        UPDATE prs
        SET workspace_status = 'pending_delete',
            workspace_delete_after = datetime('now')
        WHERE id = ?
        """,
        (pr_id,),
    )
    conn.commit()


def _remove_worktree(settings: Settings, pr: dict[str, Any]) -> None:
    pr_id = int(pr["id"])
    dest = Path(pr["workspace_path"] or worktree_path(settings, pr_id))
    owner = str(pr.get("owner") or "")
    repo = str(pr.get("repo") or "")
    mirror = mirror_path(settings, owner, repo) if owner and repo else None

    with _pr_lock(pr_id):
        if worktree_in_use(pr_id):
            return
        if dest.exists():
            if mirror and mirror.exists():
                removed = _run_git(["worktree", "remove", "--force", str(dest)], cwd=mirror)
                if removed.returncode != 0:
                    shutil.rmtree(dest, ignore_errors=True)
                    _run_git(["worktree", "prune"], cwd=mirror)
            else:
                shutil.rmtree(dest, ignore_errors=True)


def prune_queued_workspaces(settings: Settings, conn: sqlite3.Connection) -> int:
    """Delete worktrees marked pending_delete when idle. Returns count removed."""
    rows = conn.execute(
        """
        SELECT * FROM prs
        WHERE workspace_status = 'pending_delete'
        ORDER BY id ASC
        """
    ).fetchall()
    removed = 0
    for raw in rows:
        pr = dict(raw)
        pr_id = int(pr["id"])
        if worktree_in_use(pr_id):
            continue
        try:
            _remove_worktree(settings, pr)
            conn.execute(
                """
                UPDATE prs
                SET workspace_status = 'deleted',
                    workspace_path = NULL,
                    workspace_delete_after = NULL
                WHERE id = ?
                """,
                (pr_id,),
            )
            conn.commit()
            removed += 1
        except Exception:
            logger.exception("failed to prune workspace for pr %s", pr_id)
    return removed


class WorkspacePruner:
    """Background sweeper for pending workspace deletions."""

    def __init__(
        self,
        settings: Settings,
        conn: sqlite3.Connection,
        *,
        interval_seconds: int = 60,
    ) -> None:
        self.settings = settings
        self.conn = conn
        self.interval_seconds = max(5, int(interval_seconds))
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._loop,
            name="lazyreview-workspace-pruner",
            daemon=True,
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=5)
            self._thread = None

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                prune_queued_workspaces(self.settings, self.conn)
            except Exception:
                logger.exception("workspace prune failed")
            self._stop.wait(self.interval_seconds)
