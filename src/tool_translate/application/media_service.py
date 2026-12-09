"""MP4 import/extraction use cases. No Qt/model imports or full project persistence."""

import hashlib
import json
import os
import threading
import uuid
import wave
from dataclasses import dataclass
from decimal import ROUND_CEILING, Decimal, InvalidOperation
from fractions import Fraction
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from tool_translate.domain.models import AudioMetadata, AudioStream, FileArtifact, MediaInfo
from tool_translate.infrastructure.media_process import MediaError, MediaProcessRunner


@dataclass(frozen=True)
class MediaSnapshot:
    path: Path
    fingerprint: str
    stat_signature: tuple[int, int, int, int]
    media_info: MediaInfo
    video_origin_seconds: str
    video_duration_seconds: str
    raw_probe: dict[str, Any]


@dataclass(frozen=True)
class ExtractedAudio:
    directory: Path
    artifact: FileArtifact
    metadata: dict[str, Any]


def _cancelled(cancel: threading.Event | None) -> None:
    if cancel is not None and cancel.is_set():
        raise MediaError("MEDIA_CANCELLED")


def _stat(path: Path) -> tuple[int, int, int, int]:
    try:
        info = path.stat()
        if not path.is_file():
            raise MediaError("MEDIA_INPUT")
        return info.st_size, info.st_mtime_ns, info.st_ctime_ns, info.st_ino
    except OSError:
        raise MediaError("MEDIA_INPUT") from None


def source_hash(path: Path, cancel: threading.Event | None = None) -> str:
    digest = hashlib.sha256()
    try:
        with path.open("rb") as stream:
            while chunk := stream.read(1024 * 1024):
                _cancelled(cancel)
                digest.update(chunk)
    except OSError:
        raise MediaError("MEDIA_INPUT") from None
    _cancelled(cancel)
    return digest.hexdigest()


def verify_source(snapshot: MediaSnapshot, cancel: threading.Event | None = None) -> None:
    before = _stat(snapshot.path)
    if (
        before != snapshot.stat_signature
        or source_hash(snapshot.path, cancel) != snapshot.fingerprint
    ):
        raise MediaError("MEDIA_SOURCE_CHANGED")
    if _stat(snapshot.path) != before:
        raise MediaError("MEDIA_SOURCE_CHANGED")


def _seconds(value: object) -> Decimal:
    try:
        number = Decimal(str(value))
        if not number.is_finite():
            raise ValueError
        return number
    except (ValueError, InvalidOperation):
        raise MediaError("MEDIA_INPUT") from None


