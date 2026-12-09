"""Alignment safety tests; synthetic cases and replay of actual T002 acoustic evidence."""

import copy
import json
import unittest
from pathlib import Path

from hypothesis import given
from hypothesis import strategies as st
from pydantic import ValidationError

from tool_translate.domain.subtitle_alignment import CueAlignment
from tool_translate.infrastructure.asr_protocol import AsrError
from tool_translate.infrastructure.subtitle_cues import subtitle_cues

ROOT = Path(__file__).resolve().parents[2]


class SubtitleTests(unittest.TestCase):
    def response(self):
        return {
            "text": "你好，世界。",
            "words": list("你好，世界。"),
            "timestamp": [[0, 60], [60, 120], [120, 180], [800, 860], [860, 920], [920, 980]],
        }

    def test_offsets_and_punctuation(self):
        cues = subtitle_cues(self.response(), 60000, 62000, "raw/x.json", [])
        self.assertEqual([c["text"] for c in cues], ["你好，", "世界。"])
        self.assertEqual(
            [(c["start_ms"], c["end_ms"]) for c in cues], [(60000, 60120), (60800, 60920)]
        )
        for c in cues:
            CueAlignment.model_validate(c["alignment"])

    def test_failure_not_vad_fallback(self):
        base = self.response()
        variants = []
        for key in ("words", "timestamp"):
            v = copy.deepcopy(base)
            del v[key]
            variants.append(v)
        for pair in ([-1, 60], [60, 0], [False, 60], [0.0, 60], [0, 0], [0, 5000]):
            v = copy.deepcopy(base)
            v["timestamp"][0] = pair
            variants.append(v)
        v = copy.deepcopy(base)
        v["words"][0] = "错"
        variants.append(v)
        v = copy.deepcopy(base)
        v["timestamp"].pop()
        variants.append(v)
        for response in variants:
            with self.subTest(response=response), self.assertRaises(AsrError) as caught:
                subtitle_cues(response, 0, 2000, "raw/x.json", [])
            self.assertEqual(caught.exception.code, "ASR_ALIGNMENT")

    def test_nonlexical_has_no_fake_cue(self):
        self.assertEqual(subtitle_cues({"text": "。"}, 0, 1000, "raw/x.json", []), [])

    @given(st.integers(min_value=0, max_value=100000), st.integers(min_value=1, max_value=250))
    def test_bounded_cues_keep_units(self, offset, count):
        words = ["中"] * count
        r = {
            "text": "".join(words),
            "words": words,
            "timestamp": [[i * 300, i * 300 + 60] for i in range(count)],
        }
        cues = subtitle_cues(r, offset, offset + count * 300, "raw/x.json", [])
        self.assertEqual("".join(c["text"] for c in cues), r["text"])
        self.assertEqual(
            [u["raw_index"] for c in cues for u in c["alignment"]["units"]], list(range(count))
        )
        for cue in cues:
            self.assertLessEqual(cue["end_ms"] - cue["start_ms"], 6000)
            self.assertLessEqual(len(cue["text"]), 24)
            self.assertGreaterEqual(cue["start_ms"], offset)
            CueAlignment.model_validate(cue["alignment"])

    def test_real_ctc_replay(self):
        r = json.loads((ROOT / "tests/fixtures/asr_ctc/head-30s-response.json").read_text("utf-8"))[
            0
        ]
        cues = subtitle_cues(r, 60000, 90000, "raw/x.json", [])
        self.assertGreater(len(cues), 10)
        self.assertEqual(len([u for c in cues for u in c["alignment"]["units"]]), len(r["words"]))
        self.assertTrue(all(c["end_ms"] - c["start_ms"] <= 6000 for c in cues))
        for c in cues:
            CueAlignment.model_validate(c["alignment"])

    def test_invalid_evidence_rejected(self):
        cue = subtitle_cues(self.response(), 0, 2000, "raw/x.json", [])[0]
        cue["alignment"]["units"][0]["raw_index"] = 2
        with self.assertRaises(ValidationError):
            CueAlignment.model_validate(cue["alignment"])

    def test_aligned_schema_roundtrip_and_rejection(self):
        from uuid import uuid4

        from tool_translate.application.asr_service import build_snapshot
        from tool_translate.domain.serialization import (
            SchemaError,
            parse_document,
            serialize_document,
        )
        from tool_translate.infrastructure.asr_adapter import REVISIONS

        job, sha = str(uuid4()), "a" * 64
        raw = dict(
            job_id=job,
            revision=0,
            source_hash=sha,
            model_revisions=REVISIONS,
            timing_mode="sensevoice_ctc",
            rawfiles=[dict(path="raw/x.json", checksum="b" * 64)],
            regions=subtitle_cues(self.response(), 60000, 62000, "raw/x.json", []),
        )
        doc = build_snapshot(raw, job, 0, sha, 1, 90000)
        payload = serialize_document(doc)
        self.assertEqual(doc, parse_document("asr_snapshot", payload))
        self.assertEqual(doc.subtitle_policy, "ctc-cues-v2")
        for mutate in ("missing", "text", "boundary", "legacy", "resolution"):
            data = json.loads(payload)
            s = data["segments"][0]
            if mutate == "missing":
                s.pop("alignment")
            elif mutate == "text":
                s["original_text"] = "错"
            elif mutate == "boundary":
                s["start_ms"] += 1
                s["original_duration_ms"] -= 1
            elif mutate == "legacy":
                s["timing_source"] = "vad_region"
            else:
                data["alignment_resolution_ms"] = None
            with self.subTest(mutate=mutate), self.assertRaises(SchemaError):
                parse_document("asr_snapshot", json.dumps(data))
