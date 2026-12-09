"""Desktop read-only ASR flow. All media/model/file work runs outside the Qt UI thread."""

import threading
from pathlib import Path
from typing import Any

from PySide6.QtCore import QElapsedTimer, Qt, QThread, QTimer, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from tool_translate.application.asr_export import save_asr_json
from tool_translate.application.asr_service import AsrService, ImmutableAsrResult
from tool_translate.application.dubbing_service import (
    DubbingError,
    DubbingInput,
    DubbingResult,
    DubbingService,
)
from tool_translate.application.media_service import ExtractedAudio, MediaService, MediaSnapshot
from tool_translate.application.translation_service import (
    ImmutableTranslationResult,
    TranslationService,
    save_translation_json,
)
from tool_translate.infrastructure.asr_protocol import AsrError
from tool_translate.infrastructure.media_process import MediaError
from tool_translate.infrastructure.router_config import TranslationError
from tool_translate.infrastructure.runtime import workspace_root

ERRORS = {
    "ASR_ALIGNMENT": "Timestamp chữ/từ thiếu hoặc không khớp; không xuất cue giả. Xem raw.",
    "MEDIA_TIMEOUT": "Process quá thời gian; nạp model có thể chậm. Đóng app nặng rồi chạy lại.",
    "ASR_ENVIRONMENT": "Thiếu .venv-asr. Xem hướng dẫn setup.",
    "ASR_MODEL": "Model/lock không hợp lệ; kiểm model đã pin.",
    "ASR_CUDA": "CUDA không sẵn sàng; demo chưa hỗ trợ CPU fallback.",
    "ASR_RESOURCE": "Thiếu RAM/VRAM hoặc vượt budget; đóng ứng dụng nặng rồi chạy lại.",
    "ASR_OOM": "Hết bộ nhớ GPU; đóng ứng dụng dùng GPU rồi chạy lại.",
    "ASR_DURATION_LIMIT": "Demo ASR giới hạn 180 giây, mới đo video khoảng 156 giây.",
    "ASR_BUSY": "Đã có job ASR khác trong dự án.",
    "ASR_STALE": "Nguồn/revision đã đổi; chọn video lại, không nhận kết quả cũ.",
    "ASR_CANCELLED": "Đã hủy ASR; không có snapshot để lưu.",
    "EXPORT_CANCELLED": "Đã hủy lưu; file JSON cũ giữ nguyên.",
    "EXPORT_WRITE": "Không ghi được JSON; kiểm quyền/dung lượng/đường dẫn. File cũ giữ nguyên.",
    "EXPORT_ARTIFACT": "Raw thiếu, sai checksum hoặc xung đột; không lưu JSON.",
    "EXPORT_PATH": "Đường dẫn JSON không hợp lệ; chọn thư mục thật, không qua liên kết.",
    "EXPORT_LAYOUT": "Raw layout cũ; chạy lại ASR để lưu bundle mới.",
    "ASR_PRIVATE_DATA": "Phát hiện dữ liệu riêng/secret; kết quả bị chặn.",
}


