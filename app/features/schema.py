"""Versioned feature schema (JSON).

The JSON file under ``app/features/schemas/`` is the contract between
feature computation, model training and live inference:
- feature names and their exact order,
- schema version and a content hash (stored with every trained model),
- calculation parameters (the pipeline reads them from here),
- data requirements (input columns, units, minimum history per timeframe).
"""

from __future__ import annotations

import copy
import hashlib
import json
from dataclasses import dataclass
from pathlib import Path

from app.data.timeframes import timeframe_to_ms
from app.data.validation import CANDLE_COLUMNS
from app.features.definitions import (
    DEFAULT_CONTEXT,
    DEFAULT_PARAMS,
    SCHEMA_NAME,
    SCHEMA_VERSION,
    base_feature_defs,
    context_column,
)

SCHEMA_DIR = Path(__file__).parent / "schemas"
DEFAULT_SCHEMA_PATH = SCHEMA_DIR / "ta_v1.json"


class SchemaMismatchError(ValueError):
    """Computed or supplied features do not match the schema."""


def build_schema_dict(
    params: dict | None = None,
    context: dict | None = None,
    base_timeframe: str = "1h",
) -> dict:
    # deep copies: the returned dict must never alias module defaults
    params = copy.deepcopy(params or DEFAULT_PARAMS)
    context = copy.deepcopy(context or DEFAULT_CONTEXT)
    defs = base_feature_defs(params)
    by_name = {d.name: d for d in defs}

    unknown = [f for f in context["features"] if f not in by_name]
    if unknown:
        raise SchemaMismatchError(f"Context features not in base set: {unknown}")
    for tf in context["timeframes"]:
        if timeframe_to_ms(tf) <= timeframe_to_ms(base_timeframe):
            raise SchemaMismatchError(f"Context timeframe {tf} must be higher than {base_timeframe}")

    features = [
        {"name": d.name, "group": d.group, "timeframe": base_timeframe,
         "description": d.description, "warmup_bars": d.warmup_bars}
        for d in defs
    ]
    for tf in context["timeframes"]:
        for name in context["features"]:
            d = by_name[name]
            features.append({
                "name": context_column(tf, name), "group": f"context_{d.group}", "timeframe": tf,
                "description": f"[{tf}, last CLOSED {tf} candle] {d.description}",
                "warmup_bars": d.warmup_bars,
            })

    base_need = max(d.warmup_bars for d in defs) + 1
    min_history = {base_timeframe: base_need}
    if context["timeframes"]:
        if not context["features"]:
            raise SchemaMismatchError("Context timeframes given without context features.")
        ctx_need = max(by_name[f].warmup_bars for f in context["features"]) + 1
        for tf in context["timeframes"]:
            min_history[tf] = ctx_need

    return {
        "schema_name": SCHEMA_NAME,
        "version": SCHEMA_VERSION,
        "base_timeframe": base_timeframe,
        "feature_order": [f["name"] for f in features],
        "features": features,
        "params": params,
        "context": context,
        "data_requirements": {
            "input_columns": CANDLE_COLUMNS,
            "timestamp": "candle open time, UTC epoch ms, aligned to the timeframe grid",
            "candles": "closed candles only, validated by app.data.validation",
            "price_unit": "quote currency (USDT)",
            "volume_unit": "base asset; only used through unit-free ratios",
            "raw_price_or_volume_features": False,
            "min_history_bars": min_history,
            "gap_policy": "indicators restart after a missing candle; rows inside a warm-up are NaN",
            "context_alignment": "a base row closing at T uses only context candles closed at or before T",
        },
    }


@dataclass(frozen=True)
class FeatureSchema:
    data: dict

    @classmethod
    def load(cls, path: str | Path = DEFAULT_SCHEMA_PATH) -> "FeatureSchema":
        data = json.loads(Path(path).read_text())
        schema = cls(data)
        schema.check_consistency()
        return schema

    # -- accessors ------------------------------------------------------
    @property
    def name(self) -> str:
        return self.data["schema_name"]

    @property
    def version(self) -> str:
        return self.data["version"]

    @property
    def base_timeframe(self) -> str:
        return self.data["base_timeframe"]

    @property
    def params(self) -> dict:
        return self.data["params"]

    @property
    def context(self) -> dict:
        return self.data["context"]

    @property
    def feature_order(self) -> list[str]:
        return list(self.data["feature_order"])

    @property
    def base_features(self) -> list[str]:
        return [f["name"] for f in self.data["features"] if f["timeframe"] == self.base_timeframe]

    @property
    def context_timeframes(self) -> list[str]:
        return list(self.context["timeframes"])

    def min_history(self, timeframe: str) -> int:
        return int(self.data["data_requirements"]["min_history_bars"][timeframe])

    def warmup(self, name: str) -> int:
        for f in self.data["features"]:
            if f["name"] == name:
                return int(f["warmup_bars"])
        raise KeyError(name)

    @property
    def hash(self) -> str:
        canonical = json.dumps(self.data, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(canonical.encode()).hexdigest()

    @property
    def id(self) -> str:
        return f"{self.name}@{self.version}#{self.hash[:12]}"

    # -- validation -----------------------------------------------------
    def check_consistency(self) -> None:
        """The file must equal what its own params generate (no hand drift)."""
        expected = build_schema_dict(self.params, self.context, self.base_timeframe)
        expected["schema_name"], expected["version"] = self.name, self.version
        if expected != self.data:
            raise SchemaMismatchError(
                "Schema file is inconsistent with its params; "
                "regenerate with `python -m app.features schema --write`."
            )

    def validate_columns(self, columns) -> None:
        columns = list(columns)
        if columns != self.feature_order:
            missing = [c for c in self.feature_order if c not in columns]
            extra = [c for c in columns if c not in self.feature_order]
            raise SchemaMismatchError(
                f"Feature columns do not match schema {self.id}: "
                f"missing={missing} extra={extra} order_ok={not missing and not extra}"
            )


def write_default_schema(path: Path = DEFAULT_SCHEMA_PATH) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(build_schema_dict(), indent=2) + "\n")
    return path


def load_default_schema() -> FeatureSchema:
    return FeatureSchema.load(DEFAULT_SCHEMA_PATH)
