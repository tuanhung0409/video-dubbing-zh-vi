"""Desktop by default; non-Qt inventory/version commands for setup checks."""

import argparse
import io
import json
import subprocess
import sys
import threading
from pathlib import Path

from tool_translate import __version__
from tool_translate.infrastructure.runtime import (
    check_environments,
    require_virtual_environment,
    workspace_root,
)


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        if isinstance(stream, io.TextIOWrapper):
            stream.reconfigure(encoding="utf-8")
    from tool_translate.infrastructure.secrets import install_safe_logging

    install_safe_logging()
    parser = argparse.ArgumentParser(description="Chinese → Vietnamese desktop tool")
    parser.add_argument("--version", action="version", version=__version__)
    parser.add_argument("--check-environments", action="store_true")
    parser.add_argument("--root", type=Path, default=workspace_root())
    parser.add_argument("--smoke-ui", type=Path, metavar="REPORT_JSON")
    parser.add_argument("--validate-schema", type=Path, metavar="JSON_FILE")
    parser.add_argument("--schema-kind", default="project")
    parser.add_argument("--check-workflow", action="store_true")
    parser.add_argument("--check-config", action="store_true")
    parser.add_argument("--probe-media", type=Path)
    parser.add_argument("--extract-media", type=Path)
    parser.add_argument("--audio-stream", type=int)
    parser.add_argument("--media-output", type=Path)
    parser.add_argument("--check-media-tools", action="store_true")
    parser.add_argument("--run-asr", type=Path)
    parser.add_argument("--asr-output", type=Path)
    parser.add_argument("--config", type=Path)
    parser.add_argument("--translate-json", type=Path, metavar="ASR_JSON")
    parser.add_argument("--translation-output", type=Path, metavar="VI_JSON")
    parser.add_argument("--check-router-config", action="store_true")
    parser.add_argument("--dub-json", type=Path, metavar="TRANSLATION_JSON")
    parser.add_argument("--dub-video", type=Path, metavar="SOURCE_MP4")
    parser.add_argument("--dubbing-output", type=Path, metavar="OUTPUT_FOLDER")
    args = parser.parse_args()
    try:
        require_virtual_environment()
        if args.dub_json:
            from tool_translate.application.asr_service import ImmutableAsrResult
            from tool_translate.application.dubbing_service import DubbingInput, DubbingService
            from tool_translate.application.media_service import MediaService
            from tool_translate.application.translation_service import ImmutableTranslationResult
            from tool_translate.domain.serialization import parse_document, serialize_document
            from tool_translate.domain.translation import TranslationSnapshot

            if args.dub_video is None or args.dubbing_output is None:
                parser.error("--dub-json requires --dub-video and --dubbing-output")
            if args.dub_json.stat().st_size > 10 * 1024 * 1024:
                raise ValueError("Translation JSON too large")
            payload = args.dub_json.read_text("utf-8")
            translated_snapshot = parse_document("translation_snapshot", payload)
            assert isinstance(translated_snapshot, TranslationSnapshot)
            asr_source = ImmutableAsrResult(
                args.dub_json.parent, serialize_document(translated_snapshot.source_asr)
            )
            dub_source = DubbingInput(
                MediaService().probe(args.dub_video),
                ImmutableTranslationResult(asr_source, payload),
            )
            dubbed = DubbingService(args.root).run(
                dub_source,
                args.dubbing_output,
                progress=lambda e: print(json.dumps(e), file=sys.stderr),
            )
            print(json.dumps({"directory": str(dubbed.directory), "status": "needs_review"}))
            return 0
        if args.check_router_config:
            from tool_translate.infrastructure.router_config import read_router_settings

            router = read_router_settings(args.root)
            print(
                json.dumps(
                    {
                        "provider": "9router",
                        "model": router.model,
                        "key_status": "available",
                        "live_api_verified": False,
                    }
                )
            )
            return 0
        if args.translate_json:
            from tool_translate.application.asr_service import ImmutableAsrResult
            from tool_translate.application.translation_service import (
                TranslationService,
                save_translation_json,
            )

            if args.translation_output is None:
                parser.error("--translate-json requires --translation-output")
            if args.translate_json.stat().st_size > 10 * 1024 * 1024:
                raise ValueError("ASR JSON too large")
            original = ImmutableAsrResult(
                args.translate_json.parent, args.translate_json.read_text("utf-8")
            )
            translation_cancel = threading.Event()
            translated = TranslationService(args.root).run(
                original,
                translation_cancel,
                progress=lambda e: print(json.dumps(e), file=sys.stderr),
            )
            target = save_translation_json(translated, args.translation_output, translation_cancel)
            print(json.dumps({"json": str(target), "status": "needs_review"}))
            return 0
        if args.run_asr:
            from tool_translate.application.asr_service import AsrService

            asr_result = AsrService(args.root).run(
                args.run_asr,
                args.asr_output or args.root / "work/asr",
                stream=args.audio_stream,
                progress=lambda e: print(json.dumps(e), file=sys.stderr),
            )
            print(
                json.dumps(
                    {
                        "directory": str(asr_result.directory),
                        "json": str(asr_result.directory / "result.json"),
                        "status": asr_result.document().status,
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
            return 0
        if args.check_media_tools:
            from tool_translate.infrastructure.media_process import (
                MediaProcessRunner,
                tool_inventory,
            )

            print(json.dumps(tool_inventory(MediaProcessRunner()), ensure_ascii=False, indent=2))
            return 0
        if args.probe_media or args.extract_media:
            from tool_translate.application.media_service import MediaService
            from tool_translate.infrastructure.media_process import MediaError

            service = MediaService()
            snapshot = service.probe(args.probe_media or args.extract_media)
            if args.extract_media:
                indices = [s.index for s in snapshot.media_info.audio_streams]
                chosen = (
                    args.audio_stream
                    if args.audio_stream is not None
                    else (indices[0] if len(indices) == 1 else None)
                )
                if chosen is None:
                    raise MediaError("MEDIA_INPUT")
                media_result = service.extract(
                    snapshot, chosen, args.media_output or args.root / "work/media"
                )
                print(
                    json.dumps(
                        {
                            "directory": str(media_result.directory),
                            "metadata": media_result.metadata,
                        },
                        ensure_ascii=False,
                        indent=2,
                    )
                )
            else:
                print(
                    json.dumps(
                        {
                            "media_info": snapshot.media_info.model_dump(mode="json"),
                            "source_fingerprint": snapshot.fingerprint,
                            "video_origin_seconds": snapshot.video_origin_seconds,
                        },
                        ensure_ascii=False,
                        indent=2,
                    )
                )
            return 0
        if args.check_config:
            from tool_translate.application.config_service import inspect_config

            print(
                json.dumps(
                    inspect_config(args.config or args.root / "config/app.json"),
                    ensure_ascii=False,
                    indent=2,
                )
            )
            return 0
        if args.check_workflow:
            from tool_translate.application.workflow_review import review_workflow

            print(json.dumps(review_workflow(), ensure_ascii=False, indent=2))
            return 0
        if args.validate_schema:
            from tool_translate.application.schema_review import inspect_schema_file

            result = inspect_schema_file(args.schema_kind, args.validate_schema)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0 if result["status"] == "VALID" else 2
        if args.check_environments:
            print(json.dumps(check_environments(args.root), ensure_ascii=False, indent=2))
            return 0
        # Keep Qt imports out of core and diagnostic CLI imports.
        from tool_translate.ui.desktop import run_desktop

        return run_desktop(args.smoke_ui)
    except KeyboardInterrupt:
        if args.translate_json:
            print("TRANSLATION_CANCELLED: Đã hủy; không lưu bản dịch dở dang.", file=sys.stderr)
            return 130
        print("ASR_CANCELLED: Đã hủy; không publish snapshot.", file=sys.stderr)
        return 130
    except (RuntimeError, OSError, ValueError, subprocess.SubprocessError) as error:
        from tool_translate.application.config_service import ConfigError
        from tool_translate.application.dubbing_service import DubbingError
        from tool_translate.infrastructure.asr_protocol import AsrError
        from tool_translate.infrastructure.media_process import MediaError
        from tool_translate.infrastructure.router_config import TranslationError

        if isinstance(error, (TranslationError, DubbingError)):
            print(str(error), file=sys.stderr)
            return 1

        code = (
            error.code if isinstance(error, (ConfigError, MediaError, AsrError)) else "SETUP_ERROR"
        )
        print(
            f"{code}: Kiểm tra cấu hình/môi trường theo README; chi tiết đầu vào đã ẩn.",
            file=sys.stderr,
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
