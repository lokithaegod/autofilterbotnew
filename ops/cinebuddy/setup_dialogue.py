"""Optional local CPU encoder. Run from the repository with the application Python."""
import hashlib
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import urllib.request

ROOT = Path(__file__).resolve().parents[2]
FILES = {
    "tokenizer.json": "0b44a9d7b51c3c62626640cda0e2c2f70fdacdc25bbbd68038369d14ebdf4c39",
    "onnx/model_quantized.onnx": "f80102d3f2a1229f387d3c81909990d8945513e347b0eab049f7de3c6f98c193",
}


def install():
    target = Path(os.getenv("CINEBUDDY_E5_DIR", "/srv/cinebuddy/models/multilingual-e5-small"))
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=target.parent) as temp:
        folder = Path(temp)
        for name, checksum in FILES.items():
            path = folder / Path(name).name
            url = "https://huggingface.co/Xenova/multilingual-e5-small/resolve/main/" + name
            with urllib.request.urlopen(url, timeout=120) as response, path.open("wb") as out:
                while data := response.read(1024*1024):
                    out.write(data)
            with path.open("rb") as f:
                if hashlib.file_digest(f, "sha256").hexdigest() != checksum:
                    raise ValueError(f"Unexpected model file: {name}")
        subprocess.run([sys.executable, "-m", "pip", "install", "--only-binary=:all:",
                        "numpy>=1.26,<3", "tokenizers>=0.20,<1", "onnxruntime>=1.20,<2"], check=True)
        sys.path.insert(0, str(ROOT))
        from helpers.dialogue_model import Multilingual
        ref = [(0, 1, "Open the door."), (0, 1, "I am drinking water.")]
        ml = [(0, 1, "വാതിൽ തുറക്കൂ."), (0, 1, "ഞാൻ വെള്ളം കുടിക്കുന്നു.")]
        encoder = Multilingual(folder, ref, ml)
        for i in range(2):
            scores = encoder.scores(i, [0, 1])
            if scores[i] <= scores[1-i]:
                raise RuntimeError("English/Malayalam model smoke test failed")
        target.mkdir(exist_ok=True)
        for name in FILES:
            path = folder / Path(name).name
            path.replace(target / path.name)
        print("Multilingual E5 verified. Restart CineBuddy to use it.")


if __name__ == "__main__":
    install()
