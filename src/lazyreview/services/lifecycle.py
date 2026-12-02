"""Process-global handles so DB upserts can cancel runners / enqueue analyses."""

from __future__ import annotations

import logging
from typing import Any

logger = logging.getLogger(__name__)

HEAD_MOVED_CANCEL_REASON = "Cancelled: PR head moved"

_jobs: Any | None = None
_consolidations: Any | None = None
_analyses: Any | None = None
_sessions: Any | None = None
_settings: Any | None = None


def bind(
    *,
    settings: Any,
    jobs: Any,
    consolidations: Any,
    analyses: Any,
    sessions: Any | None = None,
) -> None:
    global _jobs, _consolidations, _analyses, _sessions, _settings
    _settings = settings
    _jobs = jobs
    _consolidations = consolidations
    _analyses = analyses
    _sessions = sessions


def unbind() -> None:
    global _jobs, _consolidations, _analyses, _sessions, _settings
    _jobs = None
    _consolidations = None
    _analyses = None
    _sessions = None
    _settings = None


def on_pr_head_changed(conn: Any, pr_id: int) -> None:
    """Cancel in-flight work for a new head and refresh the shared worktree."""
    reason = HEAD_MOVED_CANCEL_REASON
    if _jobs is not None and hasattr(_jobs, "cancel_for_pr"):
        try:
            _jobs.cancel_for_pr(pr_id, reason=reason)
        except Exception:
            logger.exception("failed cancelling review runs for pr_id=%s", pr_id)
    if _consolidations is not None and hasattr(_consolidations, "cancel_for_pr"):
        try:
            _consolidations.cancel_for_pr(pr_id, reason=reason)
        except Exception:
            logger.exception("failed cancelling consolidations for pr_id=%s", pr_id)
    if _analyses is not None:
        try:
            _analyses.cancel_for_pr(pr_id, reason=reason)
        except Exception:
            logger.exception("failed cancelling analyses for pr_id=%s", pr_id)
    if _sessions is not None and hasattr(_sessions, "cancel_for_pr"):
        try:
            _sessions.cancel_for_pr(pr_id, reason=reason)
        except Exception:
            logger.exception("failed cancelling chat rounds for pr_id=%s", pr_id)

    _refresh_worktree_after_head_change(conn, pr_id)


def _refresh_worktree_after_head_change(conn: Any, pr_id: int) -> None:
    """Move the shared PR checkout to the new head when idle."""
    if _settings is None:
        return
    try:
        from lazyreview.db import get_pr
        from lazyreview.services.pr_workspace import (
            refresh_pr_worktree,
            worktree_in_use,
            worktree_path,
        )
    except Exception:
        logger.exception("failed importing worktree helpers for pr_id=%s", pr_id)
        return

    try:
        pr = get_pr(conn, pr_id)
    except Exception:
        logger.exception("failed loading PR %s for worktree refresh", pr_id)
        return
    if not pr:
        return

    head = (pr.get("head_sha") or "").strip()
    if not head:
        return

    status = str(pr.get("workspace_status") or "")
    if status in ("pending_delete", "deleted"):
        return

    # Only refresh when a checkout already exists (or is marked active). Brand-new
    # PRs get a worktree on the first analysis/review job.
    dest = worktree_path(_settings, pr_id)
    has_path = bool((pr.get("workspace_path") or "").strip())
    if status not in ("active",) and not has_path and not dest.exists():
        return

    if worktree_in_use(pr_id):
        logger.info(
            "worktree in use for pr_id=%s; deferring refresh to next hold_worktree",
            pr_id,
        )
        return

    try:
        refresh_pr_worktree(_settings, pr, head, conn=conn)
    except Exception:
        logger.exception("failed refreshing worktree for pr_id=%s", pr_id)


def _cancel_analyses(pr_id: int, reason: str) -> None:
    if _analyses is None:
        return
    try:
        _analyses.cancel_for_pr(pr_id, reason=reason)
    except Exception:
        pass


def on_pr_upserted(
    conn: Any, pr: dict[str, Any], *, is_new: bool = False, head_moved: bool = False
) -> None:
    """Enqueue analysis on create (and on new head when settings allow); prune terminal PRs."""
    from lazyreview.services.analysis_eligibility import analysis_ineligible_reason
    from lazyreview.services.pr_workspace import queue_workspace_deletion
    from lazyreview.services.settings import get_pr_analysis_on_head_change

    state = (pr.get("state") or "").lower()
    if state in ("closed", "merged"):
        try:
            queue_workspace_deletion(conn, int(pr["id"]))
        except Exception:
            pass

    # Stop burning tokens once the PR is no longer reviewable.
    skip = analysis_ineligible_reason(pr, allow_draft=False)
    if skip:
        pr_id = int(pr["id"])
        _cancel_analyses(pr_id, f"Skipped: {skip}")
        # Merge-queue / closed / merged: also stop review runs and consolidations.
        # Drafts only cancel analysis (manual review is still allowed).
        from lazyreview.services.analysis_eligibility import in_merge_queue

        stop_reason = f"Skipped: {skip}"
        if in_merge_queue(pr) or state in ("closed", "merged"):
            if _jobs is not None and hasattr(_jobs, "cancel_for_pr"):
                try:
                    _jobs.cancel_for_pr(pr_id, reason=stop_reason)
                except Exception:
                    pass
            if _consolidations is not None and hasattr(_consolidations, "cancel_for_pr"):
                try:
                    _consolidations.cancel_for_pr(pr_id, reason=stop_reason)
                except Exception:
                    pass
            if _sessions is not None and hasattr(_sessions, "cancel_for_pr"):
                try:
                    _sessions.cancel_for_pr(pr_id, reason=stop_reason)
                except Exception:
                    pass
        return

    should_enqueue = is_new or (
        head_moved and get_pr_analysis_on_head_change(conn)
    )
    if not should_enqueue:
        return
    # New PRs only auto-analyze when we are a requested reviewer. Head moves must
    # still re-queue even when sync temporarily clears review_requested (org
    # dismiss-stale-approvals drops the PR from --review-requested @me before
    # reconcile flips it back on).
    if is_new and not int(pr.get("review_requested") or 0):
        return
    if _settings is None:
        return
    from lazyreview.services.analysis_enqueue import AnalysisSkipped, ensure_analysis_for_pr

    try:
        ensure_analysis_for_pr(conn, _settings, _analyses, int(pr["id"]), force=False)
    except AnalysisSkipped:
        pass
    except Exception:
        logger.exception(
            "failed to enqueue PR analysis for pr_id=%s (is_new=%s head_moved=%s)",
            pr.get("id"),
            is_new,
            head_moved,
        )


def on_analysis_succeeded(conn: Any, analysis: dict[str, Any]) -> None:
    """After analysis succeeds, optionally auto-kick batch review + consolidation."""
    if _settings is None or _jobs is None:
        return
    pr_id = int(analysis.get("pr_id") or 0)
    if not pr_id:
        return
    from lazyreview.services.batch_review import maybe_auto_kick_reviews

    try:
        maybe_auto_kick_reviews(conn, _settings, _jobs, pr_id)
    except Exception:
        logger.exception("auto-kick after analysis failed for pr_id=%s", pr_id)
