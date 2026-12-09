"""Pure transitions over validated snapshots, not a worker/pipeline implementation."""

from typing import Literal, Self

from pydantic import ValidationError, model_validator
from pydantic_core import PydanticCustomError

from tool_translate.domain.errors import BLOCKING_WARNINGS, ERRORS, WARNINGS, make_error
from tool_translate.domain.models import (
    Contract,
    ErrorInfo,
    Id,
    Job,
    Nonnegative,
    Stage,
    TaskState,
    Versioned,
)

JobState = Literal[
    "queued", "running", "completed", "needs_review", "failed", "cancelled", "interrupted"
]
JOB_TRANSITIONS: dict[str, frozenset[str]] = {
    "queued": frozenset({"running", "cancelled"}),
    "running": frozenset({"completed", "needs_review", "failed", "cancelled", "interrupted"}),
    "completed": frozenset(),
    "needs_review": frozenset(),
    "failed": frozenset(),
    "cancelled": frozenset(),
    "interrupted": frozenset(),
}
TASK_TRANSITIONS: dict[str, frozenset[str]] = {
    "pending": frozenset({"running", "skipped", "stale"}),
    "running": frozenset({"succeeded", "failed", "stale"}),
    "succeeded": frozenset({"stale"}),
    "failed": frozenset({"pending", "stale"}),
    "stale": frozenset({"pending"}),
    "skipped": frozenset({"stale"}),
}


class TransitionError(ValueError):
    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(code)


def task_transition(current: TaskState, target: TaskState) -> TaskState:
    if target not in TASK_TRANSITIONS[current]:
        raise TransitionError("TASK_TRANSITION_FORBIDDEN")
    return target


class WorkUnit(Contract):
    id: Id
    stage: Stage
    segment_id: Id | None
    state: TaskState
    required: bool


class WarningInfo(Contract):
    code: str
    segment_id: Id | None
    revision: Nonnegative
    acknowledged: bool

    @model_validator(mode="after")
    def known(self) -> Self:
        if self.code not in WARNINGS:
            raise PydanticCustomError("WARNING_UNKNOWN", "Unknown warning code")
        if self.acknowledged and self.code in BLOCKING_WARNINGS:
            raise PydanticCustomError(
                "WARNING_BLOCKING", "Blocking warning cannot be acknowledged away"
            )
        return self


def aggregate(states: list[TaskState]) -> TaskState:
    if "failed" in states:
        return "failed"
    if "stale" in states:
        return "stale"
    if "running" in states:
        return "running"
    if not states:
        return "pending"
    if "pending" in states:
        return "running" if any(s in ("succeeded", "skipped") for s in states) else "pending"
    if all(s == "skipped" for s in states):
        return "skipped"
    return "succeeded"


def projection(units: list[WorkUnit], warnings: list[WarningInfo]) -> dict[str, object]:
    stages = {u.stage for u in units}
    segments = {u.segment_id for u in units if u.segment_id is not None}
    done = sum(u.state == "succeeded" or (u.state == "skipped" and not u.required) for u in units)
    return {
        "progress": done / len(units) if units else 0.0,
        "stage_task_states": {
            s: aggregate([u.state for u in units if u.stage == s]) for s in stages
        },
        "required_stages": sorted({u.stage for u in units if u.required}),
        "segment_task_states": {
            s: aggregate([u.state for u in units if u.segment_id == s]) for s in segments
        },
        "warnings": sorted({w.code for w in warnings if not w.acknowledged}),
    }


class ExecutionSnapshot(Versioned):
    job: Job
    units: list[WorkUnit]
    warnings: list[WarningInfo]
    resumed_from: Id | None

    @model_validator(mode="after")
    def consistent(self) -> Self:
        ids = [u.id for u in self.units]
        if len(ids) != len(set(ids)):
            raise PydanticCustomError("DUPLICATE_ID", "Duplicate work-unit id")
        expected = projection(self.units, self.warnings)
        data = self.job.model_dump()
        for key, value in expected.items():
            if data[key] != value:
                raise PydanticCustomError(
                    "JOB_PROJECTION", "Job summary differs from work-unit plan"
                )
        segment_ids = {u.segment_id for u in self.units if u.segment_id is not None}
        if any(w.segment_id is not None and w.segment_id not in segment_ids for w in self.warnings):
            raise PydanticCustomError("WARNING_OWNER", "Warning refers to an unknown segment")
        if any(w.revision != self.job.input_revision for w in self.warnings):
            raise PydanticCustomError(
                "WARNING_REVISION", "Warning acknowledgement belongs to another revision"
            )
        if self.job.state == "completed" and any(
            u.required and u.state != "succeeded" for u in self.units
        ):
            raise PydanticCustomError("JOB_NOT_READY", "Required work units are not succeeded")
        if self.job.state == "failed" and not any(u.state == "failed" for u in self.units):
            raise PydanticCustomError(
                "JOB_FAILURE_SOURCE", "Failed execution needs a failed work unit"
            )
        if any(u.state == "failed" for u in self.units) and self.job.state in (
            "queued",
            "running",
            "completed",
            "needs_review",
        ):
            raise PydanticCustomError("JOB_FAILURE_SOURCE", "Child failure must propagate to job")
        if self.job.error is not None:
            if not any(
                u.state == "failed"
                and u.stage == self.job.error.stage
                and u.segment_id == self.job.error.segment_id
                for u in self.units
            ):
                raise PydanticCustomError("ERROR_OWNER", "Error must belong to a failed work unit")
            definition = ERRORS.get(self.job.error.code)
            if (
                definition is None
                or self.job.error.retryable != definition.retryable
                or self.job.error.safe_message != definition.message
                or self.job.error.technical_detail is not None
            ):
                raise PydanticCustomError("ERROR_CATALOG", "Use a safe catalog error")
        return self


