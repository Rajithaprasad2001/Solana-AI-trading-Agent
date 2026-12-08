"""Reproducible ML experiment runs on pinned data snapshots (Phase 7, part A).

Every run reads its candles through ``SnapshotMarketData``: the close-time bound
(``--end``) and the per-timeframe start are fixed, every timeframe is
fingerprinted, and the manifest is stored with the results. Repeating a run
with the same snapshot and code therefore reproduces it exactly, even after the
live cache has grown.

Outputs never overwrite earlier results:
- every run writes a NEW folder ``models/registry/experiments/<run_id>/``;
- ``publish`` writes ``docs/reports/<name>_results.json`` / ``<name>_evaluation.md``
  only if neither file exists.
"""

from __future__ import annotations

import hashlib
import json
import math
from datetime import datetime, timezone
from fnmatch import fnmatchcase
from pathlib import Path

from app.data.snapshot import DataSnapshot, SnapshotError, SnapshotMarketData, create_snapshot
from app.data.timeframes import timeframe_to_ms
from app.features.schema import FeatureSchema
from app.features.service import FeatureService
from app.ml.dataset import MLDataset, build_ml_dataset
from app.ml.experiment import Experiment, ExperimentConfig
from app.ml.labels import LabelConfig
from app.ml.registry import ModelRegistry
from app.ml.report import render

REPORT_DIR = Path("docs/reports")
ARTIFACT_DIR = Path("models/registry/experiments")
PROTOCOL = Path("docs/ML.md")

# Keys that legitimately differ between two runs of the same experiment.
VOLATILE_KEYS = ("run_id", "runtime_seconds", "post_run_additions", "data_snapshot", "reproduction",
                 "models.*.registry")


def schema_timeframes(schema: FeatureSchema) -> list[str]:
    return [schema.base_timeframe, *schema.context_timeframes]


def resolve_snapshot(data, symbol: str, schema: FeatureSchema, *, end_ms: int | None = None,
                     start_ms: int | None = None, snapshot: DataSnapshot | None = None) -> DataSnapshot:
    """The snapshot a run uses: a given manifest, or a new one ending at ``end_ms``.

    Without ``end_ms`` the bound is the close of the latest cached base candle,
    so even an unpinned run records exactly which data it used.
    """
    needed = schema_timeframes(schema)
    if snapshot is not None:
        if end_ms is not None or start_ms is not None:
            raise SnapshotError("give either a snapshot manifest or --end/--start, not both")
        if snapshot.symbol != symbol:
            raise SnapshotError(f"snapshot is for {snapshot.symbol}, run is for {symbol}")
        missing = [tf for tf in needed if tf not in snapshot.timeframes]
        if missing:
            raise SnapshotError(f"snapshot {snapshot.snapshot_id} lacks timeframes {missing}")
        return snapshot
    if end_ms is None:
        meta = data.info(symbol, schema.base_timeframe)
        if not meta:
            raise SnapshotError(f"no {schema.base_timeframe} candles cached for {symbol}")
        end_ms = int(meta["last_timestamp"]) + timeframe_to_ms(schema.base_timeframe)
    return create_snapshot(data, symbol, needed, end_ms, start_ms=start_ms)


def build_snapshot_dataset(snap_data: SnapshotMarketData, symbol: str, schema: FeatureSchema | None = None,
                           label_config: LabelConfig | None = None) -> MLDataset:
    features = FeatureService(snap_data, schema)
    frame = features.build_dataset(symbol)
    candles = snap_data.get_candles(symbol, features.schema.base_timeframe)
    lc = label_config or LabelConfig(timeframe=features.schema.base_timeframe)
    return build_ml_dataset(frame, candles, features.schema, lc)


def _normalise(obj):
    """The JSON form the results are stored in (so stored and fresh results compare like for like)."""
    return json.loads(json.dumps(obj, default=str))


def new_run_id(suffix: str = "") -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + suffix


def run_experiment(snap_data: SnapshotMarketData, symbol: str, *, schema: FeatureSchema | None = None,
                   experiment_config: ExperimentConfig | None = None, registry: ModelRegistry | None = None,
                   out_root: Path = ARTIFACT_DIR, run_id: str | None = None,
                   protocol: Path = PROTOCOL) -> tuple[str, dict, Path]:
    """Run the pre-registered experiment on a snapshot; write results to a new run folder."""
    run_id = run_id or new_run_id()
    out = Path(out_root) / run_id
    out.mkdir(parents=True, exist_ok=False)          # never reuse a run folder

    ds = build_snapshot_dataset(snap_data, symbol, schema)
    results = Experiment(ds, experiment_config or ExperimentConfig()).run(registry=registry)
    results["protocol"] = {"file": str(protocol),
                           "sha256": hashlib.sha256(protocol.read_bytes()).hexdigest() if protocol.exists() else None}
    results["data_snapshot"] = snap_data.snapshot.to_dict()

    for name, r in results["models"].items():
        r.pop("_test_equity").to_frame().to_parquet(out / f"{name}_test_equity.parquet")
    for name, w in results["walk_forward"]["models"].items():
        w.pop("_equity").to_frame().to_parquet(out / f"{name}_walk_forward_equity.parquet")
    snap_data.snapshot.save(out / "snapshot.json")
    (out / "results.json").write_text(json.dumps({"run_id": run_id, **results}, indent=1, default=str))
    (out / "report.md").write_text(render(results, run_id))
    return run_id, _normalise({"run_id": run_id, **results}), out


