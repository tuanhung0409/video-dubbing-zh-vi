"""Timing/plan guards and streaming composition, independent of GPU packages."""

import array
import json
import tempfile
import threading
import unittest
import wave
from pathlib import Path

from test_translation import source_fixture

from tool_translate.application.dubbing_service import (
    DubbingError,
    read_settings,
    wav_frames,
    write_timeline,
)
from tool_translate.domain.dubbing import DubbingSettings, plan_units


class DubbingTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.source = source_fixture(self.root / "source").document()

    def translated(self):
        return [
            s.model_copy(update={"translated_text": "Xin chào.", "translation_origin": "ai"})
            for s in self.source.segments
        ]

    def test_groups_short_cues_without_changing_ids_or_intervals(self):
        segments = self.translated()
        units = plan_units(segments, 2000)
        self.assertEqual(len(units), 1)
        self.assertEqual(units[0]["source_segment_ids"], [s.id for s in segments])
        self.assertEqual((units[0]["start_ms"], units[0]["end_ms"]), (0, 2000))
        self.assertEqual(segments[0].end_ms, 900)

    def test_never_borrows_next_unit_speech(self):
        segments = self.translated()
        segments[0] = segments[0].model_copy(update={"end_ms": 1800})
        segments[1] = segments[1].model_copy(update={"start_ms": 2000, "end_ms": 3900})
        units = plan_units(segments, 4000)
        self.assertEqual(len(units), 2)
        self.assertEqual(units[0]["end_ms"], 2000)
        self.assertEqual(units[1]["end_ms"], 4000)

    def test_missing_text_and_empty_plan_rejected(self):
        for segments in ([], self.source.segments):
            with self.assertRaises(ValueError):
                plan_units(segments, 2000)

    def test_invalid_settings_speed_gain_reference_rejected(self):
        for changes in (
            {"maximum_speed": 1.26},
            {"original_gain_db": 1.0},
            {"num_steps": 0},
            {"reference_audio": "voice.wav"},
        ):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                DubbingSettings(schema_version=1, **changes)

    def test_settings_read_and_missing_file(self):
        with self.assertRaises(DubbingError):
            read_settings(self.root)
        (self.root / "config").mkdir()
        (self.root / "config/dubbing.json").write_text(
            json.dumps({"schema_version": 1, "original_gain_db": -20.0}), "utf-8"
        )
        self.assertEqual(read_settings(self.root).original_gain_db, -20.0)

    def piece(self, name, frames=4800):
        path = self.root / name
        with wave.open(str(path), "wb") as stream:
            stream.setparams((1, 2, 48000, 0, "NONE", "not compressed"))
            stream.writeframes(array.array("h", [1000] * frames).tobytes())
        return path

    def test_timeline_exact_start_silence_and_duration(self):
        path = self.piece("piece.wav")
        target = self.root / "timeline.wav"
        write_timeline(target, [(250, path)], 1000, threading.Event())
        self.assertEqual(wav_frames(target, 48000, 1), 48000)
        with wave.open(str(target), "rb") as stream:
            data = array.array("h", stream.readframes(48000))
        self.assertTrue(all(v == 0 for v in data[:12000]))
        self.assertEqual(list(data[12000:16800]), [1000] * 4800)
        self.assertTrue(all(v == 0 for v in data[16800:]))

    def test_no_overlapping_or_cut_speech(self):
        path = self.piece("piece.wav")
        for pieces in ([(950, path)], [(0, path), (50, path)]):
            with self.assertRaises(DubbingError):
                write_timeline(self.root / "bad.wav", pieces, 1000, threading.Event())

    def test_cancel_and_invalid_audio(self):
        cancel = threading.Event()
        cancel.set()
        with self.assertRaises(DubbingError):
            write_timeline(self.root / "cancel.wav", [], 1000, cancel)
        invalid = self.root / "invalid.wav"
        invalid.write_text("not wav", "utf-8")
        with self.assertRaises(DubbingError):
            wav_frames(invalid, 48000, 1)
