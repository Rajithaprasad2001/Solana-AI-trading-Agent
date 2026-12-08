"""C8: main.py must not print 'Risk Check : PASSED' for a rejected trade."""

import pandas as pd
import pytest

import main


def _patch_cycle(monkeypatch, confidence):
    df = pd.DataFrame({"Close": [100.0]})
    monkeypatch.setattr(main, "get_market_data", lambda: df)
    monkeypatch.setattr(main, "create_features", lambda d: d)
    monkeypatch.setattr(
        main,
        "predict",
        lambda: {
            "signal": "BUY",
            "prediction": 1,
            "price": 100.0,
            "probabilities": [1 - confidence - 0.01, 0.01, confidence],
        },
    )


def test_low_confidence_trade_is_reported_as_rejected(monkeypatch, capsys):
    # 0.57 passes the strategy filter (0.55) but fails the risk filter (0.60)
    _patch_cycle(monkeypatch, confidence=0.57)
    main.run_trading_cycle()
    out = capsys.readouterr().out

    assert "REJECTED BY RISK MANAGER" in out
    assert "LOW_CONFIDENCE" in out
    assert "Risk Check : PASSED" not in out


def test_approved_trade_still_reports_passed(monkeypatch, capsys):
    _patch_cycle(monkeypatch, confidence=0.70)
    main.run_trading_cycle()
    out = capsys.readouterr().out

    assert "Risk Check : PASSED" in out
    assert "Execution  : PAPER ONLY" in out
