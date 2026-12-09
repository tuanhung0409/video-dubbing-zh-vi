"""Environment inventory only; actual ASR lifecycle/IPC belongs to T029-A."""

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

# The child imports only stdlib and distribution metadata, never model/Qt/CUDA code.
_PROBE = """
import importlib.metadata as metadata
import json
import sys
names = ("torch", "torchaudio", "funasr", "PySide6")
packages = {}
for name in names:
    try:
        packages[name] = metadata.version(name)
    except metadata.PackageNotFoundError:
        packages[name] = None
print(json.dumps({"executable": sys.executable, "prefix": sys.prefix,
    "base_prefix": sys.base_prefix, "python": sys.version,
    "packages": packages, "is_venv": sys.prefix != sys.base_prefix,
    "heavy_modules_loaded": [name for name in sys.modules
        if name.split(".")[0] in ("torch", "funasr", "PySide6")]}))
"""


def workspace_root() -> Path:
    return Path(__file__).resolve().parents[3]


def require_virtual_environment() -> None:
    if sys.prefix == sys.base_prefix:
        raise RuntimeError("Hãy chạy ứng dụng bằng Python trong .venv-ui, không dùng global.")


def probe_environment(interpreter: Path) -> dict[str, Any]:
    if not interpreter.is_file():
        raise FileNotFoundError(f"Không tìm thấy interpreter: {interpreter}")
    result = subprocess.run(
        [str(interpreter), "-I", "-c", _PROBE],
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
        # Inventory is CLI-only; no subprocess is launched by the window/main thread.
    )
    data: dict[str, Any] = json.loads(result.stdout)
    if not data["is_venv"] or Path(data["prefix"]).resolve() != interpreter.parent.parent.resolve():
        raise RuntimeError(f"Interpreter không thuộc venv được chọn: {interpreter}")
    if data["heavy_modules_loaded"]:
        raise RuntimeError("Environment probe unexpectedly imported heavy modules")
    return data


def check_environments(root: Path) -> dict[str, Any]:
    ui = probe_environment(Path(sys.executable))
    asr = probe_environment(root / ".venv-asr" / "Scripts" / "python.exe")
    expected = {"torch": "2.7.1+cu126", "torchaudio": "2.7.1+cu126", "funasr": "1.4.14"}
    if ui["packages"]["PySide6"] != "6.8.3":
        raise RuntimeError("UI environment differs from the T006-A lock")
    if any(ui["packages"][name] is not None for name in expected):
        raise RuntimeError("UI environment must remain separate from ASR dependencies")
    if any(asr["packages"][name] != version for name, version in expected.items()):
        raise RuntimeError("ASR environment differs from T002 technical evidence")
    if ui["prefix"] == asr["prefix"]:
        raise RuntimeError("UI/ASR phải dùng hai môi trường riêng ở lượt A")
    return {"status": "PASS", "ui": ui, "asr": asr, "inference": "NOT_RUN"}
