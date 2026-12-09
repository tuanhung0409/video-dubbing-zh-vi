import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from uuid import uuid4

from tool_translate.application.asr_service import ImmutableAsrResult, build_snapshot, single_job
from tool_translate.domain.serialization import SchemaError, parse_document, serialize_document
from tool_translate.infrastructure.asr_adapter import REVISIONS, plain_text
from tool_translate.infrastructure.asr_protocol import AsrError, decode_event


class AsrTests(unittest.TestCase):
    def setUp(self):
        self.job = str(uuid4())
        self.sha = "a" * 64
        self.raw = dict(
            job_id=self.job,
            revision=0,
            source_hash=self.sha,
            model_revisions=REVISIONS,
            rawfiles=[dict(path="raw/chunk-000.json", checksum="b" * 64)],
            regions=[
                dict(
                    start_ms=60000,
                    end_ms=60600,
                    text="我没有十元。 Tôi không có 10 đồng.",
                    raw_text="<|zh|>我没有十元。",
                    warnings=["VAD_REGION_NOT_SENTENCE"],
                    raw_path="raw/chunk-000.json",
                )
            ],
        )

    def snapshot(self):
        return build_snapshot(self.raw, self.job, 0, self.sha, 1, 90000)

    def test_roundtrip_immutable_and_stable(self):
        a = self.snapshot()
        b = self.snapshot()
        self.assertEqual(a.segments[0].id, b.segments[0].id)
        result = ImmutableAsrResult(Path("."), serialize_document(a))
        result.document().segments.clear()
        self.assertEqual(len(result.document().segments), 1)
        self.assertEqual(parse_document("asr_snapshot", result.payload), a)
        self.assertIsNone(a.segments[0].translated_text)
        self.assertEqual(a.input_revision, 0)

    def test_tags(self):
        self.assertEqual(
            plain_text("<|zh|><|NEUTRAL|>你好。🙂<|Speech|>"),
            ("你好。🙂", ["<|zh|>", "<|NEUTRAL|>", "<|Speech|>"]),
        )

    def test_invalid(self):
        a = self.snapshot().model_dump(mode="json")
        for key, value in (("schema_version", 2), ("status", "no_speech")):
            data = {**a, key: value}
            with self.assertRaises(SchemaError):
                parse_document("asr_snapshot", json.dumps(data))
        for start, end in ((-1, 600), (700, 600), (60000, 90001)):
            data = json.loads(json.dumps(a))
            data["segments"][0].update(start_ms=start, end_ms=end, original_duration_ms=end - start)
            with self.assertRaises(SchemaError):
                parse_document("asr_snapshot", json.dumps(data))
        for relative in ("D:/private/raw.json", "../raw.json"):
            data = json.loads(json.dumps(a))
            data["artifacts"][0]["relative_path"] = relative
            with self.assertRaises(SchemaError):
                parse_document("asr_snapshot", json.dumps(data))

    def test_partial_and_false_sample_metadata_rejected(self):
        data = self.snapshot().model_dump(mode="json")
        data["normalized_sample_count"] = 16000
        with self.assertRaises(SchemaError) as caught:
            parse_document("asr_snapshot", json.dumps(data))
        self.assertEqual(caught.exception.issues[0].code, "ASR_SAMPLE_DURATION")
        data.pop("normalized_sample_count")
        for state in ("pending", "failed", "stale"):
            data["segments"][0]["status"] = state
            with self.assertRaises(SchemaError) as caught:
                parse_document("asr_snapshot", json.dumps(data))
            self.assertEqual(caught.exception.issues[0].code, "ASR_NOT_READY")

    def test_repeat_not_dedup(self):
        self.raw["regions"].append({**self.raw["regions"][0], "start_ms": 61000, "end_ms": 61600})
        doc = self.snapshot()
        self.assertEqual(len(doc.segments), 2)
        self.assertNotEqual(doc.segments[0].id, doc.segments[1].id)

    def test_silence(self):
        self.raw["regions"] = []
        doc = self.snapshot()
        self.assertEqual(doc.status, "no_speech")
        self.assertEqual(doc.warnings, ["NO_SPEECH"])

    def test_overlap_and_missing_ref(self):
        self.raw["regions"].append({**self.raw["regions"][0], "start_ms": 60500, "end_ms": 61000})
        with self.assertRaises(ValueError):
            self.snapshot()
        self.raw["regions"] = self.raw["regions"][:1]
        self.raw["regions"][0]["raw_path"] = "raw/missing.json"
        with self.assertRaises(KeyError):
            self.snapshot()

    def test_stale(self):
        self.raw["revision"] = 1
        with self.assertRaises(AsrError):
            self.snapshot()

    def test_protocol(self):
        e = dict(
            version=1,
            stage="asr",
            job_id=self.job,
            revision=0,
            source_hash=self.sha,
            event="progress",
            done=1,
            total=2,
            code=None,
        )
        decode_event(json.dumps(e).encode(), self.job, 0, self.sha)
        for line in (
            b"bad",
            b"{}",
            "{}" * 40000,
            json.dumps({**e, "revision": 1}),
            json.dumps({**e, "done": True}),
        ):
            with self.assertRaises(AsrError):
                decode_event(
                    line if isinstance(line, bytes) else line.encode(), self.job, 0, self.sha
                )

    def test_core_isolation(self):
        result = subprocess.run(
            [
                sys.executable,
                "-c",
                (
                    "import sys; from tool_translate.application.asr_service import AsrService;"
                    "assert not any(k.split('.')[0] in ('PySide6','torch','funasr','numpy')"
                    " for k in sys.modules)"
                ),
            ],
            capture_output=True,
        )
        self.assertEqual(result.returncode, 0)

    def test_single_job(self):
        with (
            tempfile.TemporaryDirectory(dir=Path.cwd() / "work") as directory,
            single_job(Path(directory)),
        ):
            with self.assertRaises(AsrError):
                with single_job(Path(directory)):
                    pass


if __name__ == "__main__":
    unittest.main()
