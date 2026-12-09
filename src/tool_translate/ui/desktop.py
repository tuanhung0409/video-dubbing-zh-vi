"""Qt event-loop entry and a bounded, visible window smoke check."""

import json
import sys
from pathlib import Path

from PySide6 import __version__ as pyside_version
from PySide6.QtCore import QTimer, qVersion
from PySide6.QtWidgets import QApplication

from tool_translate.application.bootstrap import foundation_info
from tool_translate.ui.window import MainWindow


def run_desktop(smoke_report: Path | None = None) -> int:
    app = QApplication([sys.argv[0]])
    app.setApplicationName("Tool Translate")
    app.setOrganizationName("ToolTranslate")
    window = MainWindow(foundation_info())
    window.show()
    evidence: dict[str, object] = {}
    if smoke_report is not None:
        smoke_report.parent.mkdir(parents=True, exist_ok=True)

        def finish_smoke() -> None:
            screenshot = smoke_report.with_suffix(".png")
            saved = window.grab().save(str(screenshot))
            evidence.update(
                visible=window.isVisible(),
                platform=app.platformName(),
                pyside=pyside_version,
                qt=qVersion(),
                screenshot=str(screenshot),
                screenshot_saved=saved,
                width=window.width(),
                height=window.height(),
                heavy_modules_loaded=[
                    name for name in sys.modules if name.split(".")[0] in ("torch", "funasr")
                ],
            )
            window.close()

        QTimer.singleShot(1500, finish_smoke)
    exit_code = app.exec()
    if smoke_report is not None:
        evidence["closed"] = not window.isVisible()
        evidence["event_loop_exit_code"] = exit_code
        passed = (
            evidence.get("visible") is True
            and evidence.get("closed") is True
            and evidence.get("screenshot_saved") is True
            and evidence.get("platform") == "windows"
            and evidence.get("heavy_modules_loaded") == []
            and exit_code == 0
        )
        evidence["status"] = "PASS" if passed else "FAIL"
        smoke_report.write_text(
            json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        return 0 if passed else 1
    return exit_code
