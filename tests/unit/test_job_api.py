"""Job API behaviour with a fake pipeline (no GPU, no network)."""

import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient

from tool_translate.api.app import create_app
from tool_translate.api.jobs import JobRunner, JobStore, srt_from_translation
from tool_translate.api.pipeline import AsrOutcome, TranslationOutcome
from tool_translate.api.settings import ApiSettings

KEY = "test-key-0123456789"
HEADERS = {"X-API-Key": KEY}


class FakePipeline:
    def __init__(self) -> None:
        self.router_up = True
        self.calls: list[str] = []
        self.dub_gate = threading.Event()
        self.dub_gate.set()

    def run_asr(self, video: Path, output_root: Path, stream: Any, cancel: Any, progress: Any):
        self.calls.append("asr")
        folder = output_root / "asr-job"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "result.json").write_text("{}", "utf-8")
        progress({"event": "progress", "done": 1, "total": 1})
        return AsrOutcome(folder, 2, 3000, "needs_review")

    def run_translation(self, asr_dir: Path, target: Path, cancel: Any, progress: Any):
        self.calls.append("translate")
        target.parent.mkdir(parents=True, exist_ok=True)
        segments = [
            {
                "start_ms": 1500,
                "end_ms": 2800,
                "original_text": "再见",
                "translated_text": "Tạm biệt",
            },
            {"start_ms": 0, "end_ms": 1200, "original_text": "你好", "translated_text": "Xin chào"},
        ]
        target.write_text(json.dumps({"segments": segments}, ensure_ascii=False), "utf-8")
        return TranslationOutcome(target, "fake-model", 4, 16)

    def replace_translation(self, asr_dir: Path, target: Path, payload: str):
        raise NotImplementedError

    def run_dubbing(self, video, translation_json, output_root, og, vg, cancel, progress):
        self.calls.append("dub")
        self.dub_gate.wait(5)
        folder = output_root / "out-job"
        folder.mkdir(parents=True, exist_ok=True)
        for name in ("dubbed_video.mp4", "vietnamese_audio.wav", "mixed_audio.wav"):
            (folder / name).write_bytes(b"data")
        (folder / "manifest.json").write_text("{}", "utf-8")
        return folder

    def router_reachable(self) -> tuple[bool, str]:
        return (True, "ok") if self.router_up else (False, "ROUTER_UNAVAILABLE")


class JobApiTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        self.settings = ApiSettings(
            root=root,
            api_key=KEY,
            host="127.0.0.1",
            port=8765,
            inbox=(root / "inbox"),
            jobs_dir=(root / "jobs"),
            callback_prefix="http://localhost:5678/webhook/",
            max_upload_bytes=1024 * 1024,
        )
        self.settings.inbox.mkdir()
        self.settings.jobs_dir.mkdir()
        self.pipeline = FakePipeline()
        self.client = TestClient(create_app(self.settings, self.pipeline))  # type: ignore[arg-type]
        self.client.__enter__()

    def tearDown(self) -> None:
        self.client.__exit__(None, None, None)
        self.temp.cleanup()

    def upload(self, content: bytes = b"video-1", **form: str) -> dict[str, Any]:
        response = self.client.post(
            "/jobs/upload",
            headers=HEADERS,
            files={"file": ("clip.mp4", content, "video/mp4")},
            data=form,
        )
        self.assertIn(response.status_code, {200, 202}, response.text)
        return response.json()

    def wait(self, job_id: str, statuses: set[str]) -> dict[str, Any]:
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            job = self.client.get(f"/jobs/{job_id}", headers=HEADERS).json()
            if job["status"] in statuses:
                return job
            time.sleep(0.02)
        self.fail(f"job không tới {statuses}")

    def test_requires_api_key(self) -> None:
        self.assertEqual(self.client.get("/jobs").status_code, 401)
        self.assertEqual(self.client.get("/jobs", headers={"X-API-Key": "wrong"}).status_code, 401)
        self.assertEqual(self.client.get("/health/live").status_code, 200)

    def test_full_run_exposes_files_and_metrics_without_paths(self) -> None:
        job = self.wait(self.upload()["job"]["id"], {"succeeded"})
        self.assertEqual(self.pipeline.calls, ["asr", "translate", "dub"])
        self.assertIn("dubbed_video.mp4", job["files"])
        self.assertEqual(job["metrics"]["segments"], 2)
        self.assertEqual(set(job["metrics"]["stage_seconds"]), {"asr", "translate", "dub"})
        self.assertNotIn("path", job["source"])
        self.assertNotIn(self.temp.name, json.dumps(job))
        video = self.client.get(f"/jobs/{job['id']}/files/dubbed_video.mp4", headers=HEADERS)
        self.assertEqual(video.content, b"data")
        srt = self.client.get(f"/jobs/{job['id']}/files/subtitle_vi.srt", headers=HEADERS).text
        self.assertTrue(srt.startswith("1\n00:00:00,000 --> 00:00:01,200\nXin chào"))
        events = self.client.get(f"/jobs/{job['id']}/events", headers=HEADERS).json()["events"]
        self.assertEqual(events[-1]["event"], "succeeded")

    def test_same_video_is_not_queued_twice(self) -> None:
        first = self.upload(b"same")
        second = self.upload(b"same")
        self.assertTrue(second["duplicate"])
        self.assertEqual(first["job"]["id"], second["job"]["id"])
        folders = [p for p in self.settings.jobs_dir.iterdir() if p.is_dir()]
        self.assertEqual(len(folders), 1)  # the duplicate upload was deleted
        self.wait(first["job"]["id"], {"succeeded"})

    def test_router_down_fails_retryable_then_retry_resumes_after_asr(self) -> None:
        self.pipeline.router_up = False
        job = self.wait(self.upload()["job"]["id"], {"failed"})
        self.assertEqual(job["error"]["code"], "ROUTER_UNAVAILABLE")
        self.assertTrue(job["error"]["retryable"])
        self.assertEqual(job["error"]["stage"], "translate")
        self.pipeline.router_up = True
        response = self.client.post(f"/jobs/{job['id']}/retry", headers=HEADERS)
        self.assertEqual(response.status_code, 200, response.text)
        job = self.wait(job["id"], {"succeeded"})
        self.assertEqual(self.pipeline.calls, ["asr", "translate", "dub"])  # ASR not repeated
        self.assertEqual(job["attempts"], 2)

    def test_pause_for_review_then_approve(self) -> None:
        job = self.upload(pause_after_translation="true")["job"]
        job = self.wait(job["id"], {"awaiting_review"})
        self.assertNotIn("dub", self.pipeline.calls)
        self.assertIn("translation.json", job["files"])
        self.client.post(f"/jobs/{job['id']}/approve", headers=HEADERS).raise_for_status()
        self.wait(job["id"], {"succeeded"})
        self.assertEqual(self.pipeline.calls.count("dub"), 1)

    def test_cancel_running_job(self) -> None:
        self.pipeline.dub_gate.clear()
        job = self.upload()["job"]
        deadline = time.monotonic() + 5
        while "dub" not in self.pipeline.calls and time.monotonic() < deadline:
            time.sleep(0.02)
        self.client.post(f"/jobs/{job['id']}/cancel", headers=HEADERS).raise_for_status()
        self.pipeline.dub_gate.set()
        # The fake ignores the event, so the stage finishes; a real stage raises *_CANCELLED.
        self.wait(job["id"], {"succeeded", "cancelled"})

    def test_rejects_untrusted_callback_and_inbox_escape(self) -> None:
        response = self.client.post(
            "/jobs/upload",
            headers=HEADERS,
            files={"file": ("clip.mp4", b"x", "video/mp4")},
            data={"callback_url": "http://evil.example/hook"},
        )
        self.assertEqual(response.status_code, 400)
        outside = Path(self.temp.name) / "secret.mp4"
        outside.write_bytes(b"x")
        response = self.client.post("/jobs", headers=HEADERS, json={"video": "../secret.mp4"})
        self.assertEqual(response.status_code, 404)
        response = self.client.post(
            "/jobs/upload", headers=HEADERS, files={"file": ("a.exe", b"x", "video/mp4")}
        )
        self.assertEqual(response.status_code, 415)

    def test_inbox_submission(self) -> None:
        (self.settings.inbox / "a.mp4").write_bytes(b"inbox-video")
        response = self.client.post("/jobs", headers=HEADERS, json={"video": "a.mp4"})
        self.assertEqual(response.status_code, 202, response.text)
        self.wait(response.json()["job"]["id"], {"succeeded"})


class RecoveryTest(unittest.TestCase):
    def test_running_job_becomes_interrupted_after_restart(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            store = JobStore(Path(temp))
            store.save(
                {
                    "id": "00000000-0000-0000-0000-000000000001",
                    "status": "running",
                    "stage": "dub",
                    "created_at": "2026-12-09T00:00:00+00:00",
                    "source": {"path": "x"},
                    "options": {},
                    "artifacts": {},
                    "metrics": {},
                    "attempts": 1,
                }
            )
            runner = JobRunner(JobStore(Path(temp)), FakePipeline())  # type: ignore[arg-type]
            runner.start()
            job = runner.store.get("00000000-0000-0000-0000-000000000001")
            runner.stop()
            assert job is not None
            self.assertEqual(job["status"], "failed")
            self.assertEqual(job["error"]["code"], "INTERRUPTED")
            self.assertTrue(job["error"]["retryable"])


class SrtTest(unittest.TestCase):
    def test_hours_and_skips_empty_text(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "t.json"
            segments = [
                {"start_ms": 3_723_004, "end_ms": 3_724_000, "translated_text": "A"},
                {"start_ms": 10, "end_ms": 20, "translated_text": " "},
            ]
            path.write_text(json.dumps({"segments": segments}), "utf-8")
            self.assertEqual(
                srt_from_translation(path, "vi"), "1\n01:02:03,004 --> 01:02:04,000\nA\n"
            )


if __name__ == "__main__":
    unittest.main()
