"""Public settings editor. Key values are never accepted or displayed here."""

import json
from pathlib import Path

from pydantic import ValidationError
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QSpinBox,
    QVBoxLayout,
)

from tool_translate.application.config_service import (
    ConfigError,
    read_config,
    translation_readiness,
    write_config,
)
from tool_translate.domain.configuration import AppConfig, TranslationConfig


class ConfigDialog(QDialog):
    def __init__(self, path: Path) -> None:
        super().__init__()
        self.path = path
        self.config = read_config(path)
        self.setWindowTitle("T009 · Cấu hình ứng dụng")
        self.resize(580, 430)
        layout = QVBoxLayout(self)
        router_note = QLabel(
            "9Router: cấu hình trong .env (ROUTER_BASE_URL, ROUTER_MODEL, ROUTER_API_KEY). "
            "Các ô dưới chỉ dành cho cấu hình Gemini/OpenRouter cũ."
        )
        router_note.setWordWrap(True)
        layout.addWidget(router_note)
        form = QFormLayout()
        self.provider = QComboBox()
        self.provider.addItems(["gemini", "openrouter"])
        self.provider.setCurrentText(self.config.translation.provider)
        self.model = QLineEdit(self.config.translation.translation_model or "")
        self.model.setPlaceholderText("Chưa chọn; nhập model ID khi adapter đã kiểm chứng")
        self.timeout = QSpinBox()
        self.timeout.setRange(1, 600)
        self.timeout.setValue(self.config.translation.timeout_seconds)
        self.concurrency = QSpinBox()
        self.concurrency.setRange(1, 4)
        self.concurrency.setValue(self.config.translation.concurrency)
        form.addRow("Provider", self.provider)
        form.addRow("Model ID", self.model)
        form.addRow("Timeout (giây)", self.timeout)
        form.addRow("Concurrency API", self.concurrency)
        layout.addLayout(form)
        self.readiness = QLabel()
        self.readiness.setWordWrap(True)
        layout.addWidget(self.readiness)
        note = QLabel(
            "Key đọc từ GEMINI_API_KEY / OPENROUTER_API_KEY của tiến trình. "
            "Không nhập key vào Model ID. ASR local không cần key.\n"
            "Preserve ON; một heavy worker. Timing mặc định 0.85 / 1.15 / 1.25, "
            "tối đa 2 vòng rút gọn; ngưỡng chưa nghiệm thu nghe.\n"
            "Lưu chỉ đổi cấu hình mặc định app; không sửa project đang có. "
            "Chưa gọi API hoặc xác minh model/key."
        )
        note.setWordWrap(True)
        layout.addWidget(note)
        self.buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel
        )
        self.buttons.accepted.connect(self.save)
        self.buttons.rejected.connect(self.reject)
        layout.addWidget(self.buttons)
        self.provider.currentTextChanged.connect(self.show_readiness)
        self.show_readiness()

    def show_readiness(self) -> None:
        selected = TranslationConfig(provider=self.provider.currentText())  # type: ignore[arg-type]
        status = translation_readiness(selected)
        self.readiness.setText(
            "Key: " + str(status["key_status"]) + "; chưa kiểm API. Thiếu key/model chỉ chặn dịch."
        )

    def save(self) -> None:
        try:
            data = self.config.model_dump(mode="json")
            data["translation"] = {
                "provider": self.provider.currentText(),
                "translation_model": self.model.text() or None,
                "timeout_seconds": self.timeout.value(),
                "concurrency": self.concurrency.value(),
            }
            config = AppConfig.model_validate(data)
            write_config(self.path, config)
            self.config = config
        except (ValidationError, ConfigError):
            QMessageBox.warning(
                self,
                "Không lưu được",
                "CONFIG_INVALID: Kiểm tra model ID, "
                "quyền lưu và cấu hình; không đặt API key trong settings.",
            )
            return
        self.accept()

    def evidence(self) -> str:
        return json.dumps(translation_readiness(self.config.translation), ensure_ascii=False)
