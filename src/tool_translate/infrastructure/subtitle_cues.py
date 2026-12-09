"""Deterministic subtitle cues from acoustic CTC units; no inferred text timing."""

from typing import Any

from tool_translate.infrastructure.asr_adapter import plain_text
from tool_translate.infrastructure.asr_protocol import AsrError

MAX_CHARACTERS = 24
MAX_DURATION_MS = 6000
GAP_MS = 600
PREFERRED_DURATION_MS = 800
PUNCTUATION = set("，。！？；、,.!?;")


def lexical(text: str) -> bool:
    return any(c.isalnum() for c in text)


def subtitle_cues(
    response: dict[str, Any],
    region_start_ms: int,
    region_end_ms: int,
    raw_path: str,
    warnings: list[str],
) -> list[dict[str, Any]]:
    text, _ = plain_text(response["text"])
    if not lexical(text):
        return []
    words, times = response.get("words"), response.get("timestamp")
    if (
        not isinstance(words, list)
        or not isinstance(times, list)
        or not words
        or len(words) != len(times)
    ):
        raise AsrError("ASR_ALIGNMENT")
    units: list[dict[str, Any]] = []
    cursor, previous = 0, 0
    flags = list(warnings)
    duration = region_end_ms - region_start_ms
    for index, (word, pair) in enumerate(zip(words, times, strict=True)):
        if (
            not isinstance(word, str)
            or not word
            or not isinstance(pair, list)
            or len(pair) != 2
            or any(type(t) is not int for t in pair)
        ):
            raise AsrError("ASR_ALIGNMENT")
        a, b = pair
        if a < previous or b < a or a < 0 or b > duration + 60:
            raise AsrError("ASR_ALIGNMENT")
        if b > duration:
            b = duration
            flags.append("CTC_END_CLAMPED")
        if b < a or (lexical(word) and b <= a):
            raise AsrError("ASR_ALIGNMENT")
        prefix = ""
        while cursor < len(text) and text[cursor].isspace():
            prefix += text[cursor]
            cursor += 1
        if not text.startswith(word, cursor):
            raise AsrError("ASR_ALIGNMENT")
        cursor += len(word)
        units.append(
            dict(
                text=prefix + word,
                start_ms=region_start_ms + a,
                end_ms=region_start_ms + b,
                raw_index=index,
            )
        )
        previous = b
    if text[cursor:].strip():
        raise AsrError("ASR_ALIGNMENT")

    groups: list[list[dict[str, Any]]] = []
    current: list[dict[str, Any]] = []

    def flush() -> None:
        nonlocal current
        if current and any(lexical(u["text"]) for u in current):
            groups.append(current)
            current = []

    for unit in units:
        spoken = [u for u in current if lexical(u["text"])]
        if spoken and lexical(unit["text"]):
            gap = unit["start_ms"] - spoken[-1]["end_ms"]
            length = len("".join(u["text"] for u in current) + unit["text"])
            span = unit["end_ms"] - spoken[0]["start_ms"]
            if gap >= GAP_MS or length > MAX_CHARACTERS or span > MAX_DURATION_MS:
                if length > MAX_CHARACTERS or span > MAX_DURATION_MS:
                    flags.append("CUE_SPLIT_REVIEW")
                flush()
        current.append(unit)
        speech = [u for u in current if lexical(u["text"])]
        readable = bool(speech) and (
            speech[-1]["end_ms"] - speech[0]["start_ms"] >= PREFERRED_DURATION_MS
            or len("".join(u["text"] for u in current).strip()) >= 8
        )
        if readable and any(c in PUNCTUATION for c in unit["text"]):
            flush()
    flush()
    if current:
        if not groups:
            return []
        groups[-1].extend(current)

    cues = []
    for group in groups:
        speech = [u for u in group if lexical(u["text"])]
        a, b = speech[0]["start_ms"], speech[-1]["end_ms"]
        if b - a > MAX_DURATION_MS:
            raise AsrError("ASR_ALIGNMENT")
        cue_text = "".join(u["text"] for u in group).strip()
        cue_warnings = sorted(set(flags + ["CTC_TIMING_REVIEW"]))
        if b - a < 700:
            cue_warnings.append("SHORT_CUE_REVIEW")
        if len(cue_text) > MAX_CHARACTERS + 2:
            cue_warnings.append("LONG_TOKEN_REVIEW")
        cues.append(
            dict(
                start_ms=a,
                end_ms=b,
                text=cue_text,
                raw_text=cue_text,
                timing_source="sensevoice_ctc",
                warnings=cue_warnings,
                raw_path=raw_path,
                alignment=dict(
                    vad_start_ms=region_start_ms,
                    vad_end_ms=region_end_ms,
                    token_start_index=group[0]["raw_index"],
                    token_end_index=group[-1]["raw_index"] + 1,
                    units=group,
                ),
            )
        )
    return cues
