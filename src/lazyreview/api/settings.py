from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from lazyreview.services.retention import purge_old_runs
from lazyreview.services.settings import get_settings_view, update_app_settings

router = APIRouter(tags=["settings"])


class BatchReviewDefault(BaseModel):
    agent: str = Field(..., min_length=1)
    model: str = Field(..., min_length=1)
    effort: str | None = ""


class SettingsBody(BaseModel):
    run_retention_value: int | None = Field(default=None, ge=1)
    run_retention_unit: str | None = None
    pr_sync_interval_minutes: int | None = Field(default=None, ge=1)
    display_timezone: str | None = None
    consolidator_agent: str | None = None
    consolidator_model: str | None = None
    consolidator_effort: str | None = None
    consolidator_prompt: str | None = None
    verify_agent: str | None = None
    verify_model: str | None = None
    verify_effort: str | None = None
    verify_prompt: str | None = None
    pr_analysis_agent: str | None = None
    pr_analysis_model: str | None = None
    pr_analysis_effort: str | None = None
    pr_analysis_prompt: str | None = None
    pr_analysis_on_head_change: bool | None = None
    publish_prompt: str | None = None
    auto_submit_mode: str | None = None
    auto_submit_labels: list[str] | str | None = None
    auto_kick_reviews: bool | None = None
    batch_randomize_models_effort: bool | None = None
    batch_review_defaults: list[BatchReviewDefault] | None = None
    session_agent: str | None = None
    session_model: str | None = None
    session_effort: str | None = None
    agent_enabled: dict[str, bool] | None = None
    notifications_enabled: dict[str, bool] | None = None


@router.get("/settings")
def read_settings(request: Request):
    return get_settings_view(request.app.state.db)


@router.put("/settings")
def write_settings(body: SettingsBody, request: Request):
    try:
        batch = None
        if body.batch_review_defaults is not None:
            batch = [row.model_dump() for row in body.batch_review_defaults]
        view = update_app_settings(
            request.app.state.db,
            run_retention_value=body.run_retention_value,
            run_retention_unit=body.run_retention_unit,
            pr_sync_interval_minutes=body.pr_sync_interval_minutes,
            display_timezone=body.display_timezone,
            consolidator_agent=body.consolidator_agent,
            consolidator_model=body.consolidator_model,
            consolidator_effort=body.consolidator_effort,
            consolidator_prompt=body.consolidator_prompt,
            verify_agent=body.verify_agent,
            verify_model=body.verify_model,
            verify_effort=body.verify_effort,
            verify_prompt=body.verify_prompt,
            pr_analysis_agent=body.pr_analysis_agent,
            pr_analysis_model=body.pr_analysis_model,
            pr_analysis_effort=body.pr_analysis_effort,
            pr_analysis_prompt=body.pr_analysis_prompt,
            pr_analysis_on_head_change=body.pr_analysis_on_head_change,
            publish_prompt=body.publish_prompt,
            auto_submit_mode=body.auto_submit_mode,
            auto_submit_labels=body.auto_submit_labels,
            auto_kick_reviews=body.auto_kick_reviews,
            batch_randomize_models_effort=body.batch_randomize_models_effort,
            batch_review_defaults=batch,
            session_agent=body.session_agent,
            session_model=body.session_model,
            session_effort=body.session_effort,
            agent_enabled=body.agent_enabled,
            notifications_enabled=body.notifications_enabled,
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    # Wake syncer so a shorter interval takes effect without waiting
    syncer = getattr(request.app.state, "pr_syncer", None)
    if syncer is not None and body.pr_sync_interval_minutes is not None:
        syncer.wake()
    return view


@router.post("/settings/purge-runs")
def purge_runs(request: Request):
    result = purge_old_runs(request.app.state.db, request.app.state.settings)
    return result
