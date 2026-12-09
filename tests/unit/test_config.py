"""Synthetic security/config tests; never read a real key or call an API."""

import io
import json
import logging
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tool_translate.application.config_service import (
    ConfigError,
    inspect_config,
    project_settings_from_config,
    public_document_json,
    read_config,
    translation_readiness,
    update_project_settings,
    write_config,
)
from tool_translate.domain.configuration import AppConfig, TranslationConfig
from tool_translate.domain.models import ProjectSettings
from tool_translate.domain.serialization import SchemaError, parse_document, serialize_document
from tool_translate.infrastructure.secrets import Credential, SafeFormatter, credential, redact

ROOT = Path(__file__).resolve().parents[2]
FAKE = "test_only_fake_secret_983726"
ENV = {"GEMINI_API_KEY": FAKE, "OPENROUTER_API_KEY": ""}


class ConfigTests(unittest.TestCase):
    def test_defaults_and_readiness(self):
        with patch.dict(os.environ, {"GEMINI_API_KEY": "", "OPENROUTER_API_KEY": ""}):
            config = AppConfig(schema_version=1)
            status = translation_readiness(config.translation)
            self.assertEqual(
                {i["code"] for i in status["issues"]},
                {"CONFIG_KEY_MISSING", "CONFIG_MODEL_MISSING"},
            )
            self.assertFalse(status["local_asr_requires_key"])
            self.assertEqual(config.heavy_worker_concurrency, 1)
            self.assertIsNone(config.translation.translation_model)
        with patch.dict(os.environ, ENV):
            status = translation_readiness(
                TranslationConfig(translation_model="test-contract-model")
            )
            self.assertTrue(status["ready_for_adapter"])
            self.assertFalse(status["live_api_verified"])
            self.assertNotIn(FAKE, json.dumps(status))

    def test_credentials_never_repr_or_serialize(self):
        key = credential("gemini", ENV)
        self.assertIsInstance(key, Credential)
        self.assertNotIn(FAKE, str(key))
        self.assertNotIn(FAKE, repr(key))
        with self.assertRaises(TypeError):
            json.dumps(key)
        self.assertEqual(key.reveal(), FAKE)
        for bad in ("", " spaced ", "x\ny"):
            self.assertIsNone(credential("gemini", {"GEMINI_API_KEY": bad}))

    def test_valid_invalid_config(self):
        config = AppConfig(schema_version=1)
        baseline = config.model_dump(mode="json")
        for changes in (
            {"schema_version": 2},
            {"heavy_worker_concurrency": True},
            {"heavy_worker_concurrency": 2},
            {"api_key": FAKE},
            {"translation": {"timeout_seconds": 0}},
            {"translation": {"concurrency": 5}},
            {"translation": {"provider": "unknown"}},
            {"translation": {"translation_model": ""}},
            {"timing_policy": {"maximum_speed": 1.4}},
            {"timing_policy": {"stretch_until": 1.2, "maximum_speed": 1.1}},
        ):
            with self.subTest(changes=changes), self.assertRaises(SchemaError) as error:
                parse_document("app_config", json.dumps(baseline | changes))
            self.assertNotIn(FAKE, str(error.exception))
        self.assertEqual(parse_document("app_config", serialize_document(config)), config)

    def test_restart_reads_saved_public_settings(self):
        with tempfile.TemporaryDirectory(dir=ROOT / "work") as directory:
            path = Path(directory) / "app.json"
            self.assertEqual(read_config(path).translation.provider, "gemini")
            config = AppConfig(
                schema_version=1,
                translation=TranslationConfig(
                    provider="openrouter",
                    translation_model="contract/model",
                    timeout_seconds=91,
                    concurrency=2,
                ),
            )
            with patch.dict(os.environ, ENV):
                write_config(path, config)
                result = subprocess.run(
                    [
                        sys.executable,
                        "-m",
                        "tool_translate",
                        "--check-config",
                        "--config",
                        str(path),
                    ],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    env=os.environ.copy(),
                    check=False,
                )
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(
                json.loads(result.stdout)["config"],
                config.model_dump(mode="json"),
            )
            self.assertNotIn(FAKE, result.stdout + result.stderr + path.read_text())
            self.assertEqual(read_config(path), config)

    def test_invalid_file_no_echo_and_no_overwrite(self):
        with tempfile.TemporaryDirectory(dir=ROOT / "work") as directory:
            path = Path(directory) / "app.json"
            path.write_text(json.dumps({"schema_version": 1, "api_key": FAKE}))
            with self.assertRaises(ConfigError) as error:
                read_config(path)
            self.assertEqual(error.exception.code, "CONFIG_INVALID")
            self.assertNotIn(FAKE, str(error.exception))
            original = path.read_bytes()
            with patch.dict(os.environ, ENV), self.assertRaises(ConfigError):
                write_config(
                    path,
                    AppConfig(
                        schema_version=1, translation=TranslationConfig(translation_model=FAKE)
                    ),
                )
            self.assertEqual(path.read_bytes(), original)
            path.write_bytes(b"x" * 65537)
            with self.assertRaises(ConfigError) as error:
                read_config(path)
            self.assertEqual(error.exception.code, "CONFIG_SIZE")

    def test_revision_change_noop_conflict_preserves_manual_data(self):
        project = parse_document(
            "project",
            (ROOT / "docs/schema/examples/valid/project-asr.json").read_text(encoding="utf-8"),
        )
        settings = ProjectSettings.model_validate(
            project.settings.model_dump() | {"timeout_seconds": 92}
        )
        updated = update_project_settings(project, settings, project.revision)
        self.assertEqual(updated.revision, project.revision + 1)
        self.assertEqual(updated.project_id, project.project_id)
        self.assertEqual(updated.segments, project.segments)
        self.assertEqual(updated.artifacts, project.artifacts)
        self.assertIsNone(updated.latest_job_id)
        self.assertEqual(updated.settings.timeout_seconds, 92)
        self.assertIs(update_project_settings(updated, settings, updated.revision), updated)
        with self.assertRaises(ConfigError) as error:
            update_project_settings(updated, settings, project.revision)
        self.assertEqual(error.exception.code, "PROJECT_REVISION_CONFLICT")
        self.assertEqual(project.settings.timeout_seconds, 60)
        self.assertEqual(parse_document("project", serialize_document(updated)), updated)

    def test_secret_scan_public_project_export_and_logs(self):
        collected = []
        with patch.dict(os.environ, ENV):
            collected.append(redact("url?key=" + FAKE + " Authorization: Bearer " + FAKE))
            output = io.StringIO()
            handler = logging.StreamHandler(output)
            handler.setFormatter(SafeFormatter("%(message)s"))
            logger = logging.Logger("security-test")
            logger.addHandler(handler)
            try:
                raise RuntimeError("HTTP failure " + FAKE + " api_key=" + FAKE)
            except RuntimeError:
                logger.exception("Request credential=%s", FAKE)
            collected.append(output.getvalue())
            for name in ("project-asr", "export"):
                payload = (ROOT / "docs/schema/examples/valid" / (name + ".json")).read_text(
                    "utf-8"
                )
                kind = "project" if name == "project-asr" else "export"
                collected.append(serialize_document(parse_document(kind, payload)))
                data = json.loads(payload)
                data["api_key"] = FAKE
                with self.assertRaises(SchemaError) as error:
                    parse_document(kind, json.dumps(data))
                collected.append(str(error.exception))
            self.assertNotIn(FAKE, "\n".join(collected))
            self.assertIn("[REDACTED]", output.getvalue())

    def test_nested_metadata_credentials_rejected(self):
        payload = json.loads((ROOT / "docs/schema/examples/valid/tts-raw.json").read_text("utf-8"))
        payload["generation_settings"] = {"nested": {"Authorization": FAKE}}
        with self.assertRaises(SchemaError) as error:
            parse_document("tts_raw", json.dumps(payload))
        self.assertEqual(error.exception.issues[0].code, "CONFIG_SECRET_FORBIDDEN")

    def test_cli_invalid_config_hides_secret(self):
        with tempfile.TemporaryDirectory(dir=ROOT / "work") as directory:
            path = Path(directory) / "app.json"
            path.write_text(json.dumps({"schema_version": 1, "api_key": FAKE}))
            result = subprocess.run(
                [sys.executable, "-m", "tool_translate", "--check-config", "--config", str(path)],
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=False,
            )
            self.assertEqual(result.returncode, 1)
            self.assertIn("CONFIG_INVALID", result.stderr)
            self.assertNotIn(FAKE, result.stderr + result.stdout)

    def test_public_inspection(self):
        with patch.dict(os.environ, ENV):
            result = inspect_config(ROOT / "reports/T009/nonexistent-config.json")
            self.assertNotIn(FAKE, json.dumps(result))

    def test_new_project_settings_are_a_snapshot(self):
        config = AppConfig(schema_version=1, translation=TranslationConfig(timeout_seconds=123))
        settings = project_settings_from_config(config)
        self.assertEqual(settings.timeout_seconds, 123)
        self.assertTrue(settings.preserve_original_timing)
        self.assertFalse(settings.generate_subtitles)
        self.assertFalse(settings.split_long_sentences)
        self.assertEqual(settings.timing_policy, config.timing_policy)
        self.assertIsNot(settings.timing_policy, config.timing_policy)

    def test_opaque_secret_in_public_fields_rejected_at_writer(self):
        payload = (ROOT / "docs/schema/examples/valid/project-asr.json").read_text("utf-8")
        data = json.loads(payload)
        data["source_path"] = FAKE
        project = parse_document("project", json.dumps(data))
        with patch.dict(os.environ, ENV), self.assertRaises(ConfigError) as error:
            public_document_json(project)
        self.assertEqual(error.exception.code, "CONFIG_SECRET_FORBIDDEN")
        self.assertNotIn(FAKE, str(error.exception))
        with tempfile.TemporaryDirectory(dir=ROOT / "work") as directory:
            path = Path(directory) / "app.json"
            path.write_text(
                json.dumps({"schema_version": 1, "translation": {"translation_model": FAKE}})
            )
            with patch.dict(os.environ, ENV), self.assertRaises(ConfigError):
                read_config(path)

    def test_uncaught_exception_hook_and_encoded_redaction(self):
        from contextlib import redirect_stderr
        from urllib.parse import quote

        from tool_translate.infrastructure.secrets import safe_exception_hook

        output = io.StringIO()
        with redirect_stderr(output):
            safe_exception_hook(RuntimeError, RuntimeError(FAKE), None)
        self.assertNotIn(FAKE, output.getvalue())
        custom = "opaque:key/with+special?chars"
        self.assertNotIn(
            quote(custom, safe=""), redact(quote(custom, safe=""), {"GEMINI_API_KEY": custom})
        )

    def test_tracked_defaults_match_contract_and_schema(self):
        from jsonschema import Draft202012Validator

        from tool_translate.domain.serialization import json_schema

        data = json.loads((ROOT / "config/defaults.json").read_text("utf-8"))
        self.assertEqual(data, AppConfig(schema_version=1).model_dump(mode="json"))
        Draft202012Validator(json_schema("app_config")).validate(data)
        self.assertEqual(
            parse_document("app_config", json.dumps(data)), AppConfig(schema_version=1)
        )
