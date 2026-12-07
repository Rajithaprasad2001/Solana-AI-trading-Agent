"""Multi-timeframe: HTF information is used only after the HTF candle has closed."""

import numpy as np
import pytest

from app.data.timeframes import timeframe_to_ms
from app.smc import MultiTimeframeSMC, SMCEngine
from app.smc.mtf import BREAK_CODE, TREND_CODE, normalize_timeframe, state_frame
from tests.features.helpers import make_candles, resample
from tests.smc.helpers import SMALL, SYMBOL

H, H4, D = (timeframe_to_ms(tf) for tf in ("1h", "4h", "1d"))


def frames(n_hours=24 * 90, seed=0):
    base = make_candles(n_hours, "1h", seed)
    return base, {"4h": resample(base, "1h", "4h"), "1d": resample(base, "1h", "1d")}


def build(base, ctx, base_tf="1h", cfg=SMALL):
    eng = SMCEngine(cfg)
    analyses = {base_tf: eng.analyze(base, symbol=SYMBOL, timeframe=base_tf)}
    analyses.update({tf: eng.analyze(df, symbol=SYMBOL, timeframe=tf) for tf, df in ctx.items()})
    return MultiTimeframeSMC(base_tf, analyses)


@pytest.fixture(scope="module")
def mtf():
    return build(*frames())


def test_htf_view_uses_only_closed_htf_candles(mtf):
    base = mtf.base.bars
    for i in range(0, base.n, 5):
        t = base.close_ts(i)
        for tf, view in mtf.view_at(t).items():
            step = timeframe_to_ms(tf)
            if view.last_candle_ts is None:
                continue
            assert view.last_candle_ts + step <= t                    # closed by t
            assert view.last_candle_ts + 2 * step > t                 # and it is the latest closed one
            for objs in view.objects.values():
                assert all(o.confirmation_ts <= t for o in objs)


def test_unclosed_htf_candle_cannot_change_the_view():
    base, ctx = frames(24 * 40, seed=1)
    mtf = build(base, ctx)
    t = int(base["timestamp"].iloc[24 * 30 + 2]) + H         # 3 hours into a 4h candle (and into a day)
    before = {tf: v.to_dict() for tf, v in mtf.view_at(t).items()}
    changed = {}
    for tf, df in ctx.items():
        df = df.copy()
        future = df["timestamp"] + timeframe_to_ms(tf) > t        # still open at t, or later
        assert future.any()
        df.loc[future, ["open", "high", "low", "close"]] *= 1.5
        changed[tf] = df
    after = {tf: v.to_dict() for tf, v in build(base, changed).view_at(t).items()}
    assert after == before


def test_alignment_frame_takes_the_latest_closed_htf_candle(mtf):
    frame = mtf.alignment_frame()
    decision = frame["timestamp"].to_numpy() + H
    for tf, step in (("4h", H4), ("1d", D)):
        src = frame[f"{tf}_source_ts"].to_numpy(dtype=float)
        known = np.isfinite(src)
        assert known.mean() > 0.95
        assert (src[known] + step <= decision[known]).all()
        assert (src[known] + 2 * step > decision[known]).all()


def test_alignment_frame_agrees_with_view_at(mtf):
    """Two independent implementations of the point-in-time rule give the same HTF state."""
    frame = mtf.alignment_frame()
    rows = range(0, len(frame), 7)
    checked = 0
    for i in rows:
        t = mtf.base.bars.close_ts(i)
        views = mtf.view_at(t)
        for tf in mtf.higher_timeframes:
            v = views[tf]
            got = frame.loc[i, f"{tf}_trend"]
            if np.isnan(got):
                continue
            assert got == TREND_CODE.get(v.trend, 0)
            assert frame.loc[i, f"{tf}_last_break"] == (
                BREAK_CODE[(v.last_break.type, v.last_break.direction)] if v.last_break else 0)
            rng = v.dealing_range
            if rng is not None and rng.meta["valid"]:
                assert frame.loc[i, f"{tf}_range_high"] == rng.upper
                assert frame.loc[i, f"{tf}_range_low"] == rng.lower
            else:
                assert np.isnan(frame.loc[i, f"{tf}_range_high"])
            checked += 1
    assert checked > 100


