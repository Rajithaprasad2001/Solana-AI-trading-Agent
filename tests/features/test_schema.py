import json

import pytest

from app.features.definitions import base_feature_defs
from app.features.schema import (
    DEFAULT_SCHEMA_PATH,
    FeatureSchema,
    SchemaMismatchError,
    build_schema_dict,
    load_default_schema,
)
from app.features.warmup import converge_bars, ema_bars, wilder_bars


@pytest.fixture
def schema():
    return load_default_schema()


def test_committed_schema_is_consistent(schema):
    assert schema.name == "sol_ta" and schema.version == "1.0.0"
    assert len(schema.feature_order) == len(set(schema.feature_order)) == 47
    assert schema.base_features == [d.name for d in base_feature_defs(schema.params)]


def test_schema_file_equals_generator():
    assert json.loads(DEFAULT_SCHEMA_PATH.read_text()) == build_schema_dict()


def test_required_sections(schema):
    for key in ("feature_order", "features", "version", "params", "data_requirements"):
        assert key in schema.data
    req = schema.data["data_requirements"]
    assert req["raw_price_or_volume_features"] is False
    assert req["min_history_bars"] == {"1h": 923, "4h": 252, "1d": 252}


@pytest.mark.parametrize("mutate", [
    lambda d: d["params"].__setitem__("rsi_period", 21),
    lambda d: d["feature_order"].reverse(),
    lambda d: d["features"][0].__setitem__("warmup_bars", 0),
    lambda d: d["data_requirements"]["min_history_bars"].__setitem__("1h", 10),
])
def test_hand_edited_schema_rejected(tmp_path, mutate):
    data = build_schema_dict()
    mutate(data)
    path = tmp_path / "s.json"
    path.write_text(json.dumps(data))
    with pytest.raises(SchemaMismatchError):
        FeatureSchema.load(path)


def test_hash_identifies_content(schema):
    other = FeatureSchema(json.loads(json.dumps(schema.data)))
    assert other.hash == schema.hash
    other.data["params"]["rsi_period"] = 21
    assert other.hash != schema.hash
    assert schema.id.startswith("sol_ta@1.0.0#")


def test_validate_columns(schema):
    schema.validate_columns(schema.feature_order)
    with pytest.raises(SchemaMismatchError, match="missing"):
        schema.validate_columns(schema.feature_order[:-1])
    with pytest.raises(SchemaMismatchError):
        schema.validate_columns(list(reversed(schema.feature_order)))
    with pytest.raises(SchemaMismatchError, match="extra"):
        schema.validate_columns([*schema.feature_order, "close"])


def test_no_raw_price_or_volume_columns(schema):
    raw = {"open", "high", "low", "close", "volume", "ema_9", "ema_20", "ema_50", "ema_200", "atr_14", "macd"}
    assert not raw & set(schema.feature_order)


def test_warmup_math():
    assert converge_bars(1.0, 1e-4) == 0
    assert ema_bars(200, 1e-4) == 922
    assert wilder_bars(14, 1e-4) == 125
    assert (1 - 2 / 201) ** 922 < 1e-4 <= (1 - 2 / 201) ** 921
    with pytest.raises(ValueError):
        converge_bars(0, 0.1)


def test_context_must_be_higher_timeframe():
    with pytest.raises(SchemaMismatchError):
        build_schema_dict(context={"timeframes": ["15m"], "features": ["ret_1"], "max_staleness_bars": 1})
    with pytest.raises(SchemaMismatchError):
        build_schema_dict(context={"timeframes": ["4h"], "features": ["nope"], "max_staleness_bars": 1})
