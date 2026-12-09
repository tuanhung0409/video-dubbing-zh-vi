"""State/negative/aggregate tests: synthetic plans, no inference or live API."""

import json
import unittest

from hypothesis import given, settings
from hypothesis import strategies as st
from pydantic import ValidationError

from tool_translate.application.workflow_review import fixture, review_workflow
from tool_translate.domain.errors import BLOCKING_WARNINGS, ERRORS, WARNINGS, make_error
from tool_translate.domain.models import Job
from tool_translate.domain.serialization import SchemaError, parse_document, serialize_document
from tool_translate.domain.workflow import (
    JOB_TRANSITIONS,
    TASK_TRANSITIONS,
    ExecutionSnapshot,
    TransitionError,
    WarningInfo,
    WorkUnit,
    add_warning,
    change_unit,
    create_execution,
    finalize,
    request_cancel,
    resume_execution,
    task_transition,
    transition_job,
)


def start() -> ExecutionSnapshot:
    job, units = fixture()
    return transition_job(create_execution(job, units), "running")


def succeed(snapshot: ExecutionSnapshot) -> ExecutionSnapshot:
    for unit in snapshot.units:
        snapshot = change_unit(snapshot, unit.id, "running")
        snapshot = change_unit(snapshot, unit.id, "succeeded")
    return snapshot


