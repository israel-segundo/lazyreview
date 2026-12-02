"""PR activity snapshot fetch + host injection."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

from lazyreview.db import (
    create_consolidation,
    create_feedback_action,
    mark_consolidation_feedback_provided,
    update_consolidation,
    upsert_pr,
)
from lazyreview.db.schema import connect, init_db
from lazyreview.services.gh import fetch_pr_review_activity, list_pr_comments
from lazyreview.services.pr_activity import (
    build_prior_feedback_snapshot,
    write_pr_activity_files,
)


def _conn(tmp_path: Path):
    db = tmp_path / "t.db"
    conn = connect(db)
    init_db(conn)
    return conn


def test_fetch_pr_review_activity_parses_fixtures():
    calls: list[list[str]] = []

    def fake_run(args, **_kwargs):
        calls.append(list(args))
        joined = " ".join(args)
        if args[:2] == ["pr", "view"]:
            return json.dumps(
                {
                    "title": "Fix widget",
                    "body": "- [x] addressed review feedback\nWon't fix the nit.",
                    "url": "https://github.com/acme/demo/pull/7",
                    "author": {"login": "alice"},
                    "headRefOid": "abc123",
                }
            )
        if "issues/7/comments" in joined:
            return json.dumps(
                [
                    {
                        "id": 1,
                        "user": {"login": "bob"},
                        "body": "Please fix null check",
                        "html_url": "https://example/c1",
                        "created_at": "2026-01-01T00:00:00Z",
                        "author_association": "MEMBER",
                    }
                ]
            )
        if "pulls/7/comments" in joined:
            return json.dumps(
                [
                    {
                        "id": 10,
                        "user": {"login": "bob"},
                        "body": "NPE here",
                        "html_url": "https://example/i1",
                        "path": "a.py",
                        "line": 12,
                        "in_reply_to_id": None,
                        "created_at": "2026-01-01T00:01:00Z",
                    },
                    {
                        "id": 11,
                        "user": {"login": "alice"},
                        "body": "Out of scope for this PR",
                        "html_url": "https://example/i2",
                        "path": "a.py",
                        "line": 12,
                        "in_reply_to_id": 10,
                        "created_at": "2026-01-01T00:02:00Z",
                    },
                ]
            )
        if "pulls/7/reviews" in joined:
            return json.dumps(
                [
                    {
                        "id": 99,
                        "user": {"login": "bob"},
                        "body": "Overall LGTM with nits",
                        "state": "COMMENTED",
                        "html_url": "https://example/r1",
                        "submitted_at": "2026-01-01T00:03:00Z",
                        "commit_id": "abc123",
                    }
                ]
            )
        if "graphql" in joined:
            return json.dumps(
                {
                    "data": {
                        "repository": {
                            "pullRequest": {
                                "reviewThreads": {
                                    "nodes": [
                                        {
                                            "isResolved": True,
                                            "isOutdated": False,
                                            "comments": {
                                                "nodes": [
                                                    {
                                                        "author": {"login": "bob"},
                                                        "body": "NPE here",
                                                        "createdAt": "2026-01-01T00:01:00Z",
                                                        "path": "a.py",
                                                        "url": "https://example/i1",
                                                    }
                                                ]
                                            },
                                        }
                                    ]
                                }
                            }
                        }
                    }
                }
            )
        raise AssertionError(f"unexpected gh args: {args}")

    with patch("lazyreview.services.gh.run_gh", side_effect=fake_run):
        activity = fetch_pr_review_activity("acme", "demo", 7)
        legacy = list_pr_comments("acme", "demo", 7)

    assert activity["title"] == "Fix widget"
    assert "Won't fix" in activity["body"]
    assert activity["author"] == "alice"
    assert activity["head_sha"] == "abc123"
    assert len(activity["issue_comments"]) == 1
    assert len(activity["inline_comments"]) == 2
    assert activity["inline_comments"][1]["in_reply_to_id"] == 10
    assert len(activity["reviews"]) == 1
    assert activity["reviews"][0]["state"] == "COMMENTED"
    assert len(activity["review_threads"]) == 1
    assert activity["review_threads"][0]["is_resolved"] is True
    assert len(legacy) == 3
    assert legacy[0]["kind"] == "issue"
    assert any(c.get("kind") == "review_inline" for c in legacy)


def test_fetch_pr_review_activity_graphql_degrades():
    def fake_run(args, **_kwargs):
        joined = " ".join(args)
        if args[:2] == ["pr", "view"]:
            return json.dumps(
                {
                    "title": "t",
                    "body": "",
                    "url": "https://github.com/acme/demo/pull/1",
                    "author": {"login": "a"},
                    "headRefOid": "h",
                }
            )
        if "comments" in joined or "reviews" in joined:
            return "[]"
        if "graphql" in joined:
            from lazyreview.services.gh import GhError

            raise GhError("graphql unavailable")
        raise AssertionError(args)

    with patch("lazyreview.services.gh.run_gh", side_effect=fake_run):
        activity = fetch_pr_review_activity("acme", "demo", 1)

    assert activity["review_threads"] == []
    assert activity["comments"] == []


def test_write_pr_activity_and_prior_feedback(tmp_path: Path):
    conn = _conn(tmp_path)
    pr = upsert_pr(
        conn,
        owner="acme",
        repo="demo",
        number=3,
        url="https://example/pr/3",
        title="t",
        base_ref="main",
        head_ref="feat",
        head_sha="deadbeef",
    )
    consol = create_consolidation(
        conn,
        pr_id=int(pr["id"]),
        head_sha="deadbeef",
        source_run_ids=[],
        agent="claude",
        model="haiku",
        effort="low",
        workdir_path=str(tmp_path / "c"),
        status="queued",
    )
    update_consolidation(
        conn,
        int(consol["id"]),
        status="succeeded",
        findings_json=json.dumps(
            [{"id": "C1", "severity": 1, "title": "null deref", "body": "x"}]
        ),
        publish_body="## Review\n\nPosted\n",
        body="## Review\n\nInternal\n",
        finished_at="2026-01-01T00:00:00+00:00",
    )
    mark_consolidation_feedback_provided(
        conn,
        int(consol["id"]),
        gh_action="comment",
        gh_comment_url="https://example/comment",
    )
    create_feedback_action(
        conn,
        pr_id=int(pr["id"]),
        action="comment",
        source_run_ids=[],
        body="## Review\n\nPosted\n",
        gh_comment_url="https://example/comment",
    )

    prior = build_prior_feedback_snapshot(conn, int(pr["id"]))
    assert prior["latest_posted_consolidation"] is not None
    assert prior["latest_posted_consolidation"]["findings"][0]["id"] == "C1"
    assert len(prior["feedback_actions"]) == 1

    dest = tmp_path / "snap"
    activity = {
        "owner": "acme",
        "repo": "demo",
        "number": 3,
        "title": "t",
        "body": "PR body here",
        "author": "alice",
        "head_sha": "deadbeef",
        "comments": [
            {
                "kind": "issue",
                "user": "bob",
                "body": "hi",
                "url": "https://example/c",
            }
        ],
        "issue_comments": [],
        "inline_comments": [],
        "reviews": [],
        "review_threads": [],
    }
    write_pr_activity_files(
        dest,
        owner="acme",
        repo="demo",
        number=3,
        conn=conn,
        pr_id=int(pr["id"]),
        activity=activity,
    )
    assert (dest / "pr-activity.json").exists()
    assert (dest / "pr-comments.json").exists()
    assert (dest / "prior-feedback.json").exists()
    loaded = json.loads((dest / "pr-activity.json").read_text(encoding="utf-8"))
    assert loaded["body"] == "PR body here"
    prior_disk = json.loads((dest / "prior-feedback.json").read_text(encoding="utf-8"))
    assert prior_disk["latest_posted_consolidation"]["findings"][0]["title"] == "null deref"
    conn.close()


def test_prompt_contracts_mention_activity_lifecycle():
    from lazyreview.db.schema import (
        _default_consolidator_prompt,
        _default_publish_prompt,
        _default_verify_prompt,
    )

    consolidate = _default_consolidator_prompt()
    assert "pr-activity.json" in consolidate
    assert "prior-feedback.json" in consolidate
    assert "out of scope" in consolidate.lower() or "won't fix" in consolidate.lower()
    assert "resolved" in consolidate.lower()
    assert "author" in consolidate.lower()
    assert "lazyreview" not in consolidate.lower()

    verify = _default_verify_prompt()
    assert "pr-activity.json" in verify
    assert "author_closed" in verify
    assert "prior-feedback.json" in verify

    publish = _default_publish_prompt()
    assert "pr-activity.json" in publish
    assert "out-of-scope" in publish.lower() or "out of scope" in publish.lower()

    skill = (
        Path(__file__).resolve().parents[1]
        / "src/lazyreview/skills/pr-code-review-batch/SKILL.md"
    ).read_text(encoding="utf-8")
    assert "pr-activity.json" in skill
    assert "Finding lifecycle" in skill
    assert "won't fix" in skill.lower() or "out of scope" in skill.lower()
