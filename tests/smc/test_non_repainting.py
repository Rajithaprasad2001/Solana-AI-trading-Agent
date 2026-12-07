"""Point-in-time guarantees: future candles can never change what was known at time T.

replay   analyse(candles[:j+1]).as_of(T) == analyse(all candles).as_of(T),  T = close of candle j
perturb  a different future (every candle after j changed) leaves as_of(T) unchanged
Both compare the full serialised view: objects, statuses, transitions, %, trend, zone,
tentative swings. The last test proves the harness detects a repainting engine.
"""

import pytest

from app.features import indicators
from app.smc import SMCConfig, SMCEngine
from app.smc import engine as engine_mod
from app.smc.verify import perturb_check, replay_check, sample_cuts
from tests.features.helpers import make_candles
from tests.smc.helpers import ALL_SCENARIOS, SMALL, SYMBOL, candles

CONFIGS = {
    "default": SMCConfig(),
    "small": SMALL,
    "variants": SMCConfig(swing_left=3, swing_right=2, break_mode="wick", fvg_mitigation_source="body",
                          ob_zone="candle", ob_require_fvg=True, ob_min_displacement_atr=0.5,
                          fvg_max_age_bars=50, ob_max_age_bars=60, liquidity_max_age_bars=40,
                          eq_tolerance_atr=0.3, sweep_min_excursion_atr=0.0),
}


def walk(n: int, seed: int, drop=()):
    df = make_candles(n, "1h", seed=seed)
    return df.drop(index=list(drop)).reset_index(drop=True) if drop else df


@pytest.mark.parametrize("name", CONFIGS)
def test_replay_every_cut_on_a_random_walk_with_gaps(name):
    df = walk(360, seed=3, drop=(150, 151, 260))
    res = replay_check(df, symbol=SYMBOL, timeframe="1h", config=CONFIGS[name], cuts=list(range(len(df) - 1)))
    assert res["cuts_checked"] == len(df) - 1
    assert res["mismatches"] == 0, res


@pytest.mark.parametrize("name", ALL_SCENARIOS)
def test_replay_every_cut_on_each_scenario(name):
    df = candles(ALL_SCENARIOS[name])
    res = replay_check(df, symbol=SYMBOL, timeframe="1h", config=SMALL, cuts=list(range(len(df) - 1)))
    assert res["mismatches"] == 0, res


@pytest.mark.parametrize("name", CONFIGS)
def test_a_different_future_does_not_change_the_past(name):
    df = walk(700, seed=5, drop=(300,))
    res = perturb_check(df, symbol=SYMBOL, timeframe="1h", config=CONFIGS[name],
                        cuts=sample_cuts(len(df), 60, seed=2), seed=9)
    assert res["mismatches"] == 0, res


def test_objects_only_change_after_confirmation():
    a = SMCEngine(SMALL).analyze(walk(800, seed=7, drop=(400,)), symbol=SYMBOL, timeframe="1h")
    for name, objs in a.collections().items():
        for o in objs:
            assert o.anchor_index <= o.confirm_index, (name, o.id)
            assert o.confirmation_ts == a.bars.close_ts(o.confirm_index)
            assert all(tr.ts > o.confirmation_ts for tr in o.transitions), (name, o.id)
            assert [tr.ts for tr in o.transitions] == sorted(tr.ts for tr in o.transitions)


def test_confirmation_delays_match_the_rules():
    cfg = SMALL
    a = SMCEngine(cfg).analyze(walk(800, seed=8), symbol=SYMBOL, timeframe="1h")
    for s in a.swings:
        assert s.confirm_index - s.anchor_index == cfg.swing_right == s.meta["confirmation_delay_bars"]
    for b in a.structure:
        assert b.confirm_index == b.anchor_index and b.meta["confirmation_delay_bars"] == 0
    for f in a.fvgs:
        assert f.confirm_index - f.anchor_index == 1 == f.meta["confirmation_delay_bars"]
    breaks = {b.id: b for b in a.structure}
    assert a.order_blocks
    for ob in a.order_blocks:
        assert ob.confirmation_ts == breaks[ob.meta["break_id"]].confirmation_ts
        assert ob.meta["confirmation_delay_bars"] == ob.confirm_index - ob.anchor_index
    for sw in a.sweeps:
        assert sw.confirm_index == sw.anchor_index
    levels = {o.id: o for o in a.liquidity_levels + a.liquidity_pools}
    for sw in a.sweeps:
        for level_id in sw.meta["swept_ids"]:
            assert levels[level_id].confirm_index < sw.confirm_index


def test_unconfirmed_pivots_are_never_presented_as_confirmed():
    a = SMCEngine(SMALL).analyze(walk(300, seed=11), symbol=SYMBOL, timeframe="1h")
    seen_tentative = 0
    for j in range(a.bars.n):
        t = a.bars.close_ts(j)
        view = a.as_of(t, include_tentative=True)
        assert all(s.confirm_index <= j for s in view.objects["swings"])
        confirmed = {(s.type, s.detection_ts) for s in view.objects["swings"]}
        for cand in view.tentative_swings:
            seen_tentative += 1
            assert cand["status"] == "unconfirmed" and cand["confirmable_at"] > t
            assert (cand["type"], cand["detection_ts"]) not in confirmed
    assert seen_tentative > 0


def test_harness_detects_a_repainting_pivot(monkeypatch):
    """A classic repainting bug: pivots 'confirmed' on their own candle. The replay must fail."""
    real = engine_mod.detect_swings

    def leaky(bars, cfg):
        highs, lows = real(bars, cfg)
        for s in highs + lows:
            s.confirm_index = s.anchor_index
            s.confirmation_ts = bars.close_ts(s.anchor_index)
        return highs, lows

    monkeypatch.setattr(engine_mod, "detect_swings", leaky)
    df = walk(200, seed=12)
    assert replay_check(df, symbol=SYMBOL, timeframe="1h", config=SMALL,
                        cuts=list(range(len(df) - 1)))["mismatches"] > 0


def test_harness_detects_a_future_leaking_indicator(monkeypatch):
    real = indicators.atr
    monkeypatch.setattr(indicators, "atr", lambda h, lo, c, p: real(h, lo, c, p).shift(-1))
    df = walk(200, seed=13)
    assert replay_check(df, symbol=SYMBOL, timeframe="1h", config=SMALL,
                        cuts=list(range(60, len(df) - 1)))["mismatches"] > 0
    assert perturb_check(df, symbol=SYMBOL, timeframe="1h", config=SMALL,
                         cuts=list(range(60, len(df) - 1, 7)))["mismatches"] > 0
