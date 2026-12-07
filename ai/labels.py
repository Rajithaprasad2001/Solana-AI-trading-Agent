"""Single source of truth for trading labels (audit fix C2).

Target labels created in features/indicators.py:
     1 -> BUY   (future 6h return > +0.5%)
     0 -> HOLD  (between -0.5% and +0.5%)
    -1 -> SELL  (future 6h return < -0.5%)
"""

from __future__ import annotations

BUY, HOLD, SELL = 1, 0, -1

SIGNAL_BY_LABEL: dict[int, str] = {
    BUY: "BUY",
    HOLD: "HOLD",
    SELL: "SELL",
}


def label_to_signal(label) -> str:
    """Map a model class label to BUY/HOLD/SELL.

    Unknown or non-integer labels map to HOLD: never trade on a value
    we do not understand.
    """
    try:
        as_int = int(label)
    except (TypeError, ValueError):
        return "HOLD"

    if as_int != label:  # e.g. 0.5 -> not a valid class
        return "HOLD"

    return SIGNAL_BY_LABEL.get(as_int, "HOLD")