class MediaThread(QThread):
    result_ready = Signal(object, int)
    error_ready = Signal(str)
    progress_ready = Signal(object)

    def __init__(
        self,
        source: Path
        | MediaSnapshot
        | ImmutableAsrResult
        | ImmutableTranslationResult
        | DubbingInput,
        stream_index: int | None,
        output_root: Path,
        cancel: threading.Event,
        revision: int = 0,
        action: str = "media",
    ) -> None:
        super().__init__()
        self.source, self.stream_index = source, stream_index
        self.output_root, self.cancel = output_root, cancel
        self.revision, self.action = revision, action

    def run(self) -> None:
        try:
            result: (
                MediaSnapshot
                | ExtractedAudio
                | ImmutableAsrResult
                | ImmutableTranslationResult
                | Path
                | DubbingResult
            )
            if self.action == "dub":
                assert isinstance(self.source, DubbingInput)
                result = DubbingService().run(
                    self.source, self.output_root, self.cancel, self.progress_ready.emit
                )
            elif self.action == "translate":
                assert isinstance(self.source, ImmutableAsrResult)
                result = TranslationService().run(
                    self.source, self.cancel, self.progress_ready.emit
                )
            elif self.action == "save_translation":
                assert isinstance(self.source, ImmutableTranslationResult)
                result = save_translation_json(self.source, self.output_root, self.cancel)
            elif self.action == "save":
                assert isinstance(self.source, ImmutableAsrResult)
                result = save_asr_json(self.source, self.output_root, self.cancel)
            elif self.action == "asr":
                assert isinstance(self.source, MediaSnapshot)
                result = AsrService().run(
                    self.source.path,
                    self.output_root,
                    stream=self.stream_index,
                    revision=self.revision,
                    cancel=self.cancel,
                    progress=self.progress_ready.emit,
                    expected_source_fingerprint=self.source.fingerprint,
                )
            elif isinstance(self.source, Path):
                result = MediaService().probe(self.source, self.cancel)
            else:
                assert isinstance(self.source, MediaSnapshot) and self.stream_index is not None
                result = MediaService().extract(
                    self.source, self.stream_index, self.output_root, self.cancel
                )
            self.result_ready.emit(result, self.revision)
        except (TranslationError, DubbingError) as error:
            self.error_ready.emit(str(error))
        except MediaError as error:
            self.error_ready.emit(
                error.code + ": " + ERRORS[error.code] if error.code in ERRORS else str(error)
            )
        except AsrError as error:
            self.error_ready.emit(
                error.code
                + ": "
                + ERRORS.get(error.code, "Job thất bại; chạy lại với nguồn hợp lệ.")
            )
        except Exception:
            code = (
                "DUB_OUTPUT"
                if self.action == "dub"
                else "EXPORT_WRITE"
                if self.action in {"save", "save_translation"}
                else "TRANSLATION_FAILURE"
                if self.action == "translate"
                else "ASR_FAILURE"
            )
            self.error_ready.emit(
                code + ": " + ERRORS.get(code, "Lỗi xử lý; chi tiết riêng đã ẩn.")
            )