def test_state_frame_row_uses_only_its_own_past(mtf):
    a = mtf.analyses["4h"]
    full = state_frame(a)
    for j in (60, 200, 400):
        part = SMCEngine(SMALL).analyze(resample(make_candles(24 * 90, "1h", 0), "1h", "4h").iloc[: j + 1],
                                        symbol=SYMBOL, timeframe="4h")
        assert state_frame(part).iloc[j].equals(full.iloc[j])


def test_htf_gap_gives_unknown_not_stale_state():
    base, ctx = frames(24 * 60, seed=2)
    gap_start = int(ctx["4h"]["timestamp"].iloc[200])
    ctx["4h"] = ctx["4h"].drop(index=range(200, 206)).reset_index(drop=True)   # 24 hours of 4h candles missing
    frame = build(base, ctx).alignment_frame()
    decision = frame["timestamp"] + H
    inside = (decision >= gap_start + 2 * H4) & (decision < gap_start + 6 * H4)
    assert inside.any()
    assert frame.loc[inside, "4h_trend"].isna().all()


def test_all_five_timeframes():
    base = make_candles(288 * 45, "5m", seed=4)                     # 45 days of 5m candles
    ctx = {tf: resample(base, "5m", tf) for tf in ("15m", "1h", "4h")}
    ctx["1D"] = resample(base, "5m", "1d")                         # "1D" accepted as the daily key
    mtf = build(base, ctx, base_tf="5m")
    assert mtf.higher_timeframes == ["15m", "1h", "4h", "1d"]
    frame = mtf.alignment_frame()
    decision = frame["timestamp"].to_numpy() + timeframe_to_ms("5m")
    for tf in mtf.higher_timeframes:
        src = frame[f"{tf}_source_ts"].to_numpy(dtype=float)
        known = np.isfinite(src)
        assert known.any()
        assert (src[known] + timeframe_to_ms(tf) <= decision[known]).all()
    summary = mtf.alignment_summary()
    assert set(summary["higher"]) == {"15m", "1h", "4h", "1d"}
    for entry in summary["higher"].values():
        for key in ("trend_agreement_pct", "htf_bullish_pct", "htf_bearish_pct"):
            assert entry[key] is None or 0 <= entry[key] <= 100
    at = mtf.alignment_at()
    assert set(at["higher"]) == {"15m", "1h", "4h", "1d"}


def test_alignment_at_reports_htf_zone_and_agreement(mtf):
    at = mtf.alignment_at(mtf.base.bars.close_ts(1500))
    for tf, entry in at["higher"].items():
        assert entry["last_closed_candle_ts"] + timeframe_to_ms(tf) <= at["as_of_ts"]
        if at["base_trend"] and entry["trend"]:
            assert entry["aligned_with_base"] == (entry["trend"] == at["base_trend"])
        assert entry["base_price_zone"]["zone"] in {"premium", "discount", "equilibrium", "above_range",
                                                    "below_range", "undefined"}


def test_invalid_timeframe_combinations():
    base, ctx = frames(24 * 20, seed=3)
    eng = SMCEngine(SMALL)
    a1h = eng.analyze(base, symbol=SYMBOL, timeframe="1h")
    a4h = eng.analyze(ctx["4h"], symbol=SYMBOL, timeframe="4h")
    with pytest.raises(ValueError, match="not higher"):
        MultiTimeframeSMC("4h", {"4h": a4h, "1h": a1h})
    with pytest.raises(ValueError, match="base timeframe"):
        MultiTimeframeSMC("15m", {"1h": a1h})
    with pytest.raises(ValueError, match="for timeframe"):
        MultiTimeframeSMC("1h", {"1h": a1h, "1d": a4h})
    assert normalize_timeframe("1D") == "1d"
    with pytest.raises(ValueError, match="Unsupported"):
        normalize_timeframe("2h")
