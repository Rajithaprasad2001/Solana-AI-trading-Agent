"""Performance metrics, uncertainty, verdict rule, frozen protocol."""

import json
from decimal import Decimal

import numpy as np
import pytest

from app.backtest import protocol as P
from app.backtest.config import BacktestConfig
from app.backtest.engine import BacktestResult
from app.backtest.metrics import (MIN_TRADES, block_bootstrap_sharpe, bootstrap_mean, compute_metrics, daily_equity,
                                  drawdown_stats, verdict)
from app.risk.money import D
from tests.backtest.helpers import H, T0

DAY = 24 * H


def _trade(i, pnl, r, side="BUY", hours=5):
    return {"net_pnl": str(pnl), "r_multiple": str(r), "return_on_notional": str(Decimal(pnl) / 5000),
            "entry_ts": T0 + i * DAY, "exit_ts": T0 + i * DAY + hours * H, "side": side,
            "exit_reasons": ["take_profit" if pnl > 0 else "stop_loss"]}


def _result(equities, trades, fees="10", slip="5"):
    curve = [(T0 + (k + 1) * DAY, D(e), D(e), D(0), D(0), 0) for k, e in enumerate(equities)]
    peak = D(10000)
    fixed = []
    for c in curve:
        peak = max(peak, c[1])
        fixed.append((*c[:4], (peak - c[1]) / peak, c[5]))
    return BacktestResult(strategy="t", config=BacktestConfig(), risk_config_id="r", start_ms=T0,
                          end_ms=curve[-1][0], curve=fixed, trades=trades, stats={}, rejections={}, risk_rejections={},
                          first_rejection={}, events=[], event_counts={}, kill_switch={}, strategy_info={},
                          candles=len(curve), seconds=0.0, initial_balance=D(10000),
                          totals={"fees": D(fees), "slippage": D(slip), "funding": D(0), "realized_pnl": D(0)})


def test_trade_metrics_by_hand():
    trades = [_trade(0, 200, 2), _trade(1, -100, -1), _trade(2, -100, -1), _trade(3, 300, 3, side="SELL"),
              _trade(4, -100, -1)]
    m = compute_metrics(_result([10200, 10100, 10000, 10300, 10200], trades))
    assert m["trades"] == 5 and m["winning"] == 2 and m["losing"] == 3
    assert m["win_rate"] == 0.4 and m["profit_factor"] == round(500 / 300, 4)
    assert m["avg_win"] == 250 and m["avg_loss"] == -100 and m["expectancy"] == 40
    assert m["expectancy_r"] == 0.4 and m["max_consecutive_losses"] == 2
    assert m["net_pnl"] == 200 and m["net_return"] == 0.02
    assert m["gross_pnl"] == 215 and m["total_costs"] == 15             # gross = net + fees + slippage
    assert m["max_drawdown"] == pytest.approx(200 / 10200, abs=1e-6)        # 10200 -> 10000
    assert m["long"]["trades"] == 4 and m["short"]["trades"] == 1 and m["short"]["net_pnl"] == 300
    assert m["avg_holding_hours"] == 5
    assert m["verdict"]["code"] == "insufficient_trades"


def test_daily_equity_and_monthly_returns():
    eq = [10000 + 10 * k for k in range(60)]
    m = compute_metrics(_result(eq, []))
    d = daily_equity(_result(eq, []).curve, D(10000), T0)
    assert d.iloc[0] == 10000 and len(d) == 61
    assert sum(1 for _ in m["monthly_returns"]) >= 2
    assert m["sharpe"] is None or m["sharpe"] > 0                       # steadily rising equity
    assert m["verdict"]["code"] == "no_trades"


def test_bootstrap_is_seeded_and_brackets_the_mean():
    x = np.random.default_rng(0).normal(0.1, 1, 200)
    a, b = bootstrap_mean(x), bootstrap_mean(x)
    assert a == b and a["ci95"][0] < x.mean() < a["ci95"][1]
    assert bootstrap_mean(x[:3]) is None
    r = np.random.default_rng(1).normal(0.001, 0.02, 120)
    s = block_bootstrap_sharpe(r)
    assert s == block_bootstrap_sharpe(r) and s["ci95"][0] < s["ci95"][1]


def test_verdict_rule():
    boot = {"ci95": [0.05, 0.4]}
    assert verdict({"trades": MIN_TRADES - 1, "bootstrap_mean_r": boot}, 0.1)["code"] == "insufficient_trades"
    assert verdict({"trades": 40, "bootstrap_mean_r": boot}, 0.1)["code"] == "positive_expectancy_evidence"
    assert verdict({"trades": 40, "bootstrap_mean_r": {"ci95": [-0.1, 0.4]}}, 0.1)["code"] == "no_evidence_of_edge"
    assert verdict({"trades": 40, "bootstrap_mean_r": boot}, -0.01)["code"] == "no_evidence_of_edge"


def test_drawdown_stats():
    r = _result([10500, 10000, 9800, 10600, 10400, 10700], [])
    d = drawdown_stats(r.curve)
    assert d["max_drawdown"] == pytest.approx(700 / 10500, abs=1e-6) and d["episodes"] == 2


def test_protocol_is_stable_and_complete():
    doc = P.protocol_document()
    assert P.protocol_hash(doc) == P.protocol_hash(P.protocol_document())
    for key in ("data", "periods", "strategies", "risk_config", "backtest_config", "decision_rule", "primary",
                "execution", "metrics", "ml", "diagnostic_variant"):
        assert key in doc
    assert doc["backtest_config"]["spot"]["mode"] == "spot"
    assert P.PERIODS["validation"][1] == P.PERIODS["test"][0]           # contiguous, non-overlapping blocks
    assert all("ml_only" not in v and "ml_smc" not in v for (p, _), v in P.PLAN.items() if p != "test")


def test_lock_refuses_a_changed_protocol(tmp_path, monkeypatch):
    path = tmp_path / "lock.json"
    with pytest.raises(P.ProtocolError):
        P.check_lock(path)
    body = P.lock(path)
    assert P.check_lock(path) == body["sha256"]
    data = json.loads(path.read_text())
    data["sha256"] = "0" * 64
    path.write_text(json.dumps(data))
    with pytest.raises(P.ProtocolError):
        P.check_lock(path)
    with pytest.raises(P.ProtocolError):
        P.lock(path)                                                   # never silently overwritten
