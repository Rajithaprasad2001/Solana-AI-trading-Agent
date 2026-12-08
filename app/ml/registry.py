"""File-based model registry.

    models/registry/<model_id>/model.joblib     (git-ignored)
    models/registry/<model_id>/metadata.json    (committed: audit record)
    models/registry/index.json

Loading verifies the file hash and the feature-schema id. Models are
registered as status "candidate"; nothing here deploys a model, and the
legacy ai/sol_model.joblib is never touched.
"""

from __future__ import annotations

import hashlib
import json
import os
import platform
import re
from datetime import datetime, timezone
from pathlib import Path

import joblib

from app.features.schema import FeatureSchema, SchemaMismatchError

DEFAULT_ROOT = Path("models/registry")
LEGACY_MODEL = Path("ai/sol_model.joblib").resolve()


class RegistryError(RuntimeError):
    pass


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def dependency_versions() -> dict:
    import ccxt
    import numpy
    import pandas
    import pyarrow
    import sklearn
    import xgboost
    return {"python": platform.python_version(), "numpy": numpy.__version__, "pandas": pandas.__version__,
            "scikit-learn": sklearn.__version__, "xgboost": xgboost.__version__, "joblib": joblib.__version__,
            "pyarrow": pyarrow.__version__, "ccxt": ccxt.__version__}


def code_fingerprint(root: Path = Path("app")) -> dict:
    """Hash of the app/ sources plus the git HEAD read from .git (no git binary needed)."""
    h = hashlib.sha256()
    for path in sorted(root.rglob("*")):
        if path.is_file() and path.suffix in {".py", ".json"} and "__pycache__" not in path.parts:
            h.update(path.as_posix().encode())
            h.update(path.read_bytes())
    head = None
    try:
        ref = Path(".git/HEAD").read_text().strip()
        if ref.startswith("ref: "):
            ref_path = Path(".git") / ref[5:]
            head = ref_path.read_text().strip() if ref_path.exists() else None
            if head is None and Path(".git/packed-refs").exists():
                for line in Path(".git/packed-refs").read_text().splitlines():
                    if line.endswith(ref[5:]):
                        head = line.split()[0]
        else:
            head = ref
    except OSError:
        pass
    return {"app_sources_sha256": h.hexdigest(), "git_head_at_training": head,
            "note": "git_head is the last commit; uncommitted changes are captured by app_sources_sha256"}


class ModelRegistry:
    def __init__(self, root: str | Path = DEFAULT_ROOT) -> None:
        self.root = Path(root)

    def _index_path(self) -> Path:
        return self.root / "index.json"

    def index(self) -> list[dict]:
        p = self._index_path()
        return json.loads(p.read_text()) if p.exists() else []

    def register(self, model, metadata: dict, schema: FeatureSchema) -> dict:
        algorithm = metadata["algorithm"]
        if not re.fullmatch(r"[a-z_]+", algorithm):
            raise RegistryError("algorithm must be lowercase letters/underscores")
        now = datetime.now(timezone.utc)
        version = 1 + sum(1 for e in self.index() if e["algorithm"] == algorithm)
        model_id = f"{algorithm}-v{version}-{now:%Y%m%dT%H%M%SZ}"
        folder = self.root / model_id
        if folder.exists():
            raise RegistryError(f"{model_id} already exists")
        folder.mkdir(parents=True)
        model_path = folder / "model.joblib"
        if model_path.resolve() == LEGACY_MODEL:
            raise RegistryError("refusing to write the legacy model path")
        joblib.dump(model, model_path, compress=3)

        record = {
            "model_id": model_id,
            "model_version": version,
            "status": "candidate",          # never auto-deployed
            "registered_at": now.isoformat(),
            "feature_schema_id": schema.id,
            "feature_schema_hash": schema.hash,
            "feature_order": schema.feature_order,
            "model_file": "model.joblib",
            "model_file_sha256": sha256_file(model_path),
            "dependency_versions": dependency_versions(),
            "code": code_fingerprint(),
            **metadata,
        }
        tmp = folder / "metadata.json.tmp"
        tmp.write_text(json.dumps(record, indent=2, default=str) + "\n")
        os.replace(tmp, folder / "metadata.json")

        entries = self.index()
        entries.append({k: record[k] for k in ("model_id", "algorithm", "model_version", "status",
                                               "registered_at", "feature_schema_id")})
        self.root.mkdir(parents=True, exist_ok=True)
        self._index_path().write_text(json.dumps(entries, indent=2) + "\n")
        return record

    def metadata(self, model_id: str) -> dict:
        path = self.root / model_id / "metadata.json"
        if not path.exists():
            raise RegistryError(f"Unknown model {model_id}")
        return json.loads(path.read_text())

    def load(self, model_id: str, schema: FeatureSchema):
        """Load after verifying file integrity and schema compatibility."""
        meta = self.metadata(model_id)
        path = self.root / model_id / meta["model_file"]
        if sha256_file(path) != meta["model_file_sha256"]:
            raise RegistryError(f"{model_id}: model file hash mismatch (corrupted or modified)")
        if meta["feature_schema_id"] != schema.id:
            raise SchemaMismatchError(
                f"{model_id} was trained on {meta['feature_schema_id']}, current schema is {schema.id}"
            )
        return joblib.load(path), meta
