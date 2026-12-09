"""Persistent FIFO job queue with one GPU worker, resumable stages and callbacks."""

import json
import logging
import os
import queue
import threading
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.request import Request, urlopen

from tool_translate.api.pipeline import Pipeline
from tool_translate.infrastructure.secrets import redact

log = logging.getLogger("tool_translate.api")

STAGES = ("asr", "translate", "dub")
ARTIFACT_OF_STAGE = {"asr": "asr_dir", "translate": "translation_json", "dub": "output_dir"}
TERMINAL = {"succeeded", "failed", "cancelled"}
RETRYABLE = {
    "ASR_BUSY",
    "INTERRUPTED",
    "MEDIA_TIMEOUT",
    "ROUTER_UNAVAILABLE",
    "TRANSLATION_HTTP",
    "TRANSLATION_NETWORK",
    "TRANSLATION_RESPONSE",
    "TRANSLATION_TIMEOUT",
    "TTS_OOM",
}
CANCEL_CODES = {
    "ASR_CANCELLED",
    "DUB_CANCELLED",
    "MEDIA_CANCELLED",
    "TRANSLATION_CANCELLED",
    "EXPORT_CANCELLED",
}


def _clone(job: dict[str, Any]) -> dict[str, Any]:
    copied: dict[str, Any] = json.loads(json.dumps(job))
    return copied


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def error_info(error: BaseException, stage: str) -> dict[str, Any]:
    from tool_translate.application.dubbing_service import DubbingError
    from tool_translate.infrastructure.router_config import TranslationError

    code = getattr(error, "code", None)
    if not isinstance(code, str):
        code = "INTERNAL_ERROR"
    if isinstance(error, (DubbingError, TranslationError)):
        message = redact(str(error))  # these messages are written to be user-safe
    elif code == "INTERNAL_ERROR":
        message = "Lỗi không mong đợi; xem log server (chi tiết đã ẩn)."
    else:
        message = f"{code}: xem docs/job-api.md và log của stage {stage}."
    return {"code": code, "message": message, "stage": stage, "retryable": code in RETRYABLE}


