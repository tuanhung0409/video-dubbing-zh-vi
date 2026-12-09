"""Synthetic state contract scenarios; never a media/model/API run."""

from typing import Any

from tool_translate.domain.errors import make_error
from tool_translate.domain.models import Job
from tool_translate.domain.workflow import (
    TransitionError,
    WarningInfo,
    WorkUnit,
    add_warning,
    change_unit,
    create_execution,
    finalize,
    request_cancel,
    resume_execution,
    transition_job,
)


def fixture() -> tuple[Job, list[WorkUnit]]:
    job = Job(
        schema_version=1,
        id="00000000-0000-4000-8000-000000000001",
        project_id="00000000-0000-4000-8000-000000000002",
        input_revision=0,
        state="queued",
        active_stage=None,
        completed_stage_checkpoints={},
        segment_task_states={},
        attempts=0,
        progress=0.0,
        cancellation_requested=False,
        error=None,
    )
    units = [
        WorkUnit(
            id="00000000-0000-4000-8000-000000000003",
            stage="asr",
            segment_id="00000000-0000-4000-8000-000000000004",
            state="pending",
            required=True,
        )
    ]
    return job, units


def review_workflow() -> dict[str, Any]:
    job, units = fixture()
    start = transition_job(create_execution(job, units), "running")
    done = change_unit(change_unit(start, units[0].id, "running"), units[0].id, "succeeded")
    completed = finalize(done)
    warned = finalize(
        add_warning(
            done,
            WarningInfo(code="VAD_REGION_REVIEW", segment_id=None, revision=0, acknowledged=False),
        )
    )
    cancelled = transition_job(request_cancel(start), "cancelled")
    try:
        transition_job(cancelled, "running")
        forbidden = "FAIL"
    except TransitionError as error:
        forbidden = error.code
    resumed = resume_execution(cancelled, "00000000-0000-4000-8000-000000000005")
    failed = change_unit(
        change_unit(start, units[0].id, "running"),
        units[0].id,
        "failed",
        make_error("WORKER_FAILED", "asr", units[0].segment_id),
    )
    return {
        "scope": "Dữ liệu tổng hợp kiểm contract T008; không chạy video/model/API.",
        "completed": completed.model_dump(),
        "warning_at_100_percent": warned.model_dump(),
        "cancelled_restart": forbidden,
        "resume": resumed.model_dump(),
        "child_failure": failed.model_dump(),
    }
