"""Fault tests of export using explicit synthetic contracts, not inference evidence."""

import json
import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from tool_translate.application.asr_export import save_asr_json
from tool_translate.application.asr_service import ImmutableAsrResult, build_snapshot
from tool_translate.domain.serialization import parse_document, serialize_document
from tool_translate.infrastructure.asr_adapter import REVISIONS, digest
from tool_translate.infrastructure.asr_protocol import AsrError


class ExportTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=Path.cwd() / "work")
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.input = self.base / "input"
        self.output = self.base / "Kết quả có space"
        self.output.mkdir()
        self.job = str(uuid4())
        raw = self.input / "raw" / self.job / "chunk-000.json"
        raw.parent.mkdir(parents=True)
        raw.write_text(json.dumps({"synthetic_contract": True, "text": "我没有钱。"}), "utf-8")
        relative = raw.relative_to(self.input).as_posix()
        response = dict(
            job_id=self.job,
            revision=4,
            source_hash="a" * 64,
            model_revisions=REVISIONS,
            rawfiles=[dict(path=relative, checksum=digest(raw))],
            regions=[
                dict(
                    start_ms=0,
                    end_ms=999,
                    text="我没有钱。 Tôi không có tiền.",
                    raw_text="<|zh|>我没有钱。",
                    warnings=["VAD_REGION_NOT_SENTENCE"],
                    raw_path=relative,
                )
            ],
        )
        self.result = ImmutableAsrResult(
            self.input, serialize_document(build_snapshot(response, self.job, 4, "a" * 64, 1, 1000))
        )
        self.target = self.output / "kết quả.json"
        self.target.write_text("old JSON", "utf-8")
        self.raw = raw

    def test_exact_utf8_payload_and_valid_refs_repeat_save(self):
        save_asr_json(self.result, self.target)
        self.assertEqual(self.target.read_text("utf-8"), self.result.payload)
        self.assertEqual(
            parse_document("asr_snapshot", self.target.read_text("utf-8")), self.result.document()
        )
        for artifact in self.result.document().artifacts:
            self.assertEqual(digest(self.target.parent / artifact.relative_path), artifact.checksum)
        save_asr_json(self.result, self.target)
        self.assertFalse(list(self.output.glob("*.partial")))
        self.assertFalse(list((self.output / "raw").glob("*.partial")))

    def test_cancel_preserves_old(self):
        cancel = threading.Event()
        cancel.set()
        with self.assertRaises(AsrError) as caught:
            save_asr_json(self.result, self.target, cancel)
        self.assertEqual(caught.exception.code, "EXPORT_CANCELLED")
        self.assertEqual(self.target.read_text("utf-8"), "old JSON")

    def test_failed_commit_preserves_old_and_complete_raw(self):
        with patch("tool_translate.application.asr_export.os.replace", side_effect=OSError("disk")):
            with self.assertRaises(AsrError) as caught:
                save_asr_json(self.result, self.target)
        self.assertEqual(caught.exception.code, "EXPORT_WRITE")
        self.assertEqual(self.target.read_text("utf-8"), "old JSON")
        self.assertFalse(list(self.output.glob("*.partial")))
        # A complete unreferenced immutable raw folder is reusable on retry.
        save_asr_json(self.result, self.target)

    def test_bad_raw_missing_or_corrupt_never_exports(self):
        for payload in (b"corrupt", None):
            if payload is None:
                self.raw.unlink()
            else:
                self.raw.write_bytes(payload)
            with self.assertRaises(AsrError) as caught:
                save_asr_json(self.result, self.target)
            self.assertEqual(caught.exception.code, "EXPORT_ARTIFACT")
            self.assertEqual(self.target.read_text("utf-8"), "old JSON")

    def test_collision_preserves_old_raw_and_json(self):
        save_asr_json(self.result, self.target)
        exported = self.output / self.raw.relative_to(self.input)
        exported.write_text("old raw", "utf-8")
        old = self.target.read_bytes()
        with self.assertRaises(AsrError):
            save_asr_json(self.result, self.target)
        self.assertEqual(self.target.read_bytes(), old)
        self.assertEqual(exported.read_text("utf-8"), "old raw")

    def test_secret_rejected(self):
        with patch.dict(os.environ, {"GEMINI_API_KEY": "我没有钱。"}):
            with self.assertRaises(Exception):
                save_asr_json(self.result, self.target)
        self.assertEqual(self.target.read_text("utf-8"), "old JSON")

    def test_invalid_target(self):
        with self.assertRaises(AsrError) as caught:
            save_asr_json(self.result, self.output / "video.mp4")
        self.assertEqual(caught.exception.code, "EXPORT_PATH")

    def test_cannot_overwrite_immutable_source_artifact(self):
        before = self.raw.read_bytes()
        with self.assertRaises(AsrError) as caught:
            save_asr_json(self.result, self.raw)
        self.assertEqual(caught.exception.code, "EXPORT_PATH")
        self.assertEqual(self.raw.read_bytes(), before)

    def test_cannot_overwrite_exported_raw_artifact(self):
        save_asr_json(self.result, self.target)
        exported = self.output / self.raw.relative_to(self.input)
        before = exported.read_bytes()
        with self.assertRaises(AsrError) as caught:
            save_asr_json(self.result, exported)
        self.assertEqual(caught.exception.code, "EXPORT_PATH")
        self.assertEqual(exported.read_bytes(), before)
