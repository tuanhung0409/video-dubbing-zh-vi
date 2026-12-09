"""Synthetic contract/unit/property tests, never model or media ground truth."""

import copy
import json
import unittest
from pathlib import Path

from hypothesis import given, settings
from hypothesis import strategies as st
from jsonschema import Draft202012Validator

from tool_translate.application.schema_review import inspect_schema_file
from tool_translate.domain.serialization import (
    MODELS,
    SchemaError,
    json_schema,
    parse_document,
    serialize_document,
)

ROOT = Path(__file__).resolve().parents[2]
EXAMPLES = ROOT / "docs/schema/examples"


def example(name: str) -> dict:
    return json.loads((EXAMPLES / "valid" / f"{name}.json").read_text(encoding="utf-8"))


class SchemaTests(unittest.TestCase):
    def assert_code(self, kind: str, data: object, code: str) -> None:
        with self.assertRaises(SchemaError) as raised:
            parse_document(kind, json.dumps(data, ensure_ascii=False))
        self.assertIn(code, [issue.code for issue in raised.exception.issues])

    def test_all_examples_runtime_roundtrip_and_structural_schema(self) -> None:
        manifest = json.loads((EXAMPLES / "manifest.json").read_text(encoding="utf-8"))
        for case in manifest["cases"]:
            payload = (ROOT / case["path"]).read_text(encoding="utf-8")
            with self.subTest(path=case["path"]):
                if case["expected"] == "VALID":
                    model = parse_document(case["kind"], payload)
                    self.assertEqual(json.loads(serialize_document(model)), json.loads(payload))
                    Draft202012Validator(json_schema(case["kind"])).validate(json.loads(payload))
                else:
                    self.assert_code(case["kind"], json.loads(payload), case["code"])

    def test_generated_schemas_match_models(self) -> None:
        for kind in MODELS:
            schema = json_schema(kind)
            Draft202012Validator.check_schema(schema)
            path = ROOT / "docs/schema/v1" / f"{kind}.schema.json"
            self.assertEqual(json.loads(path.read_text(encoding="utf-8")), schema)

    @settings(max_examples=250, derandomize=True, deadline=None)
    @given(start=st.integers(0, 100_000_000), length=st.integers(1, 1_000_000))
    def test_integer_interval_roundtrip(self, start: int, length: int) -> None:
        data = example("segment")
        data.update(start_ms=start, end_ms=start + length, original_duration_ms=length)
        model = parse_document("segment", json.dumps(data))
        restored = parse_document("segment", serialize_document(model)).model_dump()
        self.assertEqual((restored["start_ms"], restored["end_ms"]), (start, start + length))

    @settings(max_examples=150, derandomize=True, deadline=None)
    @given(start=st.integers(-100_000, -1))
    def test_negative_timestamps_rejected(self, start: int) -> None:
        data = example("segment")
        data["start_ms"] = start
        self.assert_code("segment", data, "SCHEMA_VALUE")

    @settings(max_examples=150, derandomize=True, deadline=None)
    @given(text=st.text(), end=st.integers(1, 100_000))
    def test_unicode_and_null_roundtrip(self, text: str, end: int) -> None:
        data = example("segment")
        data.update(
            start_ms=0, end_ms=end, original_duration_ms=end, original_text="中 Việt ấ 你好 " + text
        )
        result = json.loads(serialize_document(parse_document("segment", json.dumps(data))))
        self.assertEqual(result["original_text"], data["original_text"])
        self.assertIsNone(result["translated_text"])
        self.assertEqual(result["start_ms"], 0)

    @settings(max_examples=150, derandomize=True, deadline=None)
    @given(
        frames=st.integers(1, 5_000_000), rate=st.sampled_from([16000, 22050, 24000, 44100, 48000])
    )
    def test_audio_frames_and_fractional_duration_roundtrip(self, frames: int, rate: int) -> None:
        data = example("tts-raw")
        duration = frames * 1000 / rate
        data["audio"].update(sample_count=frames, sample_rate=rate, duration_ms=duration)
        data["raw_duration_ms"] = duration
        result = json.loads(serialize_document(parse_document("tts_raw", json.dumps(data))))
        self.assertEqual(result["audio"]["sample_count"], frames)
        self.assertEqual(result["raw_duration_ms"], duration)

    def test_wrong_interval_types_do_not_coerce(self) -> None:
        for value in (True, False, "12350", 12350.0, None):
            data = example("segment")
            data["start_ms"] = value
            self.assert_code("segment", data, "SCHEMA_VALUE")

    def test_version_missing_null_bool_float_future(self) -> None:
        for version in (None, True, 1.0, "1", 0, 2):
            data = example("project-asr")
            data["schema_version"] = version
            self.assert_code("project", data, "SCHEMA_VERSION")
        data = example("project-asr")
        del data["schema_version"]
        self.assert_code("project", data, "SCHEMA_VERSION")

    def test_null_required_fields_and_zero_are_distinct(self) -> None:
        job = example("job")
        parse_document("job", json.dumps(job))  # progress/attempts 0 are real values
        job["progress"] = None
        self.assert_code("job", job, "SCHEMA_VALUE")
        segment = example("segment")
        del segment["translated_text"]
        self.assert_code("segment", segment, "SCHEMA_REQUIRED")
        raw = example("tts-raw")
        raw["audio"]["sample_count"] = 0
        self.assert_code("tts_raw", raw, "SCHEMA_VALUE")

    def test_relative_paths_windows_and_traversal(self) -> None:
        paths = [
            "../outside.wav",
            "/absolute.wav",
            "C:/drive.wav",
            "C:drive.wav",
            "a\\b.wav",
            "//server/share",
            "a//b",
            "a/./b",
            "a/../b",
            "a:NUL",
            "NUL.wav",
            "dir/COM1.txt",
            "a/space ",
            "a/end.",
            "a/\u0000.wav",
        ]
        for path in paths:
            data = example("tts-raw")
            data["relative_path"] = path
            self.assert_code("tts_raw", data, "PATH_RELATIVE")
        data["relative_path"] = "artifacts/你好 tiếng Việt.wav"
        parse_document("tts_raw", json.dumps(data))

    def test_bad_hash_id_unknown_fields_and_secret_not_echoed(self) -> None:
        data = example("project-asr")
        data["api_key"] = "SECRET_SENTINEL_DO_NOT_ECHO"
        with self.assertRaises(SchemaError) as raised:
            parse_document("project", json.dumps(data))
        self.assertNotIn(data["api_key"], str(raised.exception))
        data = example("segment")
        data["id"] = "row-1"
        self.assert_code("segment", data, "SCHEMA_VALUE")
        raw = example("tts-raw")
        raw["checksum"] = "bad"
        self.assert_code("tts_raw", raw, "SCHEMA_VALUE")

    def test_overlap_bounds_adjacency_and_reference_ownership(self) -> None:
        data = example("project-asr")
        second = copy.deepcopy(data["segments"][0])
        second.update(
            id="00000000-0000-4000-8000-000000000009",
            order=1,
            start_ms=15720,
            end_ms=16000,
            original_duration_ms=280,
        )
        data["segments"].append(second)
        parse_document("project", json.dumps(data))  # [a,b) and [b,c) are adjacent
        second.update(start_ms=15719, original_duration_ms=281)
        self.assert_code("project", data, "INTERVAL_OVERLAP")
        data = example("project-audio")
        data["artifacts"][1]["source_raw_artifact_id"] = data["project_id"]
        self.assert_code("project", data, "RAW_ARTIFACT_REFERENCE")
        data = example("project-audio")
        data["segments"][0]["artifact_refs"].append(data["project_id"])
        self.assert_code("project", data, "ARTIFACT_REFERENCE")

    def test_required_and_applied_speed_are_not_interchangeable(self) -> None:
        data = example("timing")
        model = parse_document("timing", json.dumps(data))
        self.assertNotEqual(
            model.model_dump()["required_speed"], model.model_dump()["applied_speed"]
        )
        data["required_speed"] = data["applied_speed"]
        self.assert_code("timing", data, "REQUIRED_SPEED_MISMATCH")

    def test_nan_duplicate_json_key_and_bad_json(self) -> None:
        for payload, code in [
            ("{", "JSON_INVALID"),
            ('{"schema_version":1,"schema_version":2}', "JSON_DUPLICATE_KEY"),
            ('{"value":NaN}', "JSON_NONFINITE"),
        ]:
            with self.assertRaises(SchemaError) as raised:
                parse_document("project", payload)
            self.assertEqual(raised.exception.issues[0].code, code)

    def test_preserve_off_export_collision_and_mutation_revalidate(self) -> None:
        data = example("project-asr")
        data["settings"]["preserve_original_timing"] = False
        self.assert_code("project", data, "PRESERVE_REQUIRED")
        exported = example("export")
        exported["omitted_files"] = ["TRANSCRIPT.JSON"]
        self.assert_code("export", exported, "DUPLICATE_PATH")
        model = parse_document("project", json.dumps(example("project-asr")))
        model.segments.append(model.segments[0])
        with self.assertRaises(SchemaError):
            serialize_document(model)

    def test_blocked_timing_uses_null_not_fake_applied_speed(self) -> None:
        data = example("timing")
        data.update(
            strategy="blocked",
            quality_status="BLOCKED_TIMING",
            applied_speed=None,
            aligned_duration_ms=None,
            padding_samples=None,
        )
        parse_document("timing", json.dumps(data))
        data["applied_speed"] = 0
        self.assert_code("timing", data, "SCHEMA_VALUE")
        data["applied_speed"] = 1
        self.assert_code("timing", data, "TIMING_RESULT_STATE")

    def test_file_review_missing_file_is_explicit(self) -> None:
        result = inspect_schema_file("project", EXAMPLES / "does-not-exist.json")
        self.assertEqual(result["status"], "INVALID")
        self.assertEqual(result["issues"][0]["code"], "SCHEMA_FILE_READ")


if __name__ == "__main__":
    unittest.main()