class MediaService:
    def __init__(self, runner: MediaProcessRunner | None = None) -> None:
        self.runner = runner or MediaProcessRunner()

    def probe(self, path: Path, cancel: threading.Event | None = None) -> MediaSnapshot:
        path = path.resolve()
        if path.suffix.lower() != ".mp4":
            raise MediaError("MEDIA_INPUT")
        before = _stat(path)
        fingerprint = source_hash(path, cancel)
        response = self.runner.run(
            "ffprobe",
            ["-v", "error", "-show_format", "-show_streams", "-print_format", "json", str(path)],
            cancel=cancel,
        )
        try:
            raw = json.loads(response.stdout)
            streams = raw["streams"]
            videos = [
                s
                for s in streams
                if s.get("codec_type") == "video"
                and not s.get("disposition", {}).get("attached_pic", 0)
            ]
            audios = [s for s in streams if s.get("codec_type") == "audio"]
            if (
                len(videos) != 1
                or not audios
                or "mp4" not in raw["format"]["format_name"].split(",")
            ):
                raise MediaError("MEDIA_INPUT")
            video = videos[0]
            origin = _seconds(video.get("start_time", raw["format"].get("start_time", "0")))
            duration = (
                _seconds(video["duration"])
                if video.get("duration") is not None
                else _seconds(raw["format"]["duration"]) - origin
            )
            if duration <= 0 or duration > 300:
                raise MediaError("MEDIA_INPUT")  # media cap only; no model capability claim
            audio_streams = [
                AudioStream(
                    index=int(s["index"]),
                    sample_rate=int(s["sample_rate"]),
                    channels=int(s["channels"]),
                    codec=s.get("codec_name"),
                    offset_ms=round((_seconds(s.get("start_time", "0")) - origin) * 1000),
                )
                for s in audios
            ]
            fps_fraction = Fraction(video.get("avg_frame_rate", "0/1"))
            fps = float(fps_fraction) if fps_fraction > 0 else None
            info = MediaInfo(
                duration_ms=int((duration * 1000).to_integral_value(rounding=ROUND_CEILING)),
                fps=fps,
                width=int(video["width"]),
                height=int(video["height"]),
                codec=video.get("codec_name"),
                audio_streams=audio_streams,
            )
        except (
            KeyError,
            TypeError,
            ValueError,
            AttributeError,
            OverflowError,
            ZeroDivisionError,
            ValidationError,
        ):
            raise MediaError("MEDIA_INPUT") from None
        if before != _stat(path) or source_hash(path, cancel) != fingerprint:
            raise MediaError("MEDIA_SOURCE_CHANGED")
        return MediaSnapshot(path, fingerprint, before, info, str(origin), str(duration), raw)

    def extract(
        self,
        snapshot: MediaSnapshot,
        stream_index: int,
        output_root: Path,
        cancel: threading.Event | None = None,
    ) -> ExtractedAudio:
        if type(stream_index) is not int or stream_index not in {
            s.index for s in snapshot.media_info.audio_streams
        }:
            raise MediaError("MEDIA_INPUT")
        verify_source(snapshot, cancel)
        job_id = str(uuid.uuid4())
        staging = output_root.resolve() / (".staging-" + job_id)
        destination = output_root.resolve() / job_id
        sample_count = int(
            (_seconds(snapshot.video_duration_seconds) * 16000).to_integral_value(
                rounding=ROUND_CEILING
            )
        )
        committed = False
        try:
            staging.mkdir(parents=True, exist_ok=False)
            wav_path = staging / "audio.wav"
            # Copy absolute PTS, shift by VIDEO origin, let resampler pad/trim to t=0.
            filters = (
                f"asetpts=PTS-({snapshot.video_origin_seconds})/TB,"
                "aresample=16000:async=1:first_pts=0,apad,"
                f"atrim=end_sample={sample_count}"
            )
            self.runner.run(
                "ffmpeg",
                [
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-nostdin",
                    "-n",
                    "-copyts",
                    "-i",
                    str(snapshot.path),
                    "-map",
                    f"0:{stream_index}",
                    "-vn",
                    "-sn",
                    "-dn",
                    "-af",
                    filters,
                    "-ac",
                    "1",
                    "-ar",
                    "16000",
                    "-c:a",
                    "pcm_s16le",
                    "-map_metadata",
                    "-1",
                    "-f",
                    "wav",
                    str(wav_path),
                ],
                timeout=120,
                cancel=cancel,
            )
            try:
                with wave.open(str(wav_path), "rb") as audio:
                    if (
                        audio.getframerate(),
                        audio.getnchannels(),
                        audio.getsampwidth(),
                        audio.getcomptype(),
                        audio.getnframes(),
                    ) != (16000, 1, 2, "NONE", sample_count):
                        raise MediaError("MEDIA_WAV_INVALID")
                    read_count = 0
                    while block := audio.readframes(16000):
                        _cancelled(cancel)
                        read_count += len(block)
                    if read_count != sample_count * 2:
                        raise MediaError("MEDIA_WAV_INVALID")
            except (wave.Error, EOFError):
                raise MediaError("MEDIA_WAV_INVALID") from None
            artifact = FileArtifact(
                schema_version=1,
                id=str(uuid.uuid4()),
                kind="extracted_audio",
                input_hash=snapshot.fingerprint,
                relative_path="audio.wav",
                checksum=source_hash(wav_path, cancel),
                source_segment_id=None,
                input_revision=0,
                audio=AudioMetadata(
                    sample_rate=16000,
                    channels=1,
                    sample_count=sample_count,
                    duration_ms=sample_count * 1000 / 16000,
                ),
            )
            metadata = {
                "schema_version": 1,
                "job_id": job_id,
                "revision": 0,
                "source_fingerprint": snapshot.fingerprint,
                "selected_audio_stream": stream_index,
                "video_origin_seconds": snapshot.video_origin_seconds,
                "video_duration_seconds": snapshot.video_duration_seconds,
                "normalized_start_ms": 0,
                "source_offset_ms": 0,
                "mapping": "source_ms = normalized_sample_index * 1000 / 16000",
                "offset_applied_during_decode": True,
                "stage": "extract",
                "state": "succeeded",
                "artifact": artifact.model_dump(mode="json"),
            }
            for name, data in (("metadata.json", metadata), ("probe.raw.json", snapshot.raw_probe)):
                with (staging / name).open("w", encoding="utf-8") as stream:
                    json.dump(data, stream, ensure_ascii=False, allow_nan=False, indent=2)
                    stream.flush()
                    os.fsync(stream.fileno())
            with wav_path.open("rb+") as stream:
                os.fsync(stream.fileno())
            verify_source(snapshot, cancel)
            _cancelled(cancel)
            os.replace(staging, destination)  # unique completed directory; no user file overwritten
            committed = True
            return ExtractedAudio(destination, artifact, metadata)
        except OSError:
            raise MediaError("MEDIA_STORAGE") from None
        finally:
            if not committed and staging.exists():
                # Only files owned by this operation; no recursive/path-composed deletion.
                for name in ("audio.wav", "metadata.json", "probe.raw.json"):
                    (staging / name).unlink(missing_ok=True)
                staging.rmdir()
