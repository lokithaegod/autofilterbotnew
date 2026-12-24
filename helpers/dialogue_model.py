"""Private dialogue evidence. Never send subtitle text to a network service."""
from collections import Counter, defaultdict
from functools import lru_cache
from pathlib import Path
import os
import re


def tokens(text):
    text = re.sub(r"<[^>]+>|\{[^}]+\}", " ", text.casefold())
    return set(re.findall(r"[a-z0-9]+|[\u0d00-\u0d7f]+", text)[:32])


class ParallelWords:
    """Estimate word translation probabilities with IBM Model 1 on this film's time anchors."""
    label = "Local word alignment"

    def __init__(self, english, malayalam, anchors):
        self.en = [tokens(c[2]) for c in english]
        self.ml = [tokens(c[2]) for c in malayalam]
        pairs = [(self.en[j], self.ml[i]) for i, j in anchors]
        counts = Counter(w for a, _ in pairs for w in a)
        targets = Counter(w for _, b in pairs for w in b)
        # Exclude singleton pairs (which would just memorize the initial time match).
        limit = max(2, len(pairs) * .6)
        pairs = [([w for w in sorted(a) if 2 <= counts[w] <= limit][:12],
                  [w for w in sorted(b) if 2 <= targets[w] <= limit][:12]) for a, b in pairs]
        pairs = [(a, b) for a, b in pairs if a and b]
        probs = {}
        for _ in range(5):
            expected = defaultdict(float)
            total = defaultdict(float)
            for words, translation in pairs:
                for y in translation:
                    weights = [probs.get((x, y), 1.) for x in words]
                    norm = sum(weights)
                    for x, weight in zip(words, weights):
                        expected[x, y] += weight / norm
                        total[x] += weight / norm
            probs = {(x, y): value / total[x] for (x, y), value in expected.items()}
        self.links = defaultdict(dict)
        for (x, y), prob in probs.items():
            if prob >= .25 and expected[x, y] >= 1.25:
                self.links[x][y] = prob

    def scores(self, i, indices):
        result = {}
        for j in indices:
            english = self.en[j]
            ml = self.ml[i]
            weights = [p for x in english for y, p in self.links.get(x, {}).items() if y in ml]
            if weights:
                result[j] = min(1., sum(weights) / max(1, min(len(ml), len(english)) ** .5))
        return result


@lru_cache(maxsize=1)
def load_encoder(folder):
    import onnxruntime as ort
    from tokenizers import Tokenizer
    tokenizer = Tokenizer.from_file(str(folder / "tokenizer.json"))
    tokenizer.enable_truncation(max_length=96)
    tokenizer.enable_padding(pad_id=1, pad_token="<pad>")
    opts = ort.SessionOptions()
    opts.intra_op_num_threads = 1
    opts.inter_op_num_threads = 1
    session = ort.InferenceSession(str(folder / "model_quantized.onnx"), opts,
                                   providers=["CPUExecutionProvider"])
    return tokenizer, session


class Multilingual:
    label = "Multilingual E5"

    def __init__(self, folder, english, malayalam):
        import numpy as np
        tokenizer, session = load_encoder(folder)
        sentences = ["query: " + re.sub(r"<[^>]+>|\{[^}]+\}", "", cue[2])[:800]
                     for track in (english, malayalam) for cue in track]
        batches = []
        for start in range(0, len(sentences), 16):
            rows = tokenizer.encode_batch(sentences[start:start+16])
            mask = np.asarray([r.attention_mask for r in rows], dtype=np.int64)
            inputs = {"input_ids": np.asarray([r.ids for r in rows], dtype=np.int64),
                      "attention_mask": mask, "token_type_ids": np.zeros_like(mask)}
            hidden = session.run(None, {arg.name: inputs[arg.name] for arg in session.get_inputs()})[0]
            pooled = (hidden * mask[:, :, None]).sum(axis=1)
            batches.append(pooled / np.maximum(np.linalg.norm(pooled, axis=1, keepdims=True), 1e-9))
        vec = np.concatenate(batches).astype(np.float32)
        self.en, self.ml = vec[:len(english)], vec[len(english):]

    def scores(self, i, indices):
        values = self.en[indices] @ self.ml[i]
        return {j: float(v) for j, v in zip(indices, values)}


def dialogue_model(english, malayalam, anchors):
    folder = Path(os.getenv("CINEBUDDY_E5_DIR", "/srv/cinebuddy/models/multilingual-e5-small"))
    if (folder / "model_quantized.onnx").is_file():
        return Multilingual(folder, english, malayalam)
    return ParallelWords(english, malayalam, anchors)
