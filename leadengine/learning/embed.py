"""The meaning matcher (S3 p31): embeds the situation of each past email. Local and free.

Default: model2vec 'minishlab/potion-base-8M' (static embeddings, ~30 MB, no torch, no API key). If it is not
installed or cannot load, a hashing embedder keeps the code path working and says so in the trace. The sandbox and
tests always use the hashing embedder (no download)."""
import hashlib
import math
import re
import threading

from .. import config

MODEL_NAME = "minishlab/potion-base-8M"
_DIM_HASH = 256
_model, _lock, _failed = None, threading.Lock(), False


def _hash_vec(text):
    v = [0.0] * _DIM_HASH
    for w in re.findall(r"[a-z0-9]+", (text or "").lower()):
        h = int(hashlib.md5(w.encode()).hexdigest(), 16)
        v[h % _DIM_HASH] += 1.0 if (h >> 8) & 1 else -1.0
    n = math.sqrt(sum(x * x for x in v)) or 1.0
    return [x / n for x in v]


def model_name():
    return MODEL_NAME if _load() else "hashing (fallback)"


def _load():
    global _model, _failed
    if config.DEMO or _failed or config.env("EMBEDDINGS", "local") == "off":
        return None
    with _lock:
        if _model is None and not _failed:
            try:
                from model2vec import StaticModel
                _model = StaticModel.from_pretrained(MODEL_NAME)
            except Exception:
                _failed = True
    return _model


def embed(texts):
    m = _load()
    if m is None:
        return [_hash_vec(t) for t in texts]
    vecs = m.encode(list(texts))
    out = []
    for v in vecs:
        v = [float(x) for x in v]
        n = math.sqrt(sum(x * x for x in v)) or 1.0
        out.append([round(x / n, 5) for x in v])
    return out


def cosine(a, b):
    """0..1 (negative similarity clipped to 0), the deck's 'never higher than 1' score."""
    if not a or not b or len(a) != len(b):
        return 0.0
    return max(0.0, min(1.0, sum(x * y for x, y in zip(a, b))))