class WorkflowTests(unittest.TestCase):
    def test_complete_task_transition_matrix_for_stages_and_segments(self) -> None:
        for current in TASK_TRANSITIONS:
            for target in TASK_TRANSITIONS:
                with self.subTest(current=current, target=target):
                    if target in TASK_TRANSITIONS[current]:
                        self.assertEqual(task_transition(current, target), target)
                    else:
                        with self.assertRaises(TransitionError):
                            task_transition(current, target)

    def test_success_and_snapshot_roundtrip_no_mutation(self) -> None:
        original = start()
        saved = original.model_dump()
        complete = finalize(succeed(original))
        self.assertEqual(complete.job.state, "completed")
        self.assertEqual(complete.job.progress, 1)
        self.assertEqual(original.model_dump(), saved)
        result = parse_document("execution", serialize_document(complete))
        self.assertEqual(result.model_dump(), complete.model_dump())

    def test_completed_rejects_every_unfinished_required_state(self) -> None:
        complete = finalize(succeed(start()))
        for state in ("pending", "running", "failed", "stale", "skipped"):
            data = complete.job.model_dump()
            data["stage_task_states"]["asr"] = state
            with self.assertRaises(ValidationError):
                Job.model_validate(data)
            data = complete.model_dump()
            data["units"][0]["state"] = state
            with self.assertRaises(SchemaError):
                parse_document("execution", json.dumps(data))

    def test_completion_requires_plan_segments_progress_and_no_cancel(self) -> None:
        complete = finalize(succeed(start()))
        for field, value in [
            ("required_stages", []),
            ("segment_task_states", {}),
            ("progress", 0.9),
            ("cancellation_requested", True),
        ]:
            data = complete.job.model_dump()
            data[field] = value
            with self.assertRaises(ValidationError):
                Job.model_validate(data)

    def test_terminal_jobs_cannot_reactivate_or_cancel(self) -> None:
        running = start()
        active = change_unit(running, running.units[0].id, "running")
        states = [
            finalize(succeed(start())),
            finalize(
                add_warning(
                    succeed(start()),
                    WarningInfo(code="CHECK_FAST", segment_id=None, revision=0, acknowledged=False),
                )
            ),
            change_unit(active, active.units[0].id, "failed"),
            transition_job(request_cancel(running), "cancelled"),
            transition_job(running, "interrupted"),
        ]
        for snapshot in states:
            self.assertEqual(JOB_TRANSITIONS[snapshot.job.state], frozenset())
            for target in JOB_TRANSITIONS:
                with self.assertRaises(TransitionError):
                    transition_job(snapshot, target)
            with self.assertRaises(TransitionError):
                request_cancel(snapshot)

    def test_queued_and_running_cancellation_guards_late_results(self) -> None:
        job, units = fixture()
        queued = create_execution(job, units)
        for current in [
            queued,
            start(),
            succeed(start()),
            change_unit(start(), units[0].id, "running"),
            change_unit(start(), units[0].id, "stale"),
        ]:
            requested = request_cancel(current)
            with self.assertRaises(TransitionError):
                transition_job(requested, "completed")
            with self.assertRaises(TransitionError):
                change_unit(requested, units[0].id, "running")
            cancelled = transition_job(requested, "cancelled")
            self.assertTrue(cancelled.job.cancellation_requested)
            with self.assertRaises(TransitionError):
                change_unit(cancelled, units[0].id, "succeeded")

    def test_child_error_propagation_retryable_and_no_resume_same_id(self) -> None:
        running = start()
        active = change_unit(running, running.units[0].id, "running")
        failed = change_unit(
            active,
            active.units[0].id,
            "failed",
            make_error("API_TIMEOUT", "asr", active.units[0].segment_id),
        )
        self.assertEqual(failed.job.state, "failed")
        self.assertEqual(failed.job.stage_task_states["asr"], "failed")
        self.assertEqual(next(iter(failed.job.segment_task_states.values())), "failed")
        self.assertTrue(failed.job.error.retryable)
        with self.assertRaises(TransitionError):
            resume_execution(failed, failed.job.id)
        resumed = resume_execution(failed, "00000000-0000-4000-8000-000000000099")
        self.assertEqual(resumed.job.state, "queued")
        self.assertEqual(resumed.resumed_from, failed.job.id)
        self.assertEqual(resumed.job.input_revision, failed.job.input_revision)
        self.assertEqual(resumed.job.progress, 0)
        self.assertIsNone(resumed.job.error)
        self.assertEqual(failed.job.state, "failed")

    def test_100_percent_does_not_hide_warning(self) -> None:
        done = succeed(start())
        warned = finalize(
            add_warning(
                done,
                WarningInfo(code="CHECK_FAST", segment_id=None, revision=0, acknowledged=False),
            )
        )
        self.assertEqual(warned.job.progress, 1)
        self.assertEqual(warned.job.state, "needs_review")
        self.assertIn("CHECK_FAST", warned.job.warnings)
        accepted = finalize(
            add_warning(
                done, WarningInfo(code="CHECK_FAST", segment_id=None, revision=0, acknowledged=True)
            )
        )
        self.assertEqual(accepted.job.state, "completed")
        self.assertEqual(accepted.warnings[0].code, "CHECK_FAST")

    def test_warning_blocking_revision_owner_unknown(self) -> None:
        for code in BLOCKING_WARNINGS:
            with self.assertRaises(ValidationError):
                WarningInfo(code=code, segment_id=None, revision=0, acknowledged=True)
        with self.assertRaises(ValidationError):
            WarningInfo(code="unknown", segment_id=None, revision=0, acknowledged=False)
        for revision, owner in [(1, None), (0, "00000000-0000-4000-8000-000000000088")]:
            with self.assertRaises(TransitionError):
                add_warning(
                    start(),
                    WarningInfo(
                        code="CHECK_SHORT", segment_id=owner, revision=revision, acknowledged=False
                    ),
                )

    def test_empty_job_and_no_segment_never_completed(self) -> None:
        job, units = fixture()
        for plan in [[], [WorkUnit.model_validate({**units[0].model_dump(), "segment_id": None})]]:
            run = transition_job(create_execution(job, plan), "running")
            final = finalize(succeed(run))
            self.assertEqual(final.job.state, "needs_review")
            self.assertIn("NO_SPEECH", final.job.warnings)
            self.assertEqual(final.job.progress, 1 if plan else 0)

    def test_stale_and_required_skip_do_not_complete(self) -> None:
        for state in ("stale", "skipped"):
            run = start()
            result = finalize(change_unit(run, run.units[0].id, state))
            self.assertEqual(result.job.state, "needs_review")
            self.assertEqual(result.job.progress, 0)

    def test_pending_finalize_and_projection_forgery_rejected(self) -> None:
        with self.assertRaises(TransitionError):
            finalize(start())
        data = start().model_dump()
        data["job"]["progress"] = 1
        with self.assertRaises(ValidationError):
            ExecutionSnapshot.model_validate(data)
        data = start().model_dump()
        data["units"].append(data["units"][0])
        with self.assertRaises(ValidationError):
            ExecutionSnapshot.model_validate(data)

    def test_bad_error_detail_is_never_echoed_by_transition(self) -> None:
        active = change_unit(start(), start().units[0].id, "running")
        issue = make_error("WORKER_FAILED", "asr", active.units[0].segment_id)
        data = issue.model_dump()
        data["technical_detail"] = "SECRET_SENTINEL"
        with self.assertRaises(TransitionError) as raised:
            change_unit(active, active.units[0].id, "failed", type(issue).model_validate(data))
        self.assertNotIn("SECRET_SENTINEL", str(raised.exception))
        self.assertEqual(raised.exception.code, "ERROR_CATALOG")

    def test_failed_child_cannot_be_hidden_in_loaded_running_snapshot(self) -> None:
        data = start().model_dump()
        data["units"][0]["state"] = "failed"
        data["job"]["stage_task_states"]["asr"] = "failed"
        data["job"]["segment_task_states"][data["units"][0]["segment_id"]] = "failed"
        with self.assertRaises(ValidationError):
            ExecutionSnapshot.model_validate(data)
        self.assertEqual(make_error("SECRET_DO_NOT_ECHO", "asr").code, "INTERNAL_ERROR")

    def test_catalog_safe_error_messages_and_flags(self) -> None:
        for code, definition in ERRORS.items():
            error = make_error(code, "asr")
            self.assertEqual(error.retryable, definition.retryable)
            self.assertIsNone(error.technical_detail)
            self.assertTrue(definition.recovery)
        self.assertFalse(make_error("API_AUTH", "translation").retryable)
        self.assertFalse(make_error("API_PAYLOAD", "translation").retryable)
        self.assertTrue(make_error("API_TIMEOUT", "translation").retryable)
        self.assertTrue(
            {"NO_SPEECH", "BLOCKED_TIMING", "STALE_RESULT", "CTC_TIMING_REVIEW", "SHORT_CUE_REVIEW"}
            <= WARNINGS.keys()
        )

    @settings(max_examples=100, derandomize=True, deadline=None)
    @given(count=st.integers(1, 20), finished=st.integers(0, 20))
    def test_progress_tracks_finished_units_only(self, count: int, finished: int) -> None:
        finished = min(finished, count)
        job, units = fixture()
        plan = [
            WorkUnit.model_validate(
                {**units[0].model_dump(), "id": f"00000000-0000-4000-8000-{i + 10:012d}"}
            )
            for i in range(count)
        ]
        run = transition_job(create_execution(job, plan), "running")
        for unit in plan[:finished]:
            run = change_unit(change_unit(run, unit.id, "running"), unit.id, "succeeded")
        self.assertEqual(run.job.progress, finished / count)

    def test_partial_stage_and_other_running_unit_remain_running(self) -> None:
        job, units = fixture()
        second = WorkUnit.model_validate(
            {**units[0].model_dump(), "id": "00000000-0000-4000-8000-000000000077"}
        )
        run = transition_job(create_execution(job, [units[0], second]), "running")
        run = change_unit(run, units[0].id, "running")
        run = change_unit(run, second.id, "running")
        run = change_unit(run, units[0].id, "succeeded")
        self.assertEqual(run.job.active_stage, "asr")
        self.assertEqual(run.job.stage_task_states["asr"], "running")
        self.assertEqual(run.job.progress, 0.5)

    def test_application_contract_review_uses_real_transitions(self) -> None:
        result = review_workflow()
        self.assertEqual(result["completed"]["job"]["state"], "completed")
        self.assertEqual(result["warning_at_100_percent"]["job"]["state"], "needs_review")
        self.assertEqual(result["cancelled_restart"], "JOB_TRANSITION_FORBIDDEN")


if __name__ == "__main__":
    unittest.main()
