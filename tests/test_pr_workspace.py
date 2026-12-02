"""Tests for shared PR worktrees (mirror + worktree + delete queue)."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path
from unittest.mock import MagicMock, patch

from lazyreview.config import Settings
from lazyreview.db.schema import connect, init_db
from lazyreview.services.pr_workspace import (
    _DEPS_STAMP_NAME,
    _js_install_command,
    ensure_pr_worktree,
    ensure_worktree_dependencies,
    prune_queued_workspaces,
    queue_workspace_deletion,
    refresh_pr_worktree,
    worktree_path,
)


def _settings(tmp_path: Path) -> Settings:
    data = tmp_path / "data"
    data.mkdir()
    return Settings(
        host="127.0.0.1",
        port=3334,
        data_dir=data,
        db_path=data / "lazyreview.db",
        runs_dir=data / "runs",
        config_path=tmp_path / "config.toml",
        job_timeout_seconds=60,
        retention_sweep_seconds=3600,
        max_concurrent_jobs=2,
        max_concurrent_analyses=2,
    )


def _git_repo(path: Path) -> tuple[str, str]:
    path.mkdir(parents=True)
    subprocess.run(["git", "init"], cwd=path, check=True, capture_output=True)
    subprocess.run(
        ["git", "config", "user.email", "test@example.com"],
        cwd=path,
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "config", "user.name", "Test"],
        cwd=path,
        check=True,
        capture_output=True,
    )
    (path / "README.md").write_text("a\n", encoding="utf-8")
    subprocess.run(["git", "add", "README.md"], cwd=path, check=True, capture_output=True)
    subprocess.run(
        ["git", "commit", "-m", "a"],
        cwd=path,
        check=True,
        capture_output=True,
    )
    sha_a = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=path,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    (path / "README.md").write_text("b\n", encoding="utf-8")
    subprocess.run(["git", "add", "README.md"], cwd=path, check=True, capture_output=True)
    subprocess.run(
        ["git", "commit", "-m", "b"],
        cwd=path,
        check=True,
        capture_output=True,
    )
    sha_b = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=path,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    return sha_a, sha_b


def test_worktree_create_refresh_and_delete(tmp_path: Path, monkeypatch):
    settings = _settings(tmp_path)
    conn = connect(settings.db_path)
    init_db(conn)

    source = tmp_path / "source"
    sha_a, sha_b = _git_repo(source)

    # Point clone_url at the local source repo.
    monkeypatch.setattr(
        "lazyreview.services.pr_workspace.clone_url",
        lambda owner, repo: str(source),
    )

    conn.execute(
        """
        INSERT INTO prs (owner, repo, number, url, title, base_ref, head_ref, head_sha, state)
        VALUES ('acme', 'demo', 1, 'https://example/pr/1', 't', 'main', 'feat', ?, 'open')
        """,
        (sha_a,),
    )
    conn.commit()
    pr = dict(conn.execute("SELECT * FROM prs WHERE id = 1").fetchone())

    wt = ensure_pr_worktree(settings, pr, sha_a, conn=conn)
    assert wt.exists()
    head = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=wt,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    assert head == sha_a

    lazy = wt / ".lazyreview"
    lazy.mkdir(parents=True, exist_ok=True)
    (lazy / "findings.md").write_text("old finding\n", encoding="utf-8")

    wt2 = refresh_pr_worktree(settings, pr, sha_b, conn=conn)
    assert wt2 == wt
    head2 = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=wt,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    assert head2 == sha_b
    assert not (wt / ".lazyreview" / "findings.md").exists()

    queue_workspace_deletion(conn, 1)
    removed = prune_queued_workspaces(settings, conn)
    assert removed == 1
    assert not worktree_path(settings, 1).exists()
    row = dict(conn.execute("SELECT workspace_status FROM prs WHERE id = 1").fetchone())
    assert row["workspace_status"] == "deleted"
    conn.close()


def test_worktree_recovered_when_gitdir_missing(tmp_path: Path, monkeypatch):
    """Orphan PR dirs (`.git` file but no mirror worktree metadata) are recreated."""
    settings = _settings(tmp_path)
    conn = connect(settings.db_path)
    init_db(conn)

    source = tmp_path / "source"
    sha_a, _sha_b = _git_repo(source)
    monkeypatch.setattr(
        "lazyreview.services.pr_workspace.clone_url",
        lambda owner, repo: str(source),
    )

    conn.execute(
        """
        INSERT INTO prs (owner, repo, number, url, title, base_ref, head_ref, head_sha, state)
        VALUES ('acme', 'demo', 2, 'https://example/pr/2', 't', 'main', 'feat', ?, 'open')
        """,
        (sha_a,),
    )
    conn.commit()
    pr = dict(conn.execute("SELECT * FROM prs WHERE id = 1").fetchone())

    wt = ensure_pr_worktree(settings, pr, sha_a, conn=conn)
    gitdir = (wt / ".git").read_text(encoding="utf-8").split(":", 1)[1].strip()
    shutil.rmtree(gitdir, ignore_errors=True)

    wt2 = ensure_pr_worktree(settings, pr, sha_a, conn=conn)
    assert wt2 == wt
    head = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=wt2,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    assert head == sha_a
    conn.close()


def test_js_install_command_prefers_lockfile(tmp_path: Path, monkeypatch):
    root = tmp_path / "pkg"
    root.mkdir()
    (root / "package.json").write_text("{}", encoding="utf-8")

    monkeypatch.setattr("lazyreview.services.pr_workspace.shutil.which", lambda _: None)
    assert _js_install_command(root) is None

    def which_npm(name: str) -> str | None:
        return "/usr/bin/npm" if name == "npm" else None

    monkeypatch.setattr("lazyreview.services.pr_workspace.shutil.which", which_npm)
    assert _js_install_command(root) == ["npm", "install"]

    (root / "package-lock.json").write_text("{}", encoding="utf-8")
    assert _js_install_command(root) == ["npm", "ci"]

    (root / "yarn.lock").write_text("# yarn\n", encoding="utf-8")

    def which_yarn(name: str) -> str | None:
        if name == "yarn":
            return "/usr/bin/yarn"
        if name == "npm":
            return "/usr/bin/npm"
        return None

    monkeypatch.setattr("lazyreview.services.pr_workspace.shutil.which", which_yarn)
    assert _js_install_command(root) == ["yarn", "install", "--frozen-lockfile"]


def test_ensure_worktree_dependencies_runs_npm_ci_once(tmp_path: Path, monkeypatch):
    wt = tmp_path / "wt"
    wt.mkdir()
    (wt / "package.json").write_text('{"name":"demo"}', encoding="utf-8")
    (wt / "package-lock.json").write_text('{"lockfileVersion":3}', encoding="utf-8")
    nested = wt / "functions"
    nested.mkdir()
    (nested / "package.json").write_text('{"name":"fns"}', encoding="utf-8")
    (nested / "package-lock.json").write_text('{"lockfileVersion":3}', encoding="utf-8")

    monkeypatch.setattr(
        "lazyreview.services.pr_workspace.shutil.which",
        lambda name: "/usr/bin/npm" if name == "npm" else None,
    )

    calls: list[tuple[list[str], str]] = []

    def fake_run(cmd, cwd=None, **kwargs):
        calls.append((list(cmd), str(cwd)))
        nm = Path(cwd) / "node_modules"
        nm.mkdir(exist_ok=True)
        return MagicMock(returncode=0, stdout="", stderr="")

    with patch("lazyreview.services.pr_workspace.subprocess.run", side_effect=fake_run):
        ensure_worktree_dependencies(wt)
        ensure_worktree_dependencies(wt)

    assert calls == [
        (["npm", "ci"], str(wt)),
        (["npm", "ci"], str(nested)),
    ]
    assert (wt / "node_modules" / _DEPS_STAMP_NAME).is_file()
    assert (nested / "node_modules" / _DEPS_STAMP_NAME).is_file()


def test_ensure_pr_worktree_triggers_dependency_install(
    tmp_path: Path, monkeypatch
):
    settings = _settings(tmp_path)
    conn = connect(settings.db_path)
    init_db(conn)

    source = tmp_path / "source"
    sha_a, _sha_b = _git_repo(source)
    (source / "package.json").write_text('{"name":"demo"}', encoding="utf-8")
    (source / "package-lock.json").write_text("{}", encoding="utf-8")
    subprocess.run(["git", "add", "."], cwd=source, check=True, capture_output=True)
    subprocess.run(
        ["git", "commit", "-m", "pkg"],
        cwd=source,
        check=True,
        capture_output=True,
    )
    sha_pkg = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=source,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()

    monkeypatch.setattr(
        "lazyreview.services.pr_workspace.clone_url",
        lambda owner, repo: str(source),
    )
    seen: list[Path] = []

    def fake_ensure(path: Path) -> None:
        seen.append(path)

    monkeypatch.setattr(
        "lazyreview.services.pr_workspace.ensure_worktree_dependencies",
        fake_ensure,
    )

    conn.execute(
        """
        INSERT INTO prs (owner, repo, number, url, title, base_ref, head_ref, head_sha, state)
        VALUES ('acme', 'demo', 3, 'https://example/pr/3', 't', 'main', 'feat', ?, 'open')
        """,
        (sha_pkg,),
    )
    conn.commit()
    pr = dict(conn.execute("SELECT * FROM prs WHERE id = 1").fetchone())

    wt = ensure_pr_worktree(settings, pr, sha_pkg, conn=conn)
    assert seen == [wt]
    assert (wt / "package.json").is_file()
    conn.close()