def create_execution(job: Job, units: list[WorkUnit]) -> ExecutionSnapshot:
    data = job.model_dump()
    if job.state != "queued" or any(u.state != "pending" for u in units):
        raise TransitionError("JOB_INITIAL_STATE")
    data.update(projection(units, []))
    return ExecutionSnapshot(
        schema_version=1, job=Job.model_validate(data), units=units, warnings=[], resumed_from=None
    )


def _update(snapshot: ExecutionSnapshot, **changes: object) -> ExecutionSnapshot:
    data = snapshot.model_dump()
    data.update(changes)
    try:
        return ExecutionSnapshot.model_validate(data)
    except ValidationError as error:
        code = str(error.errors(include_input=False, include_context=False)[0]["type"])
        raise TransitionError(code if code.isupper() else "WORKFLOW_SCHEMA") from None


def transition_job(snapshot: ExecutionSnapshot, target: JobState) -> ExecutionSnapshot:
    if target not in JOB_TRANSITIONS[snapshot.job.state]:
        raise TransitionError("JOB_TRANSITION_FORBIDDEN")
    if snapshot.job.cancellation_requested and target not in ("cancelled", "interrupted"):
        raise TransitionError("CANCELLATION_PENDING")
    data = snapshot.job.model_dump()
    data["state"] = target
    if target != "running":
        data["active_stage"] = None
    try:
        return _update(snapshot, job=data)
    except ValueError:
        raise TransitionError("JOB_NOT_READY") from None


def change_unit(
    snapshot: ExecutionSnapshot, unit_id: str, target: TaskState, error: ErrorInfo | None = None
) -> ExecutionSnapshot:
    if snapshot.job.state != "running" or snapshot.job.cancellation_requested:
        raise TransitionError("JOB_NOT_DISPATCHABLE")
    units = list(snapshot.units)
    index = next((i for i, u in enumerate(units) if u.id == unit_id), None)
    if index is None:
        raise TransitionError("UNIT_UNKNOWN")
    unit = units[index]
    state = task_transition(unit.state, target)
    unit_data = unit.model_dump()
    unit_data["state"] = state
    units[index] = WorkUnit.model_validate(unit_data)
    job_data = snapshot.job.model_dump()
    job_data.update(projection(units, snapshot.warnings))
    active = {u.stage for u in units if u.state == "running"}
    job_data["active_stage"] = next(iter(active)) if len(active) == 1 else None
    if target == "failed":
        issue = error or make_error("WORKER_FAILED", unit.stage, unit.segment_id)
        if issue.stage != unit.stage or issue.segment_id != unit.segment_id:
            raise TransitionError("ERROR_OWNER")
        job_data["error"] = issue.model_dump()
        job_data["state"] = "failed"
        job_data["active_stage"] = None
    elif error is not None:
        raise TransitionError("ERROR_WITHOUT_FAILURE")
    return _update(snapshot, job=job_data, units=[u.model_dump() for u in units])


def add_warning(snapshot: ExecutionSnapshot, warning: WarningInfo) -> ExecutionSnapshot:
    if snapshot.job.state != "running" or snapshot.job.cancellation_requested:
        raise TransitionError("JOB_NOT_DISPATCHABLE")
    warnings = [*snapshot.warnings, warning]
    data = snapshot.job.model_dump()
    data.update(projection(snapshot.units, warnings))
    return _update(snapshot, job=data, warnings=[w.model_dump() for w in warnings])


def request_cancel(snapshot: ExecutionSnapshot) -> ExecutionSnapshot:
    if snapshot.job.state not in ("queued", "running"):
        raise TransitionError("JOB_TRANSITION_FORBIDDEN")
    data = snapshot.job.model_dump()
    data["cancellation_requested"] = True
    return _update(snapshot, job=data)


def finalize(snapshot: ExecutionSnapshot) -> ExecutionSnapshot:
    if snapshot.job.state != "running":
        raise TransitionError("JOB_TRANSITION_FORBIDDEN")
    if snapshot.job.cancellation_requested:
        raise TransitionError("CANCELLATION_PENDING")
    if any(u.state in ("pending", "running") for u in snapshot.units):
        raise TransitionError("WORK_PENDING")
    if not snapshot.job.segment_task_states:
        snapshot = add_warning(
            snapshot,
            WarningInfo(
                code="NO_SPEECH",
                segment_id=None,
                revision=snapshot.job.input_revision,
                acknowledged=False,
            ),
        )
    review = bool(snapshot.job.warnings) or any(
        u.state in ("failed", "stale") or (u.required and u.state != "succeeded")
        for u in snapshot.units
    )
    return transition_job(snapshot, "needs_review" if review else "completed")


def resume_execution(snapshot: ExecutionSnapshot, new_job_id: str) -> ExecutionSnapshot:
    if snapshot.job.state not in ("failed", "cancelled", "interrupted", "needs_review"):
        raise TransitionError("JOB_RESUME_FORBIDDEN")
    if new_job_id == snapshot.job.id:
        raise TransitionError("RESUME_NEW_ID_REQUIRED")
    # Reset all units: reuse needs real checkpoint checksum/config/revision validation (T042).
    units = [
        WorkUnit.model_validate({**u.model_dump(), "state": "pending"}) for u in snapshot.units
    ]
    data = snapshot.job.model_dump()
    data.update(
        id=new_job_id,
        state="queued",
        active_stage=None,
        error=None,
        cancellation_requested=False,
        completed_stage_checkpoints={},
    )
    data.update(projection(units, snapshot.warnings))
    return ExecutionSnapshot(
        schema_version=1,
        job=Job.model_validate(data),
        units=units,
        warnings=snapshot.warnings,
        resumed_from=snapshot.job.id,
    )
