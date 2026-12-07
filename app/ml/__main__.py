"""CLI: python -m app.ml run [--symbol S] [--refresh]

Builds the dataset from the cached market data, runs the pre-registered
experiment, registers the candidate models and writes the report.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

from app.config import get_settings
from app.core.logging import configure_logging
from app.data.service import build_default_service
from app.features.service import FeatureService
from app.ml.dataset import build_ml_dataset
from app.ml.experiment import Experiment, ExperimentConfig
from app.ml.labels import LabelConfig
from app.ml.registry import ModelRegistry
from app.ml.report import render

REPORT_DIR = Path("docs/reports")
ARTIFACT_DIR = Path("models/registry/experiments")


def main(argv: list[str] | None = None) -> int:
    settings = get_settings()
    parser = argparse.ArgumentParser(prog="python -m app.ml")
    parser.add_argument("command", choices=["run"])
    parser.add_argument("--symbol", default=settings.symbol)
    parser.add_argument("--refresh", action="store_true", help="update cached candles first")
    args = parser.parse_args(argv)
    configure_logging()

    data = build_default_service(settings)
    features = FeatureService(data)
    frame = features.build_dataset(args.symbol, refresh=args.refresh)
    candles = data.get_candles(args.symbol, features.schema.base_timeframe)
    ds = build_ml_dataset(frame, candles, features.schema, LabelConfig(timeframe=features.schema.base_timeframe))

    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    protocol = Path("docs/ML.md")
    protocol_sha = hashlib.sha256(protocol.read_bytes()).hexdigest() if protocol.exists() else None
    results = Experiment(ds, ExperimentConfig()).run(registry=ModelRegistry())
    results["protocol"] = {"file": "docs/ML.md", "sha256": protocol_sha}

    art = ARTIFACT_DIR / run_id
    art.mkdir(parents=True, exist_ok=True)
    for name, r in results["models"].items():
        r.pop("_test_equity").to_frame().to_parquet(art / f"{name}_test_equity.parquet")
    for name, w in results["walk_forward"]["models"].items():
        w.pop("_equity").to_frame().to_parquet(art / f"{name}_walk_forward_equity.parquet")

    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    (REPORT_DIR / "phase5_ml_results.json").write_text(json.dumps({"run_id": run_id, **results}, indent=1, default=str))
    (REPORT_DIR / "phase5_ml_evaluation.md").write_text(render(results, run_id))
    print(f"run {run_id}: {results['selection']['verdict']}")
    print(f"report: {REPORT_DIR / 'phase5_ml_evaluation.md'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
