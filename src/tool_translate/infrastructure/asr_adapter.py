"""Pinned local FunASR adapters extracted from T002; imported only inside worker."""

import hashlib
import importlib.metadata
import json
import re
from pathlib import Path
from typing import Any

from tool_translate.infrastructure.asr_protocol import AsrError

REVISIONS = {
    "sensevoice": "3847d57b6bdf2dd8875cb1508d2af43d80a16bf7",
    "vad": "df20e6b30c653645fa4ff125cacfcabd1020a669",
}


def digest(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while b := f.read(1024 * 1024):
            h.update(b)
    return h.hexdigest()


def verify_models(root: Path) -> dict[str, Any]:
    lockpath = root / "spikes/asr/models.lock.json"
    if digest(lockpath) != "ca4ad5c0d61e6009e97f73dfd90ec91623ab155cc634880258a732a2615adecf":
        raise AsrError("ASR_MODEL")
    lock: dict[str, Any] = json.loads(lockpath.read_text("utf-8"))
    for name, revision in REVISIONS.items():
        m = lock["models"][name]
        directory = (root / m["relative_path"]).resolve()
        if not directory.is_relative_to(root.resolve()) or m["revision"] != revision:
            raise AsrError("ASR_MODEL")
        for item in m["files"]:
            p = (directory / item["path"]).resolve()
            if (
                not p.is_relative_to(directory)
                or not p.is_file()
                or p.stat().st_size != item["size_bytes"]
                or digest(p) != item["sha256"]
            ):
                raise AsrError("ASR_MODEL")
    return lock


def plain_text(raw: str) -> tuple[str, list[str]]:
    # SenseVoice control tokens; keep the original response separately.
    tags = re.findall(r"<\|[^<>\r\n]{1,80}\|>", raw)
    return re.sub(r"<\|[^<>\r\n]{1,80}\|>", "", raw).strip(), tags


class FunAsrAdapter:
    def __init__(self, root: Path) -> None:
        expected = {
            "torch": "2.7.1+cu126",
            "torchaudio": "2.7.1+cu126",
            "funasr": "1.4.14",
            "numpy": "1.26.4",
        }
        if any(importlib.metadata.version(k) != v for k, v in expected.items()):
            raise AsrError("ASR_MODEL")
        lock = verify_models(root)
        torch = importlib.import_module("torch")
        AutoModel = importlib.import_module("funasr").AutoModel

        self.torch = torch
        if not torch.cuda.is_available():
            raise AsrError("ASR_CUDA")
        if torch.cuda.mem_get_info()[0] < 2 * 1024**3:
            raise AsrError("ASR_RESOURCE")
        torch.set_num_threads(4)
        torch.cuda.reset_peak_memory_stats()
        opts = dict(
            device="cuda:0", disable_update=True, disable_pbar=True, ncpu=4, trust_remote_code=False
        )
        self.vad = AutoModel(
            model=str(root / lock["models"]["vad"]["relative_path"]),
            max_single_segment_time=30000,
            **opts,
        )
        self.asr = AutoModel(
            model=str(root / lock["models"]["sensevoice"]["relative_path"]), **opts
        )
        self.vad.model.vad_opts.max_single_segment_time = 30000
        if self.vad.model.vad_opts.frame_in_ms != 10:
            raise AsrError("ASR_MODEL")

    def detect(self, pcm: Any) -> Any:
        return self.vad.generate(input=pcm, cache={}, disable_pbar=True)

    def transcribe(self, pcm: Any) -> Any:
        return self.asr.generate(
            input=pcm,
            cache={},
            language="zh",
            use_itn=True,
            disable_pbar=True,
            batch_size_s=30,
            output_timestamp=True,
        )
