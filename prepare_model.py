"""Install the ONNX Community Depth Anything V2 Small model for offline CPU use."""

import hashlib
import shutil
import tempfile
import urllib.request
from pathlib import Path

MODEL = Path(__file__).resolve().parent / "models" / "depth-anything-v2-small.onnx"
URL = "https://huggingface.co/onnx-community/depth-anything-v2-small/resolve/main/onnx/model.onnx"
SHA256 = "afb6a5c28f3b6bf1618c6e43f02073ef9dfdc70e937502d51603e57b0a1df10c"


def verified(path):
    if not path.is_file():
        return False
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest() == SHA256


def model_path():
    if not verified(MODEL):
        raise FileNotFoundError(
            "Run python prepare_model.py to install the verified model."
        )
    return MODEL


if __name__ == "__main__":
    if not verified(MODEL):
        MODEL.parent.mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=MODEL.parent) as tmp:
            download = Path(tmp) / "model.onnx"
            with (
                urllib.request.urlopen(URL, timeout=90) as response,
                download.open("wb") as f,
            ):
                shutil.copyfileobj(response, f)
            if not verified(download):
                raise ValueError("Model checksum mismatch")
            download.replace(MODEL)
    print(model_path())
