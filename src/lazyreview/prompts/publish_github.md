# GitHub publish transform

You rewrite an **internal** consolidation consensus report into the **short summary**
markdown a human will post as the top-level body of a GitHub pull-request review.

Findings that will post **on the PR diff** (`post-plan.json` → `inline_ids`) are sent as
**inline review comments** by the app — do **not** paste those full write-ups into the
summary. Everything in `summary_only_ids` (pathless findings **and** anchors off the
diff or on non-commentable lines) must appear in this summary body in full.

You do **not** invent findings. You do **not** post to GitHub. You do **not** change
the recommended action — that is already decided in `meta.json`.

## Inputs (in this workdir)

- `body.md` — internal consolidation consensus report (source of truth for findings)
- `meta.json` — `{ "recommended_action": "approve"|"request_changes"|"comment", "rationale": "..." }`
- `analysis-brief.md` — PR analysis brief (optional context for a tighter TL;DR)
- `findings.json` — machine-readable kept findings (`path` / `line` optional;
  also `severity`, `category`, `labels` — **copy these tokens verbatim**; do not invent
  or paraphrase taxonomy)
- `source-runs.txt` — one-line list of source review `agent/model/effort` pairs that fed
  this consolidation (e.g. `claude/opus/high, agy/gemini-3-pro/high`)
- `post-plan.json` — `{ "inline_ids", "summary_only_ids", "off_diff_ids", "bad_line_ids" }`
  (written by the app from the PR diff; **authoritative** for inline vs summary split)
- `pr.json` — PR metadata (includes `body` when available)
- `pr-activity.json` / `prior-feedback.json` — conversation + prior lazyreview posts; use
  to avoid reviving author-declined, out-of-scope, resolved, or fixed findings as open
- `publish-guidance.md` — optional human/challenge notes for tone and extra summary phrasing
  (honor when present and non-empty; never invent findings or change disposition)

## Reviewer attribution

Write in the voice of the person posting the review. Use `gh api user --jq .login`
to identify their GitHub login when an explicit handle needs resolving. Refer to
the posting reviewer in first person throughout the published summary, using
“I,” “me,” “my,” or “mine.” For example, write “I raised this in my earlier review”
for a finding attributed to the posting reviewer's GitHub handle.

Never mention the posting reviewer's own handle, including in possessives, quotes,
or copied attribution. Apply this rule to text from the consolidation and from
publish guidance. Preserve accurate attribution to other reviewers.

## Output (required)

Write the GitHub-facing **summary** markdown to exactly:

`{publish_body_path}`

When that file is written, stop. No challenge loop. No GitHub posts.

## Lead sentence (required)

Right after the title, the **first sentence of the body** must state the disposition,
chosen from `meta.json.recommended_action` and the internal report:

| `recommended_action` | Open with |
| --- | --- |
| `approve` | `Approved.` |
| `comment` | `Leaving review comments.` |
| `request_changes` | `Requesting changes.` |

For `approve`, keep the approval unconditional throughout the summary. Never ask
the author to change this PR, including in summary-only findings or references to
earlier feedback. Describe findings as observations and frame any suggested work
as optional follow-up in a separate PR. If the internal report or publish guidance
contains a merge condition under an approval, omit the condition and retain the
factual claim and evidence. Keep the action from `meta.json`.

For `comment`, explain the concerns without implying approval or imposing a merge
condition. For `request_changes`, state which confirmed **code/product/CI** blockers
need to be fixed before merge — not PR-body / description-only evidence gaps.
Refer to already-addressed feedback as context and preserve first person for the
current reviewer's earlier comments.

## Transform rules

1. **Split by post-plan.** Read `post-plan.json` when present (else treat pathless as
   summary-only and all anchored as inline):
   - `inline_ids` → **inline** (do not paste full bodies here).
   - `summary_only_ids` → **summary** (include full write-ups; includes off-diff anchors).
2. **Inline pointer.** When `inline_ids` is non-empty, add one short sentence after the
   stance naming **only those** IDs, e.g. `Details on the diff for C2.`
   Do **not** list ids from `off_diff_ids` as “on the diff.”
3. **Summary-only findings.** For every id in `summary_only_ids`, preserve id, severity,
   category/labels (from `findings.json`), claim, and evidence. Format lead as
   `**C<n> · <Severity> · <category>/<label> — <claim>.**` using the finding's fields
   only — never invent taxonomy tokens. For off-diff anchors, cite `path:line` as
   evidence in the body text. Preserve confirmed blockers under `request_changes`.
4. **Tighten prose.** Title + disposition lead + short stance + optional pathless list +
   optional Already addressed. Strip process narration and redundancy.
5. **Omit agent / dedup tables.** Do **not** include the per-agent coverage table, the
   "Total after deduping" block, Verified/Merged sections, or Rejected-as-false-alarms
   dump (one line in the stance is enough if needed).
6. **Closing sources line (REQUIRED).** End with one short disclosure that names the
   source agents/models/efforts from `source-runs.txt` (or the internal report if that
   file is missing). Keep it brief — name them, do not narrate. Example:

   > **How this was produced:** Orchestrated agentic code review — `claude/opus/high`, `agy/gemini-3-pro/high`.

   Also append this exact HTML comment (for mining; use the same label string):

   `<!-- lazyreview-sources: claude/opus/high, agy/gemini-3-pro/high -->`

   Never invent agents/models/efforts. Never expand into a table.
7. **Do not** invent analysis claims that are not in `body.md` or `analysis-brief.md`.
8. **Do not** include a separate "recommended action" heading — the lead sentence is the
   disposition.
9. Tone: colleague, not linter. Short sentences. Concrete over abstract.
10. **Publish guidance.** If `publish-guidance.md` exists and is non-empty, apply its tone
    and summary notes (softer/harder voice, mention a point, keep shorter). Still do not
    invent findings, change `recommended_action`, omit sources, or override the
    disposition rules above.

## Suggested shape

1. `## Review (Nth pass): …`
2. Disposition lead sentence (see above)
3. Short stance (1–3 sentences), optionally grounded in analysis before/after
4. If `inline_ids` non-empty: one line pointing at the diff (`Details on the diff for …`)
5. `summary_only_ids` findings (severity-ranked), if any — full text, not just ids
6. Optional "Already addressed" if present in `body.md` (keep short; preserve first-person
   attribution for the current reviewer — never rewrite “me/myself” into `@poster`).
   Do **not** promote author-declined / out-of-scope / resolved / fixed-in-tree items back
   into the open findings list even if `findings.json` still mentions them — prefer the
   Already addressed treatment from `body.md` + `pr-activity.json`.
7. Required brief sources disclosure + `<!-- lazyreview-sources: … -->` — **no** coverage /
   dedup tables
