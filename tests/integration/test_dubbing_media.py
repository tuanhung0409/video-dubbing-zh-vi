"""Actual FFmpeg mix/mux with synthetic TTS: not evidence of model quality."""

import array
import json
import math
import tempfile
import threading
import unittest
import wave
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from tool_translate.application.asr_service import ImmutableAsrResult, build_snapshot
from tool_translate.application.config_service import public_document_json
from tool_translate.application.dubbing_service import (
    DubbingError,
    DubbingInput,
    DubbingService,
    wav_frames,
)
from tool_translate.application.media_service import MediaService
from tool_translate.application.translation_service import ImmutableTranslationResult
from tool_translate.domain.serialization import serialize_document
from tool_translate.domain.translation import TranslationSnapshot
from tool_translate.infrastructure.asr_adapter import REVISIONS, digest
from tool_translate.infrastructure.media_process import MediaProcessRunner


class DubbingMediaTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(dir=Path.cwd() / "work")
        cls.root = Path(cls.temp.name)
        cls.video = cls.root / "source.mp4"
        cls.runner = MediaProcessRunner()
        cls.runner.run(
            "ffmpeg",
            [
                "-v",
                "error",
                "-nostdin",
                "-n",
                "-f",
                "lavfi",
                "-i",
                "color=c=blue:s=160x120:r=25:d=5",
                "-f",
                "lavfi",
                "-i",
                "sine=frequency=440:sample_rate=48000:duration=5",
                "-c:v",
                "libx264",
                "-pix_fmt",
                "yuv420p",
                "-c:a",
                "aac",
                str(cls.video),
            ],
        )
        cls.media = MediaService().probe(cls.video)
        (cls.root / "config").mkdir()
        (cls.root / "config/dubbing.json").write_text('{"schema_version":1}', "utf-8")
        models = cls.root / "models/tts/khanh-omnivoice"
        models.mkdir(parents=True)
        (models / "manifest.local.json").write_text("{}", "utf-8")

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def source(self):
        folder = self.root / str(uuid4())
        job = str(uuid4())
        raw = folder / "raw" / job / "chunk-000.json"
        raw.parent.mkdir(parents=True)
        raw.write_text('{"text":"你好"}', "utf-8")
        path = raw.relative_to(folder).as_posix()
        response = dict(
            job_id=job,
            revision=0,
            source_hash=self.media.fingerprint,
            model_revisions=REVISIONS,
            rawfiles=[dict(path=path, checksum=digest(raw))],
            regions=[
                dict(
                    start_ms=1000,
                    end_ms=4000,
                    text="你好。",
                    raw_text="你好。",
                    raw_path=path,
                    warnings=["VAD_REGION_NOT_SENTENCE"],
                )
            ],
        )
        snapshot = build_snapshot(
            response,
            job,
            0,
            self.media.fingerprint,
            self.media.media_info.audio_streams[0].index,
            5000,
        )
        source = ImmutableAsrResult(folder, serialize_document(snapshot))
        segments = [
            s.model_copy(
                update={"translated_text": "Xin chào các bạn.", "translation_origin": "ai"}
            )
            for s in snapshot.segments
        ]
        translated = TranslationSnapshot(
            schema_version=1, model="test/model", source_asr=snapshot, segments=segments
        )
        return DubbingInput(
            self.media, ImmutableTranslationResult(source, public_document_json(translated))
        )

    def synthesize(self, request, cancel, progress):
        folder = Path(request["directory"]) / "tts_raw"
        folder.mkdir()
        files = []
        for i, unit in enumerate(request["units"]):
            count = (unit["end_ms"] - unit["start_ms"]) * 24
            samples = array.array(
                "h", [int(6000 * math.sin(2 * math.pi * 1000 * n / 24000)) for n in range(count)]
            )
            path = folder / f"unit-{i:04d}.wav"
            with wave.open(str(path), "wb") as stream:
                stream.setparams((1, 2, 24000, 0, "NONE", "not compressed"))
                stream.writeframes(samples.tobytes())
            files.append(
                dict(index=i, path=f"tts_raw/{path.name}", sample_count=count, sample_rate=24000)
            )
        return {"job_id": request["job_id"], "files": files, "model_id": "synthetic-test"}

    def run_dub(self, source=None, synth=None):
        with patch.object(DubbingService, "_synthesize", side_effect=synth or self.synthesize):
            return DubbingService(self.root).run(source or self.source(), self.root / "output")

    def test_real_mix_mux_and_bundle_references(self):
        result = self.run_dub()
        folder = result.directory
        self.assertEqual(wav_frames(folder / "vietnamese_audio.wav", 48000, 1), 240000)
        self.assertEqual(wav_frames(folder / "mixed_audio.wav", 48000, 2), 240000)
        manifest = json.loads((folder / "manifest.json").read_text("utf-8"))
        self.assertEqual(manifest["status"], "needs_review")
        self.assertEqual(manifest["settings"]["original_gain_db"], -18.0)
        translated = json.loads((folder / "translation.json").read_text("utf-8"))
        for artifact in translated["source_asr"]["artifacts"]:
            self.assertEqual(digest(folder / artifact["relative_path"]), artifact["checksum"])
        # Measure known source tone before TTS starts; -18dB should remain audible but quiet.
        with wave.open(str(folder / "mixed_audio.wav"), "rb") as stream:
            stream.setpos(12000)
            samples = array.array("h", stream.readframes(24000))[::2]
        amplitude = (
            abs(sum(v * math.sin(2 * math.pi * 440 * n / 48000) for n, v in enumerate(samples)))
            * 2
            / len(samples)
            / 32768
        )
        self.assertTrue(0.01 < amplitude < 0.025, amplitude)
        probe = self.runner.run(
            "ffprobe",
            ["-v", "error", "-show_streams", "-of", "json", str(folder / "dubbed_video.mp4")],
        )
        streams = json.loads(probe.stdout)["streams"]
        self.assertEqual([s["codec_type"] for s in streams], ["video", "audio"])

    def test_stale_source_rejected_before_tts(self):
        source = self.source()
        from dataclasses import replace

        stale = replace(source, media=replace(self.media, fingerprint="a" * 64))
        with self.assertRaises(DubbingError) as caught:
            self.run_dub(stale)
        self.assertEqual(caught.exception.code, "DUB_SOURCE")

    def test_nonzero_video_origin_keeps_output_timeline_zero(self):
        shifted = self.root / "shifted-origin.mp4"
        self.runner.run(
            "ffmpeg",
            [
                "-v",
                "error",
                "-nostdin",
                "-n",
                "-i",
                str(self.video),
                "-c",
                "copy",
                "-output_ts_offset",
                "2",
                str(shifted),
            ],
        )
        self.media = MediaService().probe(shifted)
        self.assertEqual(float(self.media.video_origin_seconds), 2.0)
        result = self.run_dub()
        self.assertTrue((result.directory / "dubbed_video.mp4").is_file())

    def test_bad_worker_path_not_published(self):
        def bad(request, cancel, progress):
            return {"job_id": request["job_id"], "files": [{"index": 0, "path": "../bad.wav"}]}

        before = set((self.root / "output").glob("*")) if (self.root / "output").exists() else set()
        with self.assertRaises(DubbingError) as caught:
            self.run_dub(synth=bad)
        self.assertEqual(caught.exception.code, "DUB_PROTOCOL")
        added = set((self.root / "output").glob("*")) - before
        self.assertTrue(all(path.name.endswith(".partial") for path in added))

    def test_cancel_before_start_does_not_publish(self):
        cancel = threading.Event()
        cancel.set()
        with self.assertRaises(DubbingError):
            DubbingService(self.root).run(self.source(), self.root / "cancel-output", cancel)
        self.assertFalse((self.root / "cancel-output").exists())

    def test_tts_too_long_keeps_raw_and_blocks_completed_export(self):
        def too_long(request, cancel, progress):
            modified = json.loads(json.dumps(request))
            for unit in modified["units"]:
                unit["end_ms"] = unit["start_ms"] + 2 * (unit["end_ms"] - unit["start_ms"])
            return self.synthesize(modified, cancel, progress)

        with self.assertRaises(DubbingError) as caught:
            self.run_dub(synth=too_long)
        self.assertEqual(caught.exception.code, "TTS_TIMING")
