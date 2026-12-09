"""Architecture checks with fresh interpreters; no model inference or API."""

import subprocess
import sys
import unittest
from pathlib import Path

from tool_translate.infrastructure.runtime import probe_environment, workspace_root


class FoundationBoundaryTests(unittest.TestCase):
    def test_core_imports_when_qt_and_model_imports_are_forbidden(self) -> None:
        code = """
import importlib.abc
import sys
class BlockHeavyImports(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname.split('.')[0] in ('PySide6', 'torch', 'torchaudio', 'funasr'):
            raise AssertionError('Forbidden core dependency: ' + fullname)
sys.meta_path.insert(0, BlockHeavyImports())
import tool_translate.domain
import tool_translate.domain.models
import tool_translate.domain.serialization
import tool_translate.application.bootstrap
import tool_translate.application.config_service
import tool_translate.application.media_service
import tool_translate.infrastructure.media_process
import tool_translate.infrastructure.secrets
import tool_translate.infrastructure.runtime
import tool_translate.__main__
assert tool_translate.application.bootstrap.foundation_info().version == '0.1.0'
"""
        result = subprocess.run(
            [sys.executable, "-I", "-c", code], capture_output=True, text=True, timeout=30
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_asr_environment_probe_stays_in_child_without_heavy_imports(self) -> None:
        result = probe_environment(workspace_root() / ".venv-asr" / "Scripts" / "python.exe")
        self.assertTrue(result["is_venv"])
        self.assertEqual(result["packages"]["funasr"], "1.4.14")
        self.assertEqual(result["heavy_modules_loaded"], [])
        self.assertNotIn("funasr", sys.modules)
        self.assertNotIn("torch", sys.modules)

    def test_missing_interpreter_does_not_fall_back_to_global(self) -> None:
        with self.assertRaises(FileNotFoundError):
            probe_environment(Path("not-an-interpreter/python.exe"))


if __name__ == "__main__":
    unittest.main()
