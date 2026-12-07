"""Chart drawing objects: one shape for every object, point-in-time, JSON-ready."""

import json

import pytest

from app.smc import SMCEngine, chart_objects
from tests.features.helpers import make_candles
from tests.smc.helpers import EQH_SWEEP, OB_MITIGATION, SYMBOL, analyze, close_ts, mirror, ts

KEYS = {"id", "type", "direction", "timeframe", "start_ts", "end_ts", "upper", "lower", "midpoint",
        "status", "label", "shape", "metadata"}
TYPES = {"swing", "bos", "choch", "fvg", "order_block", "liquidity_level", "liquidity_pool",
         "liquidity_sweep", "premium_zone", "discount_zone", "equilibrium"}


def by_type(objs, type_):
    return [o for o in objs if o["type"] == type_]


def test_every_object_has_the_common_shape():
    a = SMCEngine().analyze(make_candles(2000, "1h", seed=31), symbol=SYMBOL, timeframe="1h")
    objs = chart_objects(a.snapshot())
    assert {o["type"] for o in objs} == TYPES
    ids = [o["id"] for o in objs]
    assert len(ids) == len(set(ids))
    for o in objs:
        assert set(o) == KEYS
        assert o["shape"] in {"marker", "line", "box"}
        assert o["start_ts"] <= o["end_ts"]
        assert o["upper"] >= o["lower"]
        assert o["midpoint"] == pytest.approx((o["upper"] + o["lower"]) / 2)
        assert o["timeframe"] == "1h"
    json.dumps(objs)


def test_order_block_fvg_and_break_drawings():
    view = analyze(OB_MITIGATION).as_of(close_ts(10))
    objs = chart_objects(view)
    [bos] = by_type(objs, "bos")
    assert (bos["start_ts"], bos["end_ts"], bos["upper"], bos["shape"], bos["label"]) == (
        ts(2), ts(7), 104.0, "line", "BOS")
    ob = by_type(objs, "order_block")[0]
    assert (ob["start_ts"], ob["upper"], ob["lower"], ob["shape"]) == (ts(5), 102.0, 101.2, "box")
    assert ob["status"] == "invalidated" and ob["end_ts"] == close_ts(10)
    assert ob["metadata"]["extends_right"] is False
    assert ob["metadata"]["mitigation_pct"] == 100.0          # row 10 traded through it and closed below
    fvgs = {(f["direction"], f["start_ts"]): f for f in by_type(objs, "fvg")}
    for r in (6, 7):                                   # the rally's gaps, filled by row 9
        f = fvgs[("bullish", ts(r))]
        assert (f["status"], f["end_ts"], f["metadata"]["extends_right"]) == ("fully_mitigated", close_ts(9), False)
    early = fvgs[("bullish", ts(0))]                   # [100.5, 100.9]: row 10's low touches 100.9 only
    assert (early["status"], early["end_ts"], early["metadata"]["extends_right"]) == ("active", view.as_of_ts, True)
    assert fvgs[("bearish", ts(9))]["status"] == "active"   # rows 8-10, confirmed at row 10's close


def test_alive_objects_extend_to_the_view_time():
    view = analyze(OB_MITIGATION).as_of(close_ts(8))
    ob = by_type(chart_objects(view), "order_block")[0]
    assert ob["status"] == "active" and ob["end_ts"] == view.as_of_ts and ob["metadata"]["extends_right"]


def test_liquidity_lines_sweep_marker_and_premium_discount():
    view = analyze(EQH_SWEEP).as_of(close_ts(10))
    objs = chart_objects(view)
    pool = by_type(objs, "liquidity_pool")[0]
    assert (pool["label"], pool["upper"], pool["start_ts"], pool["status"]) == ("EQH", 103.05, ts(2), "swept")
    assert pool["end_ts"] == close_ts(10)
    sweep = by_type(objs, "liquidity_sweep")[0]
    assert sweep["shape"] == "marker" and sweep["upper"] == 103.3 and sweep["lower"] == 103.05
    assert sweep["direction"] == "bearish" and sweep["metadata"]["level"] == 103.05

    bull = by_type(chart_objects(analyze(mirror(EQH_SWEEP)).as_of(close_ts(10))), "liquidity_sweep")[0]
    assert bull["direction"] == "bullish"
    assert (bull["upper"], bull["lower"]) == (pytest.approx(96.95), pytest.approx(96.7))  # level above the wick

    view6 = analyze(EQH_SWEEP).as_of(close_ts(6))
    zones = {o["type"]: o for o in chart_objects(view6) if o["type"] in ("premium_zone", "discount_zone", "equilibrium")}
    assert (zones["premium_zone"]["lower"], zones["premium_zone"]["upper"]) == (pytest.approx(102.0), 103.0)
    assert (zones["discount_zone"]["lower"], zones["discount_zone"]["upper"]) == (101.0, pytest.approx(102.0))
    assert zones["equilibrium"]["upper"] == zones["equilibrium"]["lower"] == pytest.approx(102.0)
    assert zones["premium_zone"]["start_ts"] == ts(2)                      # earliest swing of the range


def test_swing_labels_and_unconfirmed_candidates():
    view = analyze(EQH_SWEEP).snapshot()
    swings = by_type(chart_objects(view), "swing")
    confirmed = [s for s in swings if s["metadata"]["confirmed"]]
    tentative = [s for s in swings if not s["metadata"]["confirmed"]]
    assert {s["label"] for s in confirmed} >= {"H", "L"}
    assert tentative and all(s["status"] == "unconfirmed" and s["label"].endswith("?") for s in tentative)
    assert all(s["status"] != "unconfirmed" for s in confirmed)


def test_chart_is_point_in_time():
    a = analyze(OB_MITIGATION)
    early = chart_objects(a.as_of(close_ts(6)))
    assert not by_type(early, "bos") and not by_type(early, "order_block")
    t = close_ts(6)
    assert all(o["metadata"].get("confirmation_ts", 0) <= t for o in early if o["metadata"]["confirmed"])


def test_filters():
    a = analyze(OB_MITIGATION)
    view = a.as_of(close_ts(10))
    every = chart_objects(view)
    active = chart_objects(view, active_only=True)
    # the bullish OB was invalidated at row 10; the bearish OB of row 10's CHoCH is new and active
    assert [o["direction"] for o in by_type(every, "order_block")] == ["bullish", "bearish"]
    assert [o["direction"] for o in by_type(active, "order_block")] == ["bearish"]
    assert by_type(active, "bos") and by_type(active, "choch")            # breaks are kept
    recent = chart_objects(view, since_ts=close_ts(9))
    assert len(recent) < len(every)
    assert all(o["end_ts"] >= close_ts(9) for o in recent)
