"""Thin adapters from job stages to the existing services (same path as the CLI)."""

import threading
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from tool_translate.domain.translation import TranslationSnapshot

Progress = Callable[[dict[str, Any]], None]


@dataclass(frozen=True)
class AsrOutcome:
    directory: Path
    segments: int
    duration_ms: int
    status: str


@dataclass(frozen=True)
class TranslationOutcome:
    path: Path
    model: str
    characters_zh: int
    characters_vi: int


def _translation_counts(document: TranslationSnapshot) -> tuple[int, int]:
    zh = sum(len(s.original_text or "") for s in document.segments)
    vi = sum(len(s.translated_text or "") for s in document.segments)
    return zh, vi


class Pipeline:
    """Every stage reloads its input from disk, so a failed job can resume mid-way."""

    def __init__(self, root: Path) -> None:
        self.root = root

    def run_asr(
        self,
        video: Path,
        output_root: Path,
        stream: int | None,
        cancel: threading.Event,
        progress: Progress,
    ) -> AsrOutcome:
        from tool_translate.application.asr_service import AsrService

        result = AsrService(self.root).run(
            video, output_root, stream=stream, cancel=cancel, progress=progress
        )
        document = result.document()
        return AsrOutcome(
            result.directory, len(document.segments), document.duration_ms, document.status
        )

    def run_translation(
        self,
        asr_dir: Path,
        target: Path,
        cancel: threading.Event,
        progress: Progress,
    ) -> TranslationOutcome:
        from tool_translate.application.asr_service import ImmutableAsrResult
        from tool_translate.application.translation_service import (
            TranslationService,
            save_translation_json,
        )

        source = ImmutableAsrResult(asr_dir, (asr_dir / "result.json").read_text("utf-8"))
        translated = TranslationService(self.root).run(source, cancel, progress=progress)
        target.parent.mkdir(parents=True, exist_ok=True)
        path = save_translation_json(translated, target, cancel)
        document = translated.document()
        zh, vi = _translation_counts(document)
        return TranslationOutcome(path, document.model, zh, vi)

    def replace_translation(self, asr_dir: Path, target: Path, payload: str) -> TranslationOutcome:
        """Accept a reviewed translation only if it belongs to this job's ASR snapshot."""
        from tool_translate.application.asr_service import ImmutableAsrResult
        from tool_translate.application.config_service import public_document_json
        from tool_translate.application.translation_service import (
            ImmutableTranslationResult,
            save_translation_json,
        )
        from tool_translate.domain.serialization import parse_document
        from tool_translate.infrastructure.router_config import TranslationError

        source = ImmutableAsrResult(asr_dir, (asr_dir / "result.json").read_text("utf-8"))
        try:
            document = parse_document("translation_snapshot", payload)
        except ValueError:
            raise TranslationError(
                "TRANSLATION_INPUT", "JSON bản dịch không đúng schema."
            ) from None
        assert isinstance(document, TranslationSnapshot)
        expected = [s.id for s in source.document().segments]
        if [s.id for s in document.segments] != expected or any(
            not (s.translated_text or "").strip() for s in document.segments
        ):
            raise TranslationError(
                "TRANSLATION_INPUT", "Bản dịch phải giữ đủ, đúng thứ tự ID và không có câu rỗng."
            )
        result = ImmutableTranslationResult(source, public_document_json(document))
        path = save_translation_json(result, target, threading.Event())
        zh, vi = _translation_counts(document)
        return TranslationOutcome(path, document.model, zh, vi)

    def run_dubbing(
        self,
        video: Path,
        translation_json: Path,
        output_root: Path,
        original_gain_db: float | None,
        vietnamese_gain_db: float | None,
        cancel: threading.Event,
        progress: Progress,
    ) -> Path:
        from tool_translate.application.asr_service import ImmutableAsrResult
        from tool_translate.application.dubbing_service import DubbingInput, DubbingService
        from tool_translate.application.media_service import MediaService
        from tool_translate.application.translation_service import ImmutableTranslationResult
        from tool_translate.domain.serialization import parse_document, serialize_document

        payload = translation_json.read_text("utf-8")
        document = parse_document("translation_snapshot", payload)
        assert isinstance(document, TranslationSnapshot)
        asr_source = ImmutableAsrResult(
            translation_json.parent, serialize_document(document.source_asr)
        )
        source = DubbingInput(
            MediaService().probe(video, cancel=cancel),
            ImmutableTranslationResult(asr_source, payload),
            original_gain_db=original_gain_db,
            vietnamese_gain_db=vietnamese_gain_db,
        )
        result = DubbingService(self.root).run(source, output_root, cancel, progress)
        return result.directory

    def router_reachable(self) -> tuple[bool, str]:
        """Reachability only: any HTTP answer counts; the key is never sent here."""
        from tool_translate.infrastructure.router_config import (
            TranslationError,
            read_router_settings,
        )

        try:
            settings = read_router_settings(self.root)
        except TranslationError as error:
            return False, error.code
        try:
            with urlopen(Request(settings.base_url + "/models", method="GET"), timeout=3):
                return True, "ok"
        except HTTPError:
            return True, "ok"
        except (URLError, OSError, TimeoutError):
            return False, "ROUTER_UNAVAILABLE"
