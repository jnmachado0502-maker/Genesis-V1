"""Persistent model checkpoints with integrity checks.

Each checkpoint is a joblib file plus a JSON sidecar recording the model name, training period, feature list,
config hash, library versions and the file's SHA-256. Loading verifies the hash and the scikit-learn version."""
from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path

import joblib
import sklearn


class CheckpointError(RuntimeError):
    pass


def _sha(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def config_hash(cfg: dict) -> str:
    return hashlib.sha256(json.dumps(cfg, sort_keys=True, default=str).encode()).hexdigest()[:12]


def save(obj, path, **meta):
    path = Path(path); path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    joblib.dump(obj, tmp, compress=3)
    tmp.replace(path)                                  # atomic: never leaves a half-written checkpoint
    meta = dict(meta, saved=time.time(), sha256=_sha(path), sklearn=sklearn.__version__)
    path.with_suffix(".json").write_text(json.dumps(meta, indent=1, default=str))
    return meta


def load(path, verify=True):
    path = Path(path)
    if not path.exists():
        raise CheckpointError(f"checkpoint not found: {path}")
    meta_p = path.with_suffix(".json")
    meta = json.loads(meta_p.read_text()) if meta_p.exists() else {}
    if verify:
        if not meta:
            raise CheckpointError(f"no metadata for {path}")
        if meta.get("sha256") != _sha(path):
            raise CheckpointError(f"checksum mismatch for {path} (file changed or corrupted)")
        if meta.get("sklearn") != sklearn.__version__:
            raise CheckpointError(f"saved with scikit-learn {meta.get('sklearn')}, running {sklearn.__version__}")
    return joblib.load(path), meta
