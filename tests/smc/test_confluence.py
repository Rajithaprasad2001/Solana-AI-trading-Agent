"""Confluence report: transparent factors, documented reasons, no orders."""

import json

import pytest

from app.smc import ConfluenceConfig, MultiTimeframeSMC, SMCEngine, confluence_report
from app.smc.confluence import DEFAULT_WEIGHTS
from tests.features.helpers import make_candles, resample
from tests.smc.helpers import OB_MITIGATION, SMALL, SYMBOL, analyze, close_ts, mirror

FACTORS = ["structure", "break", "fvg", "order_block", "liquidity_sweep", "premium_discount", "htf_alignment"]


def report_at(rows, r, **kw):
    return confluence_report(analyze(rows).as_of(close_ts(r)), **kw)


def factor(rep, name):
    return next(f for f in rep["factors"] if f["name"] == name)


def test_factor_by_factor_on_a_known_scenario():
    """Close of row 9 in OB_MITIGATION: bullish BOS 2 candles ago, price 102.2 just above the
    bullish OB [101.2, 102.0] (mitigated 25%); the FVGs of the rally are fully mitigated, only the
    small bullish FVG [100.5, 100.9] of rows 0-1 is valid, 1.3 below price; discount."""
    a = analyze(OB_MITIGATION)
    view = a.as_of(close_ts(9))
    rep = confluence_report(view)
    assert [f["name"] for f in rep["factors"]] == FACTORS

    s = factor(rep, "structure")
    assert (s["bullish_points"], s["bearish_points"]) == (20.0, 0.0) and "bullish BOS" in s["reason"]
    b = factor(rep, "break")
    assert b["bullish_points"] == 15.0 and "2 candle(s) ago" in b["reason"]
    f = factor(rep, "fvg")
    fvg_pts = 10.0 * (1 - 1.3 / view.atr)
    assert f["bullish_points"] == pytest.approx(fvg_pts, abs=1e-3) and f["bearish_points"] == 0.0
    assert "bullish FVG [100.5, 100.9]" in f["reason"]
    ob = factor(rep, "order_block")
    ob_pts = 15.0 * (1 - 0.2 / view.atr)
    assert ob["bullish_points"] == pytest.approx(ob_pts, abs=1e-3) and ob["bearish_points"] == 0.0
    assert ob["evidence"][0]["mitigation_pct"] == pytest.approx(25.0)
    assert "ATR away" in ob["reason"]
    sw = factor(rep, "liquidity_sweep")
    assert sw["bullish_points"] == sw["bearish_points"] == 0.0
    pd_ = factor(rep, "premium_discount")
    assert pd_["bullish_points"] == 10.0 and "discount" in pd_["reason"]
    htf = factor(rep, "htf_alignment")
    assert htf["bullish_points"] == 0.0 and htf["reason"] == "no higher timeframe supplied"

    assert rep["bullish_score"] == pytest.approx(45.0 + fvg_pts + ob_pts, abs=1e-3)
    assert rep["bearish_score"] == 0.0
    assert rep["context_bias"] == "bullish"


def test_mirrored_market_gives_mirrored_scores():
    for r in range(0, len(OB_MITIGATION)):
        up, down = report_at(OB_MITIGATION, r), report_at(mirror(OB_MITIGATION), r)
        assert up["bullish_score"] == pytest.approx(down["bearish_score"], abs=1e-3)
        assert up["bearish_score"] == pytest.approx(down["bullish_score"], abs=1e-3)
        flip = {"bullish": "bearish", "bearish": "bullish", "neutral": "neutral"}
        assert flip[up["context_bias"]] == down["context_bias"]


def test_every_factor_is_explained_and_bounded():
    a = SMCEngine().analyze(make_candles(3000, "1h", seed=21), symbol=SYMBOL, timeframe="1h")
    for i in range(200, 3000, 97):
        rep = confluence_report(a.as_of(a.bars.close_ts(i)))
        total_bull = total_bear = 0.0
        for f in rep["factors"]:
            assert isinstance(f["reason"], str) and f["reason"]
            assert 0 <= f["bullish_points"] <= f["weight"] and 0 <= f["bearish_points"] <= f["weight"]
            if f["bullish_points"] or f["bearish_points"]:
                assert f["evidence"], f
            total_bull += f["bullish_points"]
            total_bear += f["bearish_points"]
        assert rep["bullish_score"] == pytest.approx(total_bull, abs=1e-3)
        assert rep["bearish_score"] == pytest.approx(total_bear, abs=1e-3)
        assert rep["net_score"] == pytest.approx(total_bull - total_bear, abs=1e-3)
        json.dumps(rep)


def test_report_never_contains_orders():
    rep = report_at(OB_MITIGATION, 9)
    assert rep["analysis_only"] is True and rep["orders_created"] == 0
    assert "not a trading signal" in rep["disclaimer"].lower()

    def keys(obj):
        if isinstance(obj, dict):
            for k, v in obj.items():
                yield k
                yield from keys(v)
        elif isinstance(obj, list):
            for v in obj:
                yield from keys(v)

    assert not {"signal", "action", "order", "orders", "side", "entry", "stop_loss", "take_profit"} & set(keys(rep))
    assert rep["context_bias"] in {"bullish", "bearish", "neutral"}


def test_htf_alignment_uses_views_at_the_same_time():
    base = make_candles(24 * 120, "1h", seed=6)
    eng = SMCEngine(SMALL)
    mtf = MultiTimeframeSMC("1h", {"1h": eng.analyze(base, symbol=SYMBOL, timeframe="1h"),
                                   "4h": eng.analyze(resample(base, "1h", "4h"), symbol=SYMBOL, timeframe="4h"),
                                   "1d": eng.analyze(resample(base, "1h", "1d"), symbol=SYMBOL, timeframe="1d")})
    t = mtf.base.bars.close_ts(24 * 100)
    views = mtf.view_at(t)
    rep = confluence_report(views["1h"], {"4h": views["4h"], "1d": views["1d"]})
    htf = factor(rep, "htf_alignment")
    expected_bull = sum(7.5 for tf in ("4h", "1d") if views[tf].trend == "bullish")
    expected_bear = sum(7.5 for tf in ("4h", "1d") if views[tf].trend == "bearish")
    assert (htf["bullish_points"], htf["bearish_points"]) == (expected_bull, expected_bear)
    assert [e["timeframe"] for e in htf["evidence"]] == ["4h", "1d"]
    with pytest.raises(ValueError, match="as of"):
        confluence_report(views["1h"], {"4h": mtf.analyses["4h"].as_of(t - 3_600_000)})


def test_config_validation_and_bias_threshold():
    with pytest.raises(ValueError):
        ConfluenceConfig(weights={"structure": 100.0})
    with pytest.raises(ValueError):
        ConfluenceConfig(weights={**DEFAULT_WEIGHTS, "fvg": -1.0})
    with pytest.raises(ValueError):
        ConfluenceConfig(recent_bars=0)
    assert sum(DEFAULT_WEIGHTS.values()) == 100.0
    rep = report_at(OB_MITIGATION, 9, cfg=ConfluenceConfig(bias_threshold=100.0))
    assert rep["context_bias"] == "neutral"
    assert rep["confluence_config"]["bias_threshold"] == 100.0


def test_before_any_structure_everything_is_zero():
    rep = report_at(OB_MITIGATION, 1)
    assert rep["bullish_score"] == rep["bearish_score"] == 0.0
    assert rep["context_bias"] == "neutral"
    assert "trend undefined" in factor(rep, "structure")["reason"]