def publish(run_dir: Path, name: str, report_dir: Path = REPORT_DIR) -> tuple[Path, Path]:
    """Copy a run's results/report into docs/reports under a NEW name (refuses to overwrite)."""
    targets = (Path(report_dir) / f"{name}_results.json", Path(report_dir) / f"{name}_evaluation.md")
    existing = [str(p) for p in targets if p.exists()]
    if existing:
        raise FileExistsError(f"refusing to overwrite historical results: {existing}")
    Path(report_dir).mkdir(parents=True, exist_ok=True)
    targets[0].write_text((run_dir / "results.json").read_text())
    targets[1].write_text((run_dir / "report.md").read_text())
    return targets


def _ignored(path: str, ignore) -> bool:
    return any(fnmatchcase(path, pat) for pat in ignore)


def compare_results(reference, candidate, *, ignore=VOLATILE_KEYS, rel_tol: float = 0.0,
                    _path: str = "") -> list[dict]:
    """Every difference between two result trees (after JSON normalisation); [] = identical."""
    if _path == "":
        reference, candidate = _normalise(reference), _normalise(candidate)
    diffs: list[dict] = []
    if isinstance(reference, dict) and isinstance(candidate, dict):
        for key in sorted(set(reference) | set(candidate)):
            p = f"{_path}.{key}" if _path else str(key)
            if _ignored(p, ignore):
                continue
            if key not in candidate or key not in reference:
                diffs.append({"path": p, "reference": reference.get(key, "<missing>"),
                              "candidate": candidate.get(key, "<missing>")})
                continue
            diffs += compare_results(reference[key], candidate[key], ignore=ignore, rel_tol=rel_tol, _path=p)
        return diffs
    if isinstance(reference, list) and isinstance(candidate, list):
        if len(reference) != len(candidate):
            return [{"path": _path, "reference": f"list[{len(reference)}]", "candidate": f"list[{len(candidate)}]"}]
        for i, (a, b) in enumerate(zip(reference, candidate)):
            diffs += compare_results(a, b, ignore=ignore, rel_tol=rel_tol, _path=f"{_path}[{i}]")
        return diffs
    if isinstance(reference, float) and isinstance(candidate, float) and rel_tol > 0:
        if math.isclose(reference, candidate, rel_tol=rel_tol, abs_tol=rel_tol):
            return []
    if reference != candidate:
        return [{"path": _path, "reference": reference, "candidate": candidate}]
    return []


def reproduce(snap_data: SnapshotMarketData, symbol: str, reference: dict, *, schema: FeatureSchema | None = None,
              experiment_config: ExperimentConfig | None = None, out_root: Path = ARTIFACT_DIR,
              rel_tol: float = 0.0) -> dict:
    """Re-run a stored experiment on its snapshot (registry disabled) and compare every number."""
    ds = build_snapshot_dataset(snap_data, symbol, schema)
    expected_fp = reference.get("dataset", {}).get("fingerprint")
    if expected_fp and ds.fingerprint != expected_fp:
        return {"reproduced": False, "stage": "dataset", "expected_dataset_fingerprint": expected_fp,
                "dataset_fingerprint": ds.fingerprint, "differences": None}
    cfg = experiment_config or ExperimentConfig(**_config_from(reference))
    run_id, results, out = run_experiment(snap_data, symbol, schema=schema, experiment_config=cfg, registry=None,
                                          out_root=out_root, run_id=new_run_id("_reproduce"))
    diffs = compare_results(reference, results, rel_tol=rel_tol)
    summary = {"reproduced": not diffs, "stage": "full", "reference_run_id": reference.get("run_id"),
               "run_id": run_id, "run_dir": str(out), "dataset_fingerprint": ds.fingerprint,
               "snapshot_id": snap_data.snapshot.snapshot_id, "snapshot_fingerprint": snap_data.snapshot.fingerprint,
               "ignored_keys": list(VOLATILE_KEYS), "rel_tol": rel_tol, "differences": len(diffs),
               "first_differences": diffs[:20]}
    (out / "reproduction.json").write_text(json.dumps(summary, indent=1, default=str))
    return summary


def _config_from(reference: dict) -> dict:
    """ExperimentConfig arguments recorded in a results file (tuples restored)."""
    cfg = dict(reference.get("config") or {})
    for key in ("fractions", "thresholds", "algorithms"):
        if key in cfg:
            cfg[key] = tuple(cfg[key])
    if "grids" in cfg:
        defaults = ExperimentConfig().grids
        cfg["grids"] = {**defaults, **cfg["grids"]}
    return cfg