class MediaPanel(QWidget):
    status_changed = Signal(str)

    def __init__(self) -> None:
        super().__init__()
        self.snapshot: MediaSnapshot | None = None
        self.extracted: ExtractedAudio | None = None
        self.asr_result: ImmutableAsrResult | None = None
        self.translation_result: ImmutableTranslationResult | None = None
        self.dubbing_result: DubbingResult | None = None
        self.saved_path: Path | None = None
        self.worker: MediaThread | None = None
        self.cancel_token = threading.Event()
        self.revision = 0
        self.last_error = ""
        self.output_root = workspace_root() / "work/media"
        self.asr_output_root = workspace_root() / "work/asr-output"
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        self.browse = QPushButton("Chọn video MP4…")
        self.browse.clicked.connect(self.choose_source)
        layout.addWidget(self.browse)
        self.info = QLabel("Chọn video local để chạy ASR. Không cần Gemini key.")
        self.info.setTextFormat(Qt.TextFormat.PlainText)
        self.info.setWordWrap(True)
        layout.addWidget(self.info)
        self.tracks = QComboBox()
        self.tracks.currentIndexChanged.connect(self.track_changed)
        layout.addWidget(self.tracks)
        controls = QHBoxLayout()
        self.asr_button = QPushButton("Chạy ASR")
        self.asr_button.clicked.connect(self.process_asr)
        controls.addWidget(self.asr_button)
        self.translate_button = QPushButton("Dịch Trung → Việt")
        self.translate_button.clicked.connect(self.process_translation)
        controls.addWidget(self.translate_button)
        self.cancel_button = QPushButton("Hủy")
        self.cancel_button.clicked.connect(self.cancel)
        controls.addWidget(self.cancel_button)
        self.save_button = QPushButton("Save JSON…")
        self.save_button.clicked.connect(self.save_json)
        controls.addWidget(self.save_button)
        self.folder_button = QPushButton("Mở thư mục JSON")
        self.folder_button.clicked.connect(self.open_json_folder)
        controls.addWidget(self.folder_button)
        layout.addLayout(controls)
        dubbing_controls = QHBoxLayout()
        self.dub_button = QPushButton("Tạo audio + video · OmniVoice…")
        self.dub_button.clicked.connect(self.process_dubbing)
        dubbing_controls.addWidget(self.dub_button)
        dubbing_controls.addWidget(QLabel("Tiếng gốc (dB):"))
        self.original_gain = QDoubleSpinBox()
        self.original_gain.setRange(-60, 0)
        self.original_gain.setValue(-18)
        dubbing_controls.addWidget(self.original_gain)
        dubbing_controls.addWidget(QLabel("Giọng Việt (dB):"))
        self.vietnamese_gain = QDoubleSpinBox()
        self.vietnamese_gain.setRange(-12, 6)
        self.vietnamese_gain.setValue(0)
        dubbing_controls.addWidget(self.vietnamese_gain)
        self.dub_folder_button = QPushButton("Mở kết quả audio/video")
        self.dub_folder_button.clicked.connect(self.open_dubbing_folder)
        dubbing_controls.addWidget(self.dub_folder_button)
        layout.addLayout(dubbing_controls)
        self.translation_info = QLabel(
            "Dịch qua 9Router: điền URL, model và key trong .env. "
            "Bấm Dịch để gửi lời Trung tới API đã cấu hình."
        )
        self.translation_info.setWordWrap(True)
        layout.addWidget(self.translation_info)
        self.progress = QProgressBar()
        self.progress.setRange(0, 1)
        self.progress.setValue(0)
        layout.addWidget(self.progress)
        self.elapsed_clock = QElapsedTimer()
        self.elapsed_label = QLabel("Chưa chạy job.")
        layout.addWidget(self.elapsed_label)
        self.elapsed_timer = QTimer(self)
        self.elapsed_timer.timeout.connect(self.update_elapsed)
        self.status = QLabel("Sẵn sàng · Demo MP4 ≤180s; cue dùng alignment CTC, cần kiểm duyệt.")
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.result_label = QLabel("Chưa có snapshot ASR.")
        self.result_label.setTextFormat(Qt.TextFormat.PlainText)
        self.result_label.setWordWrap(True)
        self.result_label.setMinimumHeight(48)
        layout.addWidget(self.result_label)
        self.table = QTableWidget(0, 7)
        self.table.setHorizontalHeaderLabels(
            [
                "Start (ms)",
                "End (ms)",
                "Text Trung",
                "Stable ID",
                "Timing / status",
                "Warnings",
                "Bản dịch Việt",
            ]
        )
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setSortingEnabled(False)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.table.setColumnWidth(0, 90)
        self.table.setColumnWidth(1, 90)
        self.table.setColumnWidth(2, 430)
        self.table.setColumnWidth(3, 280)
        self.table.setColumnWidth(6, 430)
        self.table.horizontalHeader().moveSection(6, 3)
        self.json_viewer = QPlainTextEdit()
        self.json_viewer.setReadOnly(True)
        self.json_viewer.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        tabs = QTabWidget()
        tabs.addTab(self.table, "Transcript · ms")
        tabs.addTab(self.json_viewer, "JSON · read-only")
        tabs.setMinimumHeight(320)
        layout.addWidget(tabs)
        # Existing extraction tool stays available for diagnostic media checks.
        diagnostics = QHBoxLayout()
        self.extract_button = QPushButton("Tách WAV mono 16 kHz")
        self.extract_button.clicked.connect(self.extract)
        diagnostics.addWidget(self.extract_button)
        self.output_button = QPushButton("Mở thư mục WAV")
        self.output_button.clicked.connect(self.open_output)
        diagnostics.addWidget(self.output_button)
        layout.addLayout(diagnostics)
        self.refresh_controls()

    def update_elapsed(self) -> None:
        if self.worker is not None:
            self.elapsed_label.setText(
                f"Stage: {self.worker.action} · elapsed {self.elapsed_clock.elapsed() / 1000:.1f}s"
            )

    def set_status(self, text: str) -> None:
        self.status.setText(text)
        self.status_changed.emit(text)

    def busy(self) -> bool:
        return self.worker is not None

    def clear_result(self) -> None:
        self.asr_result, self.saved_path = None, None
        self.translation_result = None
        self.dubbing_result = None
        self.table.setRowCount(0)
        self.json_viewer.clear()
        self.result_label.setText("Chưa có snapshot cho nguồn/track/job hiện tại.")
        self.refresh_controls()

    def refresh_controls(self) -> None:
        idle = not self.busy()
        selected = self.snapshot is not None and self.tracks.currentData() is not None
        self.browse.setEnabled(idle)
        self.tracks.setEnabled(idle and self.snapshot is not None)
        self.extract_button.setEnabled(idle and selected)
        self.asr_button.setEnabled(
            idle
            and selected
            and self.snapshot is not None
            and self.snapshot.media_info.duration_ms <= 180000
        )
        self.cancel_button.setEnabled(not idle and not self.cancel_token.is_set())
        self.translate_button.setEnabled(
            idle and self.asr_result is not None and bool(self.asr_result.document().segments)
        )
        self.save_button.setEnabled(idle and self.asr_result is not None)
        self.folder_button.setEnabled(idle and self.saved_path is not None)
        self.output_button.setEnabled(idle and self.extracted is not None)
        self.dub_button.setEnabled(idle and self.translation_result is not None and selected)
        self.original_gain.setEnabled(idle)
        self.vietnamese_gain.setEnabled(idle)
        self.dub_folder_button.setEnabled(idle and self.dubbing_result is not None)

    def choose_source(self) -> None:
        if self.busy():
            return
        path, _ = QFileDialog.getOpenFileName(self, "Chọn video MP4", "", "MP4 (*.mp4)")
        if path:
            self.select_path(Path(path))

    def select_path(self, path: Path) -> None:
        if self.busy():
            return
        self.revision += 1
        self.snapshot, self.extracted = None, None
        self.tracks.blockSignals(True)
        self.tracks.clear()
        self.tracks.blockSignals(False)
        self.clear_result()
        self.info.setText(path.name)
        self.start(path, None)

    def start(
        self,
        source: Path
        | MediaSnapshot
        | ImmutableAsrResult
        | ImmutableTranslationResult
        | DubbingInput,
        stream_index: int | None,
        action: str = "media",
        target: Path | None = None,
    ) -> None:
        if self.busy():
            return
        self.cancel_token = threading.Event()
        self.last_error = ""
        self.progress.setRange(0, 0)
        output = target or (self.asr_output_root if action == "asr" else self.output_root)
        self.worker = MediaThread(
            source, stream_index, output, self.cancel_token, self.revision, action
        )
        self.worker.result_ready.connect(self.on_result)
        self.worker.error_ready.connect(self.on_error)
        self.worker.progress_ready.connect(self.on_progress)
        self.worker.finished.connect(self.on_finished)
        self.refresh_controls()
        self.set_status(
            {
                "asr": "Đang kiểm nguồn/tách audio trước khi nạp model…",
                "save": "Đang kiểm raw/checksum và lưu JSON…",
                "translate": "Đang đọc .env và dịch lời Trung qua 9Router…",
                "save_translation": "Đang lưu bản dịch Trung–Việt và raw ASR…",
                "dub": "Đang kiểm nguồn, model OmniVoice và chuẩn bị audio/video…",
            }.get(
                action, "Đang kiểm nguồn/probe…" if isinstance(source, Path) else "Đang tách WAV…"
            )
        )
        self.elapsed_clock.start()
        self.elapsed_timer.start(250)
        self.update_elapsed()
        self.worker.start()

    def on_progress(self, event: dict[str, Any]) -> None:
        if self.worker is not None and self.worker.action == "dub":
            if self.cancel_token.is_set():
                return
            if event.get("event") == "loading":
                self.set_status("Đang nạp OmniVoice trong worker TTS riêng…")
            elif event.get("stage") == "mix":
                self.set_status("Đang trộn lời Việt, hạ tiếng gốc và ghép MP4…")
            elif "done" in event:
                self.progress.setRange(0, event["total"])
                self.progress.setValue(event["done"])
                label = "Sinh giọng Việt" if event["stage"] == "tts" else "Căn audio"
                self.set_status(f"{label}: {event['done']}/{event['total']} đơn vị đọc…")
            return
        if self.worker is not None and self.worker.action == "translate":
            if not self.cancel_token.is_set():
                self.progress.setRange(0, event["total"])
                self.progress.setValue(event["done"])
                self.set_status(f"Đã dịch {event['done']}/{event['total']} cụm; đang kiểm kết quả…")
            return
        if self.worker is None or self.worker.action != "asr" or self.cancel_token.is_set():
            return
        if self.snapshot is None or (
            event["revision"] != self.revision or event["source_hash"] != self.snapshot.fingerprint
        ):
            self.cancel_token.set()
            self.on_error("ASR_STALE: Không nhận progress khác source/revision.")
            return
        if event["event"] == "progress":
            self.progress.setRange(0, event["total"])
            self.progress.setValue(event["done"])
            self.set_status(
                f"ASR: {event['done']}/{event['total']} cửa sổ đã xử lý · chưa công bố JSON."
            )
        elif event["event"] == "loading":
            self.set_status(
                "Đang nạp FSMN-VAD/SenseVoice vào worker CUDA… Có thể mất khoảng 1–2 phút."
            )
        elif event["event"] == "result":
            self.set_status("Inference xong; đang kiểm source, raw và snapshot trước khi hiển thị…")

    def on_result(self, result: object, revision: int = 0) -> None:
        if revision != self.revision:
            self.on_error("ASR_STALE: Revision khác; không công bố kết quả.")
            return
        if self.cancel_token.is_set() and not isinstance(result, Path):
            self.on_error("ASR_CANCELLED: Đã hủy; không nhận kết quả đến muộn.")
            return
        if isinstance(result, MediaSnapshot):
            self.snapshot = result
            media = result.media_info
            self.info.setText(
                f"{result.path.name} · {media.duration_ms / 1000:.3f}s · "
                f"{media.width}×{media.height} · {media.codec} · SHA {result.fingerprint[:12]}"
            )
            self.tracks.blockSignals(True)
            self.tracks.clear()
            if len(media.audio_streams) > 1:
                self.tracks.addItem("Chọn audio track…", None)
            for track in media.audio_streams:
                self.tracks.addItem(
                    f"Stream {track.index} · {track.codec} · {track.sample_rate}Hz · "
                    f"{track.channels} kênh · offset {track.offset_ms}ms",
                    track.index,
                )
            self.tracks.blockSignals(False)
            self.set_status(
                "Nguồn hợp lệ. Bấm Chạy ASR; audio được tách tự động."
                if media.duration_ms <= 180000
                else "Nguồn hợp lệ cho media; quá cap demo ASR 180s."
            )
        elif isinstance(result, ExtractedAudio):
            self.extracted = result
            audio = result.artifact.audio
            assert audio is not None
            self.set_status(f"Đã tách WAV · {audio.sample_count} frames · mono16k PCM16.")
        elif isinstance(result, DubbingResult):
            if (
                self.snapshot is None
                or result.source_fingerprint != self.snapshot.fingerprint
                or result.input_revision != self.revision
            ):
                self.on_error("DUB_SOURCE: Nguồn đã đổi; không nhận output cũ.")
                return
            self.dubbing_result = result
            self.set_status(
                "Đã tạo vietnamese_audio.wav, mixed_audio.wav và dubbed_video.mp4. "
                "Bấm Mở kết quả audio/video để nghe kiểm."
            )
        elif isinstance(result, ImmutableTranslationResult):
            if self.asr_result is None or result.source != self.asr_result:
                self.on_error("TRANSLATION_STALE: Bản dịch khác snapshot hiện tại.")
                return
            translated = result.document()
            self.translation_result = result
            self.dubbing_result = None
            self.saved_path = None
            self.json_viewer.setPlainText(result.payload)
            for row, segment in enumerate(translated.segments):
                item = QTableWidgetItem(segment.translated_text or "")
                item.setToolTip(segment.translated_text or "")
                item.setData(Qt.ItemDataRole.UserRole, segment.id)
                self.table.setItem(row, 6, item)
            self.result_label.setText(
                f"Đã dịch {len(translated.segments)} cụm · 9Router · "
                f"{translated.model} · cần kiểm duyệt"
            )
            self.set_status("Dịch xong. Xem cột Bản dịch Việt và bấm Save JSON để lưu Trung–Việt.")
            first_item = self.table.item(0, 6)
            if first_item is not None:
                self.table.scrollToItem(first_item)
        elif isinstance(result, ImmutableAsrResult):
            document = result.document()
            if self.snapshot is None or (
                document.source_fingerprint != self.snapshot.fingerprint
                or document.input_revision != self.revision
                or document.audio_stream != self.tracks.currentData()
            ):
                self.on_error("ASR_STALE: Snapshot khác nguồn/track/revision; không công bố.")
                return
            self.asr_result = result
            self.json_viewer.setPlainText(result.payload)
            self.table.setRowCount(len(document.segments))
            for row, segment in enumerate(document.segments):
                values = [
                    str(segment.start_ms),
                    str(segment.end_ms),
                    segment.original_text or "",
                    segment.id,
                    segment.timing_source + " / " + segment.status,
                    ", ".join(segment.warnings),
                    "",
                ]
                for column, value in enumerate(values):
                    item = QTableWidgetItem(value)
                    item.setToolTip(value)
                    item.setData(Qt.ItemDataRole.UserRole, segment.id)
                    self.table.setItem(row, column, item)
            self.result_label.setText(
                f"{document.status} · job {document.job_id} · revision {document.input_revision} · "
                f"{len(document.segments)} cụm phụ đề\nWarnings: {', '.join(document.warnings)}"
            )
            self.set_status(
                "needs_review · Cue theo chữ/từ CTC; cần kiểm text và biên. Có thể xem/lưu JSON."
                if document.segments
                else "no_speech · Không có transcript; segments=[] và NO_SPEECH. Có thể lưu JSON."
            )
        elif isinstance(result, Path):
            self.saved_path = result
            self.set_status("Đã lưu JSON và raw cùng snapshot. Dùng Mở thư mục JSON để xem file.")

    def on_error(self, message: str) -> None:
        self.last_error = message
        if message.startswith("ASR_STALE") or (
            self.worker is not None and self.worker.action == "asr"
        ):
            self.clear_result()
        state = (
            "cancelled"
            if "CANCELLED" in message.split(":", 1)[0]
            else "stale"
            if message.startswith("ASR_STALE")
            else "failed"
        )
        self.set_status(f"{state} · {message}")

    def on_finished(self) -> None:
        if self.sender() is not self.worker:
            return
        assert self.worker is not None
        self.update_elapsed()
        self.elapsed_timer.stop()
        self.worker.deleteLater()
        self.worker = None
        self.progress.setRange(0, 1)
        self.progress.setValue(1 if self.asr_result is not None and not self.last_error else 0)
        self.refresh_controls()

    def track_changed(self) -> None:
        if not self.busy():
            self.revision += 1
            self.extracted = None
            self.clear_result()
            if self.snapshot is not None:
                self.set_status("Track đã đổi; kết quả cũ đã xóa. Chọn track rồi chạy ASR.")
        self.refresh_controls()

    def process_asr(self) -> None:
        if not self.asr_button.isEnabled() or self.snapshot is None:
            return
        self.clear_result()
        self.start(self.snapshot, int(self.tracks.currentData()), "asr")

    def save_json(self) -> None:
        if self.busy() or self.asr_result is None:
            return
        translated = self.translation_result is not None
        path, _ = QFileDialog.getSaveFileName(
            self,
            "Lưu JSON Trung–Việt và raw" if translated else "Lưu JSON và raw của snapshot ASR",
            "translation-vi.json" if translated else "asr-result.json",
            "JSON (*.json)",
        )
        if path:
            if not Path(path).suffix:
                path += ".json"
            if self.translation_result is not None:
                self.start(self.translation_result, None, "save_translation", Path(path))
            else:
                self.start(self.asr_result, None, "save", Path(path))

    def process_translation(self) -> None:
        if self.busy() or self.asr_result is None or not self.translate_button.isEnabled():
            return
        self.start(self.asr_result, None, "translate")

    def extract(self) -> None:
        if self.busy() or self.snapshot is None or self.tracks.currentData() is None:
            return
        self.extracted = None
        self.start(self.snapshot, int(self.tracks.currentData()))

    def process_dubbing(self) -> None:
        if self.busy() or self.snapshot is None or self.translation_result is None:
            return
        folder = QFileDialog.getExistingDirectory(self, "Chọn thư mục xuất WAV và MP4")
        if folder:
            source = DubbingInput(
                self.snapshot,
                self.translation_result,
                self.original_gain.value(),
                self.vietnamese_gain.value(),
            )
            self.start(source, None, "dub", Path(folder))

    def open_dubbing_folder(self) -> None:
        if self.dubbing_result is not None:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.dubbing_result.directory)))

    def cancel(self) -> None:
        if not self.busy():
            return
        self.cancel_token.set()
        self.set_status("Đang hủy process/thao tác thuộc job này…")
        self.cancel_button.setEnabled(False)

    def open_output(self) -> None:
        if self.extracted is not None:
            if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.extracted.directory))):
                self.set_status("FOLDER_OPEN: Windows không mở được thư mục WAV.")

    def open_json_folder(self) -> None:
        if self.saved_path is not None:
            if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.saved_path.parent))):
                self.set_status("FOLDER_OPEN: Windows không mở được thư mục JSON; mở thủ công.")
