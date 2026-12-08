"""Regression on real data: SOL/USDT 1h, 2025-01-01 .. 2025-03-31 (2,160 Binance candles).

The golden file pins the default-config output: counts by type and status, a
digest of every object's id, timestamps and lifecycle, and sampled prices. A
failure means detection behaviour changed. If the change is intended, bump
ENGINE_VERSION (app/smc/config.py), regenerate and review the diff:

    docker compose run --rm dev python -m tests.smc.test_regression --update
"""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

import pandas as pd
import pytest

from app.smc import ENGINE_VERSION, SMCConfig, SMCEngine
from app.smc.verify import replay_check, sample_cuts

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
CANDLES = FIXTURES / "smc_sol_usdt_1h_2025q1.csv"
GOLDEN = FIXTURES / "smc_golden_1h_2025q1.json"
SYMBOL, TIMEFRAME = "SOL/USDT", "1h"


def load() -> pd.DataFrame:
    return pd.read_csv(CANDLES)


def snapshot(df: pd.DataFrame) -> dict:
    a = SMCEngine(SMCConfig()).analyze(df, symbol=SYMBOL, timeframe=TIMEFRAME)
    end = a.last_close_ts
    lines = []
    for name, objs in a.collections().items():
        for o in objs:
            life = ",".join(f"{tr.ts}:{tr.status}" for tr in o.transitions)
            lines.append(f"{name}|{o.id}|{o.type}|{o.direction}|{o.label}|{o.detection_ts}|{o.confirmation_ts}|"
                         f"{o.status_at(end)}|{life}")
    summary = a.summary()
    view = a.as_of(end)
    return {
        "engine_version": a.engine_version, "config_id": a.config.id, "candles": a.bars.n,
        "counts": summary["counts"],
        "digest": hashlib.sha256("\n".join(sorted(lines)).encode()).hexdigest(),
        "samples": {
            "order_blocks": [[o.id, o.lower, o.upper, o.meta["strength"]] for o in a.order_blocks[:5]],
            "fvgs": [[o.id, o.lower, o.upper] for o in a.fvgs[:5]],
            "pools": [[o.id, o.upper, o.meta["touches"]] for o in a.liquidity_pools[:5]],
        },
        "latest": {"trend": view.trend, "zone": view.zone["zone"],
                   "last_break": view.last_break.id if view.last_break else None},
    }


@pytest.fixture(scope="module")
def candles():
    return load()


def test_fixture_is_the_expected_real_series(candles):
    assert len(candles) == 2160
    assert candles["timestamp"].diff().dropna().eq(3_600_000).all()
    assert int(candles["timestamp"].iloc[0]) == 1_735_689_600_000


def test_matches_golden(candles):
    golden = json.loads(GOLDEN.read_text())
    got = json.loads(json.dumps(snapshot(candles)))
    assert golden["engine_version"] == ENGINE_VERSION, "engine version changed: regenerate the golden file"
    assert got["config_id"] == golden["config_id"]
    assert got["counts"] == golden["counts"]
    assert got["latest"] == golden["latest"]
    for key, rows in golden["samples"].items():
        assert len(got["samples"][key]) == len(rows)
        for g, e in zip(got["samples"][key], rows):
            assert g[0] == e[0]
            assert g[1:] == pytest.approx(e[1:], rel=1e-9)
    assert got["digest"] == golden["digest"]


def test_real_data_has_every_object_type(candles):
    counts = json.loads(GOLDEN.read_text())["counts"]
    for name in ("swings", "structure", "fvgs", "order_blocks", "liquidity_levels", "liquidity_pools", "sweeps",
                 "dealing_ranges"):
        assert counts[name]["total"] > 0, name
    kinds = counts["structure"]["by_type_and_status"]
    assert {"bos:bullish", "bos:bearish", "choch:bullish", "choch:bearish"} <= set(kinds)


def test_replay_on_real_data(candles):
    res = replay_check(candles, symbol=SYMBOL, timeframe=TIMEFRAME, config=SMCConfig(),
                       cuts=sample_cuts(len(candles), 60, seed=3))
    assert res["mismatches"] == 0, res


if __name__ == "__main__":
    if "--update" not in sys.argv:
        sys.exit("pass --update to rewrite " + str(GOLDEN))
    GOLDEN.write_text(json.dumps(snapshot(load()), indent=1, sort_keys=True) + "\n")
    print("wrote", GOLDEN)
