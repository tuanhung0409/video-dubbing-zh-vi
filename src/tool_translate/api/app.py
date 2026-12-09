"""FastAPI routes. Every route except /health/live needs the X-API-Key header."""

import hashlib
import hmac
import json
import shutil
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
from pydantic import BaseModel, Field

from tool_translate.api.health import readiness
from tool_translate.api.jobs import JobRunner, JobStore, now, public_job, srt_from_translation
from tool_translate.api.pipeline import Pipeline
from tool_translate.api.settings import VIDEO_SUFFIXES, ApiSettings
from tool_translate.infrastructure.secrets import redact

OUTPUT_FILES = {"dubbed_video.mp4", "vietnamese_audio.wav", "mixed_audio.wav", "manifest.json"}
MEDIA_TYPES = {
    ".mp4": "video/mp4",
    ".wav": "audio/wav",
    ".json": "application/json",
    ".srt": "application/x-subrip",
}


class JobOptions(BaseModel):
    audio_stream: int | None = Field(default=None, ge=0, le=64)
    pause_after_translation: bool = False
    original_gain_db: float | None = Field(default=None, ge=-60, le=12)
    vietnamese_gain_db: float | None = Field(default=None, ge=-60, le=12)
    callback_url: str | None = Field(default=None, max_length=500)
    dedupe: bool = True


class InboxJobRequest(JobOptions):
    video: str = Field(min_length=1, max_length=255, description="Tên file trong thư mục inbox")


class RetryRequest(BaseModel):
    from_stage: Literal["asr", "translate", "dub"] | None = None


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as file:
        while block := file.read(1024 * 1024):
            digest.update(block)
    return digest.hexdigest()


