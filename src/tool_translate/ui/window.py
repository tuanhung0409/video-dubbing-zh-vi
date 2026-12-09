"""Desktop ASR viewer/export plus existing contract diagnostics."""

import json
from pathlib import Path

from PySide6.QtCore import QTimer
from PySide6.QtGui import QCloseEvent
from PySide6.QtWidgets import (
    QComboBox,
    QFileDialog,
    QLabel,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from tool_translate.application.bootstrap import FoundationInfo
from tool_translate.application.config_service import ConfigError
from tool_translate.application.schema_review import inspect_schema_file
from tool_translate.application.workflow_review import review_workflow
from tool_translate.infrastructure.runtime import workspace_root
from tool_translate.ui.config_dialog import ConfigDialog
from tool_translate.ui.media_panel import MediaPanel


class MainWindow(QMainWindow):
    def __init__(self, info: FoundationInfo) -> None:
        super().__init__()
        self.setWindowTitle(f"{info.title} · {info.version}")
        self.setMinimumSize(680, 580)
        self.resize(1100, 850)
        body = QWidget()
        layout = QVBoxLayout(body)
        layout.setContentsMargins(20, 16, 20, 16)
        layout.setSpacing(8)
        title = QLabel(info.title)
        title.setObjectName("title")
        layout.addWidget(title)
        badge = QLabel("VIDEO → ASR → DỊCH → OMNIVOICE → WAV / MP4")
        badge.setObjectName("badge")
        layout.addWidget(badge)
        summary = QLabel("Nhận dạng lời Trung, dịch tiếng Việt qua 9Router và lưu JSON")
        summary.setObjectName("summary")
        layout.addWidget(summary)
        next_step = QLabel(
            "MP4 ≤180s (provisional, đã đo ~156s) · RTX 2060 · một job · kết quả read-only."
        )
        next_step.setWordWrap(True)
        layout.addWidget(next_step)
        limits = QLabel("Bản phát triển · Chưa nghiệm thu chất lượng ASR/TTS hoặc cổng G0.")
        limits.setWordWrap(True)
        limits.setObjectName("limits")
        layout.addWidget(limits)
        self.media_panel = MediaPanel()
        layout.addWidget(self.media_panel)
        self.media_panel.status_changed.connect(self.statusBar().showMessage)
        self.schema_kind = QComboBox()
        self.schema_kind.addItems(
            [
                "asr_snapshot",
                "translation_snapshot",
                "app_config",
                "project",
                "segment",
                "tts_raw",
                "aligned_audio",
                "file_artifact",
                "timing",
                "job",
                "export",
                "execution",
            ]
        )
        layout.addWidget(self.schema_kind)
        schema_button = QPushButton("Kiểm tra file schema JSON (T007)")
        schema_button.clicked.connect(self.review_schema)
        layout.addWidget(schema_button)
        workflow_button = QPushButton("Kiểm quy tắc trạng thái (T008)")
        workflow_button.clicked.connect(self.review_workflow)
        layout.addWidget(workflow_button)
        config_button = QPushButton("Cấu hình ứng dụng (T009)")
        config_button.clicked.connect(self.review_config)
        layout.addWidget(config_button)
        layout.addStretch()
        close = QPushButton("Đóng ứng dụng")
        close.clicked.connect(self.close)
        layout.addWidget(close)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setWidget(body)
        self.setCentralWidget(scroll)
        self.statusBar().showMessage("Sẵn sàng · Chưa có tác vụ xử lý")
        self.setStyleSheet("""
            QMainWindow, QWidget { background: #151e2e; color: #e5edf8; }
            QLabel { font-size: 14px; }
            QLabel#title { font-size: 26px; font-weight: 600; }
            QLabel#badge { color: #70d6c5; font-size: 12px; }
            QLabel#summary { font-size: 20px; }
            QLabel#limits { color: #efc77d; }
            QPushButton { background: #284763; border: 1px solid #416987;
                border-radius: 6px; padding: 8px; min-height: 24px; font-size: 14px; }
            QPushButton:hover { background: #365c7e; }
            QPushButton:disabled { background: #1b293b; color: #8995a6; border-color: #303e50; }
            QTableWidget, QPlainTextEdit { background: #101827; color: #e5edf8; }
            QHeaderView::section { background: #284763; padding: 6px; }
            QProgressBar { border: 1px solid #416987; text-align: center; }
            QProgressBar::chunk { background: #328579; }
            QStatusBar { color: #a7b8ce; }
        """)

    def review_schema(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Chọn JSON để kiểm schema", "docs/schema/examples", "JSON (*.json)"
        )
        if not path:
            return
        self.review_schema_path(Path(path))

    def review_schema_path(self, path: Path) -> None:
        result = inspect_schema_file(self.schema_kind.currentText(), path)
        if result["status"] == "VALID":
            QMessageBox.information(
                self,
                "Schema hợp lệ",
                (
                    "PASS cấu trúc dữ liệu. Chưa xác minh file media/audio/model "
                    "hoặc chất lượng. Không mở/lưu project."
                ),
            )
        else:
            QMessageBox.warning(
                self,
                "Schema không hợp lệ",
                json.dumps(result["issues"], ensure_ascii=False, indent=2),
            )

    def review_workflow(self) -> None:
        result = review_workflow()
        dialog = QMessageBox(self)
        dialog.setWindowTitle("T008 · Kiểm contract trạng thái")
        summary = {
            "completed": result["completed"]["job"]["state"],
            "warning_job": result["warning_at_100_percent"]["job"],
            "cancelled_restart": result["cancelled_restart"],
            "resume": result["resume"]["job"]["state"],
            "child_failure": result["child_failure"]["job"]["state"],
        }
        summary["warning_job"] = {
            key: summary["warning_job"][key] for key in ("state", "progress", "warnings")
        }
        dialog.setText(
            str(result["scope"]) + "\n" + json.dumps(summary, ensure_ascii=False, indent=2)
        )
        dialog.setDetailedText(json.dumps(result, ensure_ascii=False, indent=2))
        dialog.exec()

    def review_config(self) -> None:
        try:
            dialog = ConfigDialog(workspace_root() / "config/app.json")
            if dialog.exec():
                self.statusBar().showMessage("Đã lưu cấu hình app; chưa gọi API dịch.")
        except ConfigError:
            QMessageBox.warning(
                self,
                "Cấu hình không hợp lệ",
                "CONFIG_READ: Kiểm tra config/app.json theo docs/configuration.md.",
            )

    def closeEvent(self, event: QCloseEvent) -> None:
        if self.media_panel.busy():
            self.media_panel.cancel()
            event.ignore()
            QTimer.singleShot(100, self.close)
        else:
            event.accept()