class JobStore:
    """One job.json per job; writes are atomic so a crash never leaves half a file."""

    def __init__(self, jobs_dir: Path) -> None:
        self.dir = jobs_dir
        self.lock = threading.RLock()
        self.jobs: dict[str, dict[str, Any]] = {}
        for path in sorted(jobs_dir.glob("*/job.json")):
            try:
                job = json.loads(path.read_text("utf-8"))
                self.jobs[job["id"]] = job
            except (OSError, ValueError, KeyError):
                log.warning("Bỏ qua job.json hỏng: %s", path.parent.name)

    def job_dir(self, job_id: str) -> Path:
        return self.dir / job_id

    def save(self, job: dict[str, Any]) -> None:
        with self.lock:
            job["updated_at"] = now()
            self.jobs[job["id"]] = job
            folder = self.job_dir(job["id"])
            folder.mkdir(parents=True, exist_ok=True)
            temp = folder / ("job.json." + uuid.uuid4().hex + ".tmp")
            temp.write_text(json.dumps(job, ensure_ascii=False, indent=2), "utf-8")
            os.replace(temp, folder / "job.json")

    def get(self, job_id: str) -> dict[str, Any] | None:
        with self.lock:
            job = self.jobs.get(job_id)
            return _clone(job) if job else None

    def update(self, job_id: str, **changes: Any) -> dict[str, Any]:
        with self.lock:
            job = self.jobs[job_id]
            job.update(changes)
            self.save(job)
            return _clone(job)

    def list(self, status: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
        with self.lock:
            items = [j for j in self.jobs.values() if status is None or j["status"] == status]
            items.sort(key=lambda j: j["created_at"], reverse=True)
            return [_clone(j) for j in items[:limit]]

    def find_active_by_fingerprint(self, fingerprint: str) -> dict[str, Any] | None:
        with self.lock:
            for job in self.jobs.values():
                if job["source"].get("sha256") == fingerprint and job["status"] not in {
                    "failed",
                    "cancelled",
                }:
                    return _clone(job)
        return None


class JobRunner:
    def __init__(self, store: JobStore, pipeline: Pipeline) -> None:
        self.store = store
        self.pipeline = pipeline
        self.queue: queue.Queue[str] = queue.Queue()
        self.cancels: dict[str, threading.Event] = {}
        self.current: str | None = None
        self.thread = threading.Thread(target=self._loop, name="job-worker", daemon=True)
        self.stopping = threading.Event()

    # ---- lifecycle -------------------------------------------------------------------

    def start(self) -> None:
        """Recover after a restart: running jobs were interrupted, queued ones resume."""
        for job in sorted(self.store.list(limit=10**6), key=lambda j: j["created_at"]):
            if job["status"] == "running":
                self.store.update(
                    job["id"],
                    status="failed",
                    error={
                        "code": "INTERRUPTED",
                        "message": "Server dừng khi job đang chạy; gọi retry để chạy tiếp.",
                        "stage": job.get("stage"),
                        "retryable": True,
                    },
                    finished_at=now(),
                )
            elif job["status"] == "queued":
                self.queue.put(job["id"])
        self.thread.start()

    def stop(self) -> None:
        self.stopping.set()
        for event in self.cancels.values():
            event.set()
        self.queue.put("")

    def alive(self) -> bool:
        return self.thread.is_alive()

    # ---- commands --------------------------------------------------------------------

    def submit(self, job: dict[str, Any]) -> dict[str, Any]:
        self.store.save(job)
        self.queue.put(job["id"])
        return job

    def cancel(self, job_id: str) -> dict[str, Any]:
        job = self.store.get(job_id)
        assert job is not None
        if job["status"] in {"queued", "awaiting_review"}:
            job = self.store.update(job_id, status="cancelled", finished_at=now())
            self._notify(job)
        elif job["status"] == "running":
            self.cancels.setdefault(job_id, threading.Event()).set()
        return self.store.get(job_id) or job

    def retry(self, job_id: str, from_stage: str | None) -> dict[str, Any]:
        job = self.store.get(job_id)
        assert job is not None
        artifacts = dict(job["artifacts"])
        review_approved = job.get("review_approved", False)
        if from_stage is not None:
            # Forget the chosen stage and everything after it; old files stay on disk.
            for stage in STAGES[STAGES.index(from_stage) :]:
                artifacts.pop(ARTIFACT_OF_STAGE[stage], None)
            if from_stage in {"asr", "translate"}:
                review_approved = False
        job = self.store.update(
            job_id,
            status="queued",
            stage=None,
            error=None,
            artifacts=artifacts,
            review_approved=review_approved,
            finished_at=None,
            attempts=job["attempts"] + 1,
        )
        self.queue.put(job_id)
        return job

    def approve(self, job_id: str) -> dict[str, Any]:
        job = self.store.update(job_id, status="queued", review_approved=True)
        self.queue.put(job_id)
        return job

    # ---- worker ----------------------------------------------------------------------

    def _loop(self) -> None:
        while not self.stopping.is_set():
            job_id = self.queue.get()
            if not job_id or self.stopping.is_set():
                continue
            job = self.store.get(job_id)
            if job is None or job["status"] != "queued":
                continue  # cancelled while waiting, or a duplicate queue entry
            self.current = job_id
            try:
                self._run(job)
            except Exception:  # never let one job kill the worker thread
                log.exception("Job %s lỗi ngoài dự kiến", job_id)
                stage = (self.store.get(job_id) or job).get("stage")
                job = self.store.update(
                    job_id,
                    status="failed",
                    error={
                        "code": "INTERNAL_ERROR",
                        "message": "Lỗi không mong đợi; xem log server (chi tiết đã ẩn).",
                        "stage": stage,
                        "retryable": False,
                    },
                    finished_at=now(),
                )
                self._notify(job)
            finally:
                self.current = None
                self.cancels.pop(job_id, None)

    def _run(self, job: dict[str, Any]) -> None:
        job_id = job["id"]
        folder = self.store.job_dir(job_id)
        cancel = self.cancels.setdefault(job_id, threading.Event())
        cancel.clear()
        options = job["options"]
        video = Path(job["source"]["path"])
        self.store.update(job_id, status="running", started_at=job.get("started_at") or now())
        self._event(job_id, {"event": "started", "attempt": job["attempts"]})

        def progress_for(stage: str) -> Any:
            last = [0.0]

            def report(event: dict[str, Any]) -> None:
                done, total = event.get("done"), event.get("total")
                # Throttle disk writes; always record the final step.
                if time.monotonic() - last[0] < 1 and done != total:
                    return
                last[0] = time.monotonic()
                self.store.update(
                    job_id,
                    progress={
                        "stage": event.get("stage", stage),
                        "event": event.get("event"),
                        "done": done if isinstance(done, int) else None,
                        "total": total if isinstance(total, int) else None,
                    },
                )

            return report

        for stage in STAGES:
            job = self.store.get(job_id) or job
            artifacts, metrics = job["artifacts"], job["metrics"]
            if artifacts.get(ARTIFACT_OF_STAGE[stage]):
                continue  # finished in an earlier attempt: resume after it
            if (
                stage == "dub"
                and options.get("pause_after_translation")
                and not job.get("review_approved")
            ):
                job = self.store.update(job_id, status="awaiting_review", stage=None)
                self._event(job_id, {"event": "awaiting_review"})
                self._notify(job)
                return
            self.store.update(job_id, stage=stage, progress={"stage": stage})
            self._event(job_id, {"event": "stage_started", "stage": stage})
            started = time.monotonic()
            try:
                if cancel.is_set():
                    raise _Cancelled()
                if stage == "asr":
                    asr = self.pipeline.run_asr(
                        video,
                        folder / "asr",
                        options.get("audio_stream"),
                        cancel,
                        progress_for("asr"),
                    )
                    artifacts["asr_dir"] = str(asr.directory)
                    metrics.update(
                        video_duration_ms=asr.duration_ms,
                        segments=asr.segments,
                        asr_status=asr.status,
                    )
                elif stage == "translate":
                    reachable, router_code = self.pipeline.router_reachable()
                    if not reachable:
                        raise _StageError(router_code)
                    outcome = self.pipeline.run_translation(
                        Path(artifacts["asr_dir"]),
                        folder / "translation" / "translation.json",
                        cancel,
                        progress_for("translate"),
                    )
                    artifacts["translation_json"] = str(outcome.path)
                    metrics.update(
                        translation_model=outcome.model,
                        characters_zh=outcome.characters_zh,
                        characters_vi=outcome.characters_vi,
                    )
                else:
                    output = self.pipeline.run_dubbing(
                        video,
                        Path(artifacts["translation_json"]),
                        folder / "output",
                        options.get("original_gain_db"),
                        options.get("vietnamese_gain_db"),
                        cancel,
                        progress_for("dub"),
                    )
                    artifacts["output_dir"] = str(output)
            except Exception as error:
                seconds = round(time.monotonic() - started, 3)
                metrics.setdefault("stage_seconds", {})[stage] = seconds
                code = getattr(error, "code", None)
                if isinstance(error, _Cancelled) or cancel.is_set() or code in CANCEL_CODES:
                    job = self.store.update(
                        job_id, status="cancelled", metrics=metrics, finished_at=now()
                    )
                    self._event(job_id, {"event": "cancelled", "stage": stage})
                else:
                    info = error_info(error, stage)
                    if code is None:
                        log.exception("Stage %s của job %s lỗi ngoài dự kiến", stage, job_id)
                    job = self.store.update(
                        job_id, status="failed", error=info, metrics=metrics, finished_at=now()
                    )
                    self._event(job_id, {"event": "failed", **info})
                self._notify(job)
                return
            metrics.setdefault("stage_seconds", {})[stage] = round(time.monotonic() - started, 3)
            self.store.update(job_id, artifacts=artifacts, metrics=metrics)
            self._event(job_id, {"event": "stage_finished", "stage": stage})

        job = self.store.update(
            job_id, status="succeeded", stage=None, progress=None, finished_at=now()
        )
        self._event(job_id, {"event": "succeeded"})
        self._notify(job)

    # ---- side channels ---------------------------------------------------------------

    def _event(self, job_id: str, event: dict[str, Any]) -> None:
        line = redact(json.dumps({"at": now(), **event}, ensure_ascii=False))
        with (self.store.job_dir(job_id) / "events.jsonl").open("a", encoding="utf-8") as file:
            file.write(line + "\n")
        log.info("job %s %s", job_id, line)

    def _notify(self, job: dict[str, Any]) -> None:
        url = job["options"].get("callback_url")
        if not url:
            return
        body = json.dumps({"event": job["status"], "job": public_job(job)}, ensure_ascii=False)

        def deliver() -> None:
            for delay in (0, 2, 8):
                time.sleep(delay)
                try:
                    request = Request(
                        url,
                        data=body.encode("utf-8"),
                        headers={"Content-Type": "application/json"},
                        method="POST",
                    )
                    with urlopen(request, timeout=10):
                        self._event(job["id"], {"event": "callback_sent", "status": job["status"]})
                        return
                except OSError:
                    continue
            self._event(job["id"], {"event": "callback_failed", "status": job["status"]})

        threading.Thread(target=deliver, name="job-callback", daemon=True).start()


class _Cancelled(Exception):
    code = "CANCELLED"


class _StageError(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def public_job(job: dict[str, Any]) -> dict[str, Any]:
    """What the API returns: no absolute paths of the server machine."""
    artifacts = job.get("artifacts", {})
    files = []
    if artifacts.get("asr_dir"):
        files.append("asr.json")
    if artifacts.get("translation_json"):
        files += ["translation.json", "subtitle_zh.srt", "subtitle_vi.srt"]
    if artifacts.get("output_dir"):
        files += ["dubbed_video.mp4", "vietnamese_audio.wav", "mixed_audio.wav", "manifest.json"]
    return {
        "id": job["id"],
        "status": job["status"],
        "stage": job.get("stage"),
        "progress": job.get("progress"),
        "source": {k: job["source"].get(k) for k in ("name", "size_bytes", "sha256")},
        "options": {k: v for k, v in job["options"].items() if k != "callback_url"},
        "metrics": job.get("metrics", {}),
        "error": job.get("error"),
        "attempts": job.get("attempts", 1),
        "files": files,
        "created_at": job.get("created_at"),
        "started_at": job.get("started_at"),
        "finished_at": job.get("finished_at"),
        "updated_at": job.get("updated_at"),
    }


def srt_from_translation(translation_json: Path, language: str) -> str:
    """Subtitles straight from segment timestamps; no timing is invented."""
    data = json.loads(translation_json.read_text("utf-8"))
    field = "translated_text" if language == "vi" else "original_text"

    def stamp(ms: int) -> str:
        hours, rest = divmod(ms, 3_600_000)
        minutes, rest = divmod(rest, 60_000)
        seconds, millis = divmod(rest, 1000)
        return f"{hours:02d}:{minutes:02d}:{seconds:02d},{millis:03d}"

    blocks: list[str] = []
    for segment in sorted(data["segments"], key=lambda s: s["start_ms"]):
        text = (segment.get(field) or "").strip()
        if not text:
            continue
        blocks.append(
            f"{len(blocks) + 1}\n"
            f"{stamp(segment['start_ms'])} --> {stamp(segment['end_ms'])}\n{text}\n"
        )
    return "\n".join(blocks)
