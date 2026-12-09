"""Translation contract, local HTTP transport and atomic export regression."""

import json
import os
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from tool_translate.application.asr_service import ImmutableAsrResult, build_snapshot
from tool_translate.application.translation_service import (
    TranslationService,
    parse_translations,
    save_translation_json,
)
from tool_translate.domain.serialization import parse_document, serialize_document
from tool_translate.infrastructure.asr_adapter import REVISIONS, digest
from tool_translate.infrastructure.router_client import RouterClient
from tool_translate.infrastructure.router_config import (
    RouterSettings,
    TranslationError,
    read_router_settings,
)
from tool_translate.infrastructure.secrets import Credential, redact


def source_fixture(base):
    job = str(uuid4())
    relative = f"raw/{job}/chunk-000.json"
    raw = base / relative
    raw.parent.mkdir(parents=True)
    raw.write_text('{"text":"我没有钱。你好吗？"}', "utf-8")
    response = dict(
        job_id=job,
        revision=0,
        source_hash="a" * 64,
        model_revisions=REVISIONS,
        rawfiles=[dict(path=relative, checksum=digest(raw))],
        regions=[
            dict(
                start_ms=i * 1000,
                end_ms=i * 1000 + 900,
                text=text,
                raw_text=text,
                warnings=["VAD_REGION_NOT_SENTENCE"],
                raw_path=relative,
            )
            for i, text in enumerate(["我没有钱。", "你好吗？"])
        ],
    )
    return ImmutableAsrResult(
        base, serialize_document(build_snapshot(response, job, 0, "a" * 64, 1, 2000))
    )


class TranslationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.source = source_fixture(self.root / "input")
        self.settings = RouterSettings(
            "http://127.0.0.1:20128/v1",
            "test/model",
            Credential("test-credential"),
            timeout=2,
            batch_size=1,
        )
        self.patcher = patch(
            "tool_translate.application.translation_service.read_router_settings",
            return_value=self.settings,
        )
        self.patcher.start()
        self.addCleanup(self.patcher.stop)
        self.calls = []

    def response(self, body):
        request = json.loads(body)
        self.calls.append(request)
        batch = json.loads(request["messages"][1]["content"])["segments"]
        content = json.dumps(
            {
                "translations": [
                    {"id": s["id"], "translated_text": "Tôi không có tiền."}
                    for s in reversed(batch)
                ]
            },
            ensure_ascii=False,
        )
        return (
            200,
            None,
            json.dumps(
                {"choices": [{"finish_reason": "stop", "message": {"content": content}}]}
            ).encode(),
        )

    def translate(self):
        with patch.object(RouterClient, "_request", side_effect=self.response):
            return TranslationService(self.root).run(self.source, threading.Event())

    def test_context_coverage_timeline_and_source_immutable(self):
        original = self.source.payload
        events = []
        with patch.object(RouterClient, "_request", side_effect=self.response):
            result = TranslationService(self.root).run(
                self.source, threading.Event(), events.append
            )
        self.assertEqual(self.source.payload, original)
        self.assertEqual([e["done"] for e in events], [1, 2])
        self.assertEqual(result.document().source_asr, self.source.document())
        self.assertTrue(json.loads(self.calls[0]["messages"][1]["content"])["context_after"])
        self.assertTrue(json.loads(self.calls[1]["messages"][1]["content"])["context_before"])
        for a, b in zip(self.source.document().segments, result.document().segments):
            self.assertEqual((a.id, a.start_ms, a.end_ms), (b.id, b.start_ms, b.end_ms))
            self.assertEqual(b.translation_origin, "ai")

    def test_invalid_response_ids_empty_duplicate_fields_rejected(self):
        for value in [
            '{"translations":[]}',
            '{"translations":[{"id":"wrong","translated_text":"Xin chào"}]}',
            '{"translations":[{"id":"x","translated_text":" "}]}',
            '{"translations":[],"translations":[]}',
            '{"translations":[{"id":"x","translated_text":"A"},{"id":"x","translated_text":"B"}]}',
        ]:
            with self.subTest(value=value), self.assertRaises(TranslationError):
                parse_translations(value, ["x"])
        self.assertEqual(
            parse_translations(
                '```json\n{"translations":[{"id":"x","translated_text":"Chào"}]}\n```', ["x"]
            ),
            {"x": "Chào"},
        )

    def test_export_roundtrip_raw_and_old_file_on_failure(self):
        result = self.translate()
        output = self.root / "output"
        output.mkdir()
        target = output / "Việt.json"
        save_translation_json(result, target, threading.Event())
        self.assertEqual(
            parse_document("translation_snapshot", target.read_text("utf-8")), result.document()
        )
        for artifact in self.source.document().artifacts:
            self.assertEqual(digest(output / artifact.relative_path), artifact.checksum)
        target.write_text("old file", "utf-8")
        with patch("tool_translate.application.asr_export.os.replace", side_effect=OSError):
            with self.assertRaises(RuntimeError):
                save_translation_json(result, target, threading.Event())
        self.assertEqual(target.read_text("utf-8"), "old file")

    def test_schema_rejects_changed_timing(self):
        result = self.translate()
        data = json.loads(result.payload)
        data["segments"][0]["start_ms"] = 1
        data["segments"][0]["original_duration_ms"] -= 1
        with self.assertRaises(ValueError):
            parse_document("translation_snapshot", json.dumps(data))

    def test_cancellation_during_request_returns_promptly(self):
        cancel = threading.Event()
        release = threading.Event()
        self.addCleanup(release.set)
        timer = threading.Timer(0.1, cancel.set)
        timer.start()
        self.addCleanup(timer.cancel)
        started = time.monotonic()
        with patch.object(RouterClient, "_request", side_effect=lambda body: release.wait(2)):
            with self.assertRaises(TranslationError) as caught:
                TranslationService(self.root).run(self.source, cancel)
        self.assertEqual(caught.exception.code, "TRANSLATION_CANCELLED")
        self.assertLess(time.monotonic() - started, 0.8)

    def test_http_auth_not_retried_no_body_leak(self):
        for status in [401, 403, 404, 302]:
            with patch.object(
                RouterClient, "_request", return_value=(status, None, b"secret")
            ) as req:
                with self.assertRaises(TranslationError) as caught:
                    RouterClient(self.settings).complete([], threading.Event())
                self.assertNotIn("secret", str(caught.exception))
                self.assertEqual(req.call_count, 1)

    def test_retry_bounded_and_truncation_rejected(self):
        cancel = threading.Event()
        with patch.object(RouterClient, "_request", return_value=(429, "0", b"")) as req:
            with self.assertRaises(TranslationError):
                RouterClient(self.settings).complete([], cancel)
            self.assertEqual(req.call_count, 3)
        content = json.dumps(
            {"choices": [{"finish_reason": "length", "message": {"content": "partial"}}]}
        ).encode()
        with patch.object(RouterClient, "_request", return_value=(200, None, content)):
            with self.assertRaises(TranslationError):
                RouterClient(self.settings).complete([], cancel)

    def test_real_local_http_headers_path_and_json(self):
        received = []
        response = self.response

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                received.append((self.path, self.headers.get("Authorization")))
                body = self.rfile.read(int(self.headers["Content-Length"]))
                _, _, data = response(body)
                self.send_response(200)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            settings = RouterSettings(
                f"http://127.0.0.1:{server.server_port}/v1",
                "test/model",
                Credential("local-fake-key"),
                timeout=2,
            )
            with patch(
                "tool_translate.application.translation_service.read_router_settings",
                return_value=settings,
            ):
                result = TranslationService(self.root).run(self.source, threading.Event())
            self.assertEqual(len(result.document().segments), 2)
            self.assertEqual(received, [("/v1/chat/completions", "Bearer local-fake-key")])
        finally:
            server.shutdown()
            server.server_close()
            thread.join(2)

    def test_dotenv_reload_quotes_comments_shell_precedence_redaction(self):
        path = self.root / ".env"
        body = (
            'ROUTER_BASE_URL="http://localhost:20128/v1"\n'
            "ROUTER_MODEL=test/model # comment\nROUTER_API_KEY=custom-file-credential\n"
        )
        with patch.dict(os.environ, {}, clear=True):
            path.write_text(body, "utf-8")
            first = read_router_settings(self.root)
            self.assertEqual(first.key.reveal(), "custom-file-credential")
            self.assertEqual(redact("custom-file-credential"), "[REDACTED]")
            self.assertNotIn("ROUTER_API_KEY", os.environ)
            path.write_text(
                body.replace("custom-file-credential", "changed-file-credential"), "utf-8"
            )
            self.assertEqual(
                read_router_settings(self.root).key.reveal(), "changed-file-credential"
            )
            with patch.dict(os.environ, {"ROUTER_MODEL": "shell/model"}):
                self.assertEqual(read_router_settings(self.root).model, "shell/model")

    def test_invalid_missing_config_url_credentials_and_ranges(self):
        path = self.root / ".env"
        valid = "ROUTER_BASE_URL=https://router.example/v1\nROUTER_MODEL=m\nROUTER_API_KEY=fake\n"
        cases = [
            "",
            valid.replace("https://router.example", "http://router.example"),
            valid.replace("router.example", "user:password@router.example"),
            valid + "ROUTER_BATCH_SIZE=0\n",
            valid + "ROUTER_TIMEOUT_SECONDS=601\n",
            valid + "ROUTER_MODEL=duplicate\n",
        ]
        with patch.dict(os.environ, {}, clear=True):
            for body in cases:
                path.write_text(body, "utf-8")
                with self.assertRaises(TranslationError):
                    read_router_settings(self.root)

    def test_injected_secret_response_never_published(self):
        from tool_translate.infrastructure.secrets import register_secret

        register_secret("custom-sensitive-router-key")
        identity = self.source.document().segments[0].id
        malicious = json.dumps(
            {"translations": [{"id": identity, "translated_text": "custom-sensitive-router-key"}]}
        )
        with patch.object(RouterClient, "complete", return_value=malicious):
            with self.assertRaises(TranslationError):
                TranslationService(self.root).run(self.source, threading.Event())