def create_app(settings: ApiSettings, pipeline: Pipeline | None = None) -> FastAPI:
    pipeline = pipeline or Pipeline(settings.root)
    store = JobStore(settings.jobs_dir)
    runner = JobRunner(store, pipeline)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        runner.start()
        yield
        runner.stop()

    app = FastAPI(
        title="tool_translate Job API",
        version="0.1.0",
        description="Hàng đợi lồng tiếng video Trung → Việt: ASR → dịch → TTS → video.",
        lifespan=lifespan,
    )
    app.state.runner = runner
    app.state.store = store

    def authorize(x_api_key: Annotated[str | None, Header()] = None) -> None:
        if x_api_key is None or not hmac.compare_digest(
            x_api_key.encode(), settings.api_key.encode()
        ):
            raise HTTPException(401, "Thiếu hoặc sai X-API-Key")

    Auth = Depends(authorize)

    def load(job_id: str) -> dict[str, Any]:
        try:
            uuid.UUID(job_id)
        except ValueError:
            raise HTTPException(404, "Không có job này") from None
        job = store.get(job_id)
        if job is None:
            raise HTTPException(404, "Không có job này")
        return job

    def check_callback(url: str | None) -> None:
        if url is None:
            return
        if settings.callback_prefix is None or not url.startswith(settings.callback_prefix):
            raise HTTPException(
                400, "callback_url phải bắt đầu bằng JOB_API_CALLBACK_PREFIX đã cấu hình"
            )

    def enqueue(
        options: JobOptions, name: str, path: Path, size: int, sha256: str, job_id: str
    ) -> JSONResponse:
        if options.dedupe:
            existing = store.find_active_by_fingerprint(sha256)
            if existing is not None:
                return JSONResponse({"duplicate": True, "job": public_job(existing)}, 200)
        job = {
            "id": job_id,
            "status": "queued",
            "stage": None,
            "progress": None,
            "created_at": now(),
            "started_at": None,
            "finished_at": None,
            "source": {"name": name, "path": str(path), "size_bytes": size, "sha256": sha256},
            "options": options.model_dump(exclude={"dedupe"}),
            "artifacts": {},
            "metrics": {},
            "error": None,
            "attempts": 1,
            "review_approved": False,
        }
        runner.submit(job)
        return JSONResponse({"duplicate": False, "job": public_job(job)}, 202)

    # ---- health ----------------------------------------------------------------------

    @app.get("/health/live")
    def live() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/health", dependencies=[Auth])
    def health() -> JSONResponse:
        report = readiness(settings.root, settings.jobs_dir, runner, pipeline)
        return JSONResponse(report, 200 if report["status"] == "ok" else 503)

    # ---- create ----------------------------------------------------------------------

    @app.post("/jobs", dependencies=[Auth], status_code=202)
    def create_from_inbox(body: InboxJobRequest) -> JSONResponse:
        check_callback(body.callback_url)
        candidate = (settings.inbox / body.video).resolve()
        if not candidate.is_relative_to(settings.inbox) or not candidate.is_file():
            raise HTTPException(404, "Không thấy file trong inbox")
        if candidate.suffix.lower() not in VIDEO_SUFFIXES:
            raise HTTPException(415, "Chỉ nhận " + ", ".join(sorted(VIDEO_SUFFIXES)))
        return enqueue(
            body,
            candidate.name,
            candidate,
            candidate.stat().st_size,
            _sha256(candidate),
            str(uuid.uuid4()),
        )

    @app.post("/jobs/upload", dependencies=[Auth], status_code=202)
    def create_from_upload(
        file: Annotated[UploadFile, File()],
        audio_stream: Annotated[int | None, Form()] = None,
        pause_after_translation: Annotated[bool, Form()] = False,
        original_gain_db: Annotated[float | None, Form()] = None,
        vietnamese_gain_db: Annotated[float | None, Form()] = None,
        callback_url: Annotated[str | None, Form()] = None,
        dedupe: Annotated[bool, Form()] = True,
    ) -> JSONResponse:
        options = JobOptions(
            audio_stream=audio_stream,
            pause_after_translation=pause_after_translation,
            original_gain_db=original_gain_db,
            vietnamese_gain_db=vietnamese_gain_db,
            callback_url=callback_url or None,
            dedupe=dedupe,
        )
        check_callback(options.callback_url)
        name = Path(file.filename or "video.mp4").name
        suffix = Path(name).suffix.lower()
        if suffix not in VIDEO_SUFFIXES:
            raise HTTPException(415, "Chỉ nhận " + ", ".join(sorted(VIDEO_SUFFIXES)))
        job_id = str(uuid.uuid4())
        folder = settings.jobs_dir / job_id
        folder.mkdir(parents=True)
        target = folder / ("source" + suffix)
        digest, size = hashlib.sha256(), 0
        try:
            with target.open("xb") as output:
                while block := file.file.read(1024 * 1024):
                    size += len(block)
                    if size > settings.max_upload_bytes:
                        raise HTTPException(413, "File vượt JOB_API_MAX_UPLOAD_MB")
                    digest.update(block)
                    output.write(block)
            if size == 0:
                raise HTTPException(400, "File rỗng")
            response = enqueue(options, name, target, size, digest.hexdigest(), job_id)
        except BaseException:
            shutil.rmtree(folder, ignore_errors=True)
            raise
        if json.loads(response.body)["duplicate"]:
            shutil.rmtree(folder, ignore_errors=True)
        return response

    # ---- read ------------------------------------------------------------------------

    @app.get("/jobs", dependencies=[Auth])
    def list_jobs(
        status: Annotated[
            Literal["queued", "running", "awaiting_review", "succeeded", "failed", "cancelled"]
            | None,
            Query(),
        ] = None,
        limit: Annotated[int, Query(ge=1, le=500)] = 50,
    ) -> dict[str, Any]:
        return {"jobs": [public_job(j) for j in store.list(status, limit)]}

    @app.get("/jobs/{job_id}", dependencies=[Auth])
    def get_job(job_id: str) -> dict[str, Any]:
        return public_job(load(job_id))

    @app.get("/jobs/{job_id}/events", dependencies=[Auth])
    def job_events(job_id: str, tail: Annotated[int, Query(ge=1, le=1000)] = 100) -> Any:
        load(job_id)
        path = store.job_dir(job_id) / "events.jsonl"
        lines = path.read_text("utf-8").splitlines()[-tail:] if path.is_file() else []
        return {"events": [json.loads(line) for line in lines]}

    @app.get("/jobs/{job_id}/files/{name}", dependencies=[Auth])
    def job_file(job_id: str, name: str) -> Any:
        job = load(job_id)
        artifacts = job["artifacts"]
        if name in public_job(job)["files"]:
            if name == "asr.json":
                return FileResponse(
                    Path(artifacts["asr_dir"]) / "result.json", media_type=MEDIA_TYPES[".json"]
                )
            if name == "translation.json":
                return FileResponse(artifacts["translation_json"], media_type=MEDIA_TYPES[".json"])
            if name in {"subtitle_vi.srt", "subtitle_zh.srt"}:
                text = srt_from_translation(Path(artifacts["translation_json"]), name[9:11])
                return PlainTextResponse(
                    text,
                    media_type=MEDIA_TYPES[".srt"],
                    headers={"Content-Disposition": f'attachment; filename="{name}"'},
                )
            if name in OUTPUT_FILES:
                path = Path(artifacts["output_dir"]) / name
                return FileResponse(path, media_type=MEDIA_TYPES[path.suffix], filename=name)
        raise HTTPException(404, "File chưa có hoặc không được phép tải")

    # ---- control ---------------------------------------------------------------------

    @app.post("/jobs/{job_id}/cancel", dependencies=[Auth])
    def cancel_job(job_id: str) -> dict[str, Any]:
        job = load(job_id)
        if job["status"] in {"succeeded", "failed", "cancelled"}:
            raise HTTPException(409, f"Job đã kết thúc ({job['status']})")
        return public_job(runner.cancel(job_id))

    @app.post("/jobs/{job_id}/retry", dependencies=[Auth])
    def retry_job(job_id: str, body: RetryRequest | None = None) -> dict[str, Any]:
        job = load(job_id)
        from_stage = body.from_stage if body else None
        allowed = job["status"] in {"failed", "cancelled"} or (
            job["status"] == "succeeded" and from_stage is not None
        )
        if not allowed:
            raise HTTPException(409, f"Không retry được job đang {job['status']}")
        if not Path(job["source"]["path"]).is_file():
            raise HTTPException(409, "File video nguồn không còn; tạo job mới")
        return public_job(runner.retry(job_id, from_stage))

    @app.put("/jobs/{job_id}/translation", dependencies=[Auth])
    async def replace_translation(job_id: str, request: Request) -> dict[str, Any]:
        job = load(job_id)
        if job["status"] != "awaiting_review":
            raise HTTPException(409, "Chỉ sửa bản dịch khi job đang awaiting_review")
        payload = await request.body()
        if len(payload) > 10 * 1024 * 1024:
            raise HTTPException(413, "Bản dịch quá lớn")
        from tool_translate.infrastructure.asr_protocol import AsrError
        from tool_translate.infrastructure.router_config import TranslationError

        try:
            outcome = pipeline.replace_translation(
                Path(job["artifacts"]["asr_dir"]),
                Path(job["artifacts"]["translation_json"]),
                payload.decode("utf-8"),
            )
        except UnicodeDecodeError:
            raise HTTPException(400, "Body phải là UTF-8 JSON") from None
        except (TranslationError, AsrError) as error:
            raise HTTPException(422, redact(str(error))) from None
        metrics = {
            **job["metrics"],
            "characters_vi": outcome.characters_vi,
            "translation_edited": True,
        }
        return public_job(store.update(job_id, metrics=metrics))

    @app.post("/jobs/{job_id}/approve", dependencies=[Auth])
    def approve_job(job_id: str) -> dict[str, Any]:
        job = load(job_id)
        if job["status"] != "awaiting_review":
            raise HTTPException(409, "Job không ở trạng thái awaiting_review")
        return public_job(runner.approve(job_id))

    return app
