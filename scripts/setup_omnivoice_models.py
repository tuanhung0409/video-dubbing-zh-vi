"""Download pinned snapshots into a local inference bundle; never reads API .env."""

import hashlib
import json
import os
from pathlib import Path

from huggingface_hub import HfApi, snapshot_download

ROOT = Path(__file__).resolve().parents[1]
DEST = ROOT / "models/tts/khanh-omnivoice"
os.environ["HF_HUB_DISABLE_XET"] = "1"
api = HfApi()
revisions = {}
for model, destination in [
    ("kjanh/KhanhTTS-OmniVoice", DEST),
    ("eustlb/higgs-audio-v2-tokenizer", DEST / "audio_tokenizer"),
]:
    revision = api.model_info(model).sha
    revisions[model] = revision
    print(f"Downloading {model} @ {revision}", flush=True)
    snapshot_download(
        repo_id=model, revision=revision, local_dir=destination,
        allow_patterns=["*.json", "*.safetensors", "*.model", "*.txt", "*.tiktoken"],
        max_workers=4,
    )
files = []
for path in sorted(DEST.rglob("*")):
    if not path.is_file() or ".cache" in path.parts or path.name == "manifest.local.json":
        continue
    h = hashlib.sha256()
    with path.open("rb") as stream:
        while block := stream.read(1024 * 1024):
            h.update(block)
    files.append({"path": path.relative_to(DEST).as_posix(), "sha256": h.hexdigest(),
                  "size_bytes": path.stat().st_size})
(DEST / "manifest.local.json").write_text(json.dumps({
    "model_id": "kjanh/KhanhTTS-OmniVoice", "revision": revisions["kjanh/KhanhTTS-OmniVoice"],
    "revisions": revisions, "files": files,
}, indent=2), "utf-8")
print(f"Ready: {len(files)} verified model files.")
