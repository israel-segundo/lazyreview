"""Host-built PR conversation snapshots for review / consolidate / publish."""

from __future__ import annotations

import json
import logging
import sqlite3
from pathlib import Path
from typing import Any

from lazyreview.db import list_consolidations_for_pr, list_feedback_actions
from lazyreview.services.gh import GhError, fetch_pr_review_activity

logger = logging.getLogger(__name__)


def build_prior_feedback_snapshot(
    conn: sqlite3.Connection, pr_id: int
) -> dict[str, Any]:
    """
    What lazyreview already posted / consolidated for this PR.

    Used so later passes re-check prior claims instead of treating them as new
    open findings when the author already accepted, declined, or fixed them.
    """
    actions = list_feedback_actions(conn, pr_id)
    slim_actions: list[dict[str, Any]] = []
    for a in actions:
        slim_actions.append(
            {
                "id": a.get("id"),
                "action": a.get("action"),
                "body": a.get("body") or "",
                "gh_comment_url": a.get("gh_comment_url"),
                "gh_review_id": a.get("gh_review_id"),
                "dedup_summary": a.get("dedup_summary"),
                "auto_submitted": bool(a.get("auto_submitted")),
                "created_at": a.get("created_at"),
            }
        )

    posted: dict[str, Any] | None = None
    for c in list_consolidations_for_pr(conn, pr_id):
        if not int(c.get("feedback_provided") or 0):
            continue
        findings_raw = c.get("findings_json")
        findings: Any = []
        if findings_raw:
            try:
                findings = json.loads(findings_raw)
            except (TypeError, json.JSONDecodeError):
                findings = []
        posted = {
            "consolidation_id": c.get("id"),
            "head_sha": c.get("head_sha"),
            "gh_action": c.get("gh_action"),
            "gh_comment_url": c.get("gh_comment_url"),
            "gh_review_id": c.get("gh_review_id"),
            "findings": findings if isinstance(findings, list) else [],
            "publish_body": c.get("publish_body") or "",
            "body": c.get("body") or "",
            "finished_at": c.get("finished_at") or c.get("created_at"),
        }
        break

    return {
        "feedback_actions": slim_actions,
        "latest_posted_consolidation": posted,
    }


def write_pr_activity_files(
    dest_dir: Path,
    *,
    owner: str,
    repo: str,
    number: int,
    conn: sqlite3.Connection | None = None,
    pr_id: int | None = None,
    activity: dict[str, Any] | None = None,
    prior_feedback: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """
    Write ``pr-activity.json``, legacy ``pr-comments.json``, and optional
    ``prior-feedback.json`` under ``dest_dir``. Returns the activity dict used.
    """
    dest_dir.mkdir(parents=True, exist_ok=True)
    if activity is None:
        try:
            activity = fetch_pr_review_activity(owner, repo, int(number))
        except GhError as e:
            logger.warning(
                "fetch_pr_review_activity failed for %s/%s#%s: %s",
                owner,
                repo,
                number,
                e,
            )
            activity = {
                "owner": owner,
                "repo": repo,
                "number": int(number),
                "title": "",
                "body": "",
                "author": "",
                "head_sha": "",
                "comments": [],
                "issue_comments": [],
                "inline_comments": [],
                "reviews": [],
                "review_threads": [],
                "error": str(e),
            }

    (dest_dir / "pr-activity.json").write_text(
        json.dumps(activity, indent=2), encoding="utf-8"
    )

    # Legacy flat comment list for older prompt references / tools.
    legacy_comments: list[dict[str, Any]] = []
    for c in activity.get("comments") or []:
        if not isinstance(c, dict):
            continue
        item: dict[str, Any] = {
            "kind": c.get("kind"),
            "user": c.get("user"),
            "body": c.get("body") or "",
            "url": c.get("url"),
        }
        if c.get("kind") == "review_inline":
            item["path"] = c.get("path")
            item["line"] = c.get("line")
            if c.get("in_reply_to_id") is not None:
                item["in_reply_to_id"] = c.get("in_reply_to_id")
        legacy_comments.append(item)
    (dest_dir / "pr-comments.json").write_text(
        json.dumps(legacy_comments, indent=2), encoding="utf-8"
    )

    if prior_feedback is None and conn is not None and pr_id is not None:
        try:
            prior_feedback = build_prior_feedback_snapshot(conn, int(pr_id))
        except Exception:
            logger.exception("build_prior_feedback_snapshot failed for pr_id=%s", pr_id)
            prior_feedback = {
                "feedback_actions": [],
                "latest_posted_consolidation": None,
            }

    if prior_feedback is not None:
        (dest_dir / "prior-feedback.json").write_text(
            json.dumps(prior_feedback, indent=2), encoding="utf-8"
        )

    return activity
