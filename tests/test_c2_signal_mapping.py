"""C2: labels are 1=BUY, 0=HOLD, -1=SELL everywhere."""

import numpy as np
import pytest

from ai.labels import label_to_signal
from ai.predictor import class_to_signal


@pytest.mark.parametrize("fn", [label_to_signal, class_to_signal])
@pytest.mark.parametrize(
    "label, expected",
    [
        (1, "BUY"),
        (0, "HOLD"),  # was mapped to SELL
        (-1, "SELL"),  # was mapped to HOLD
        (np.int64(1), "BUY"),
        (np.int64(0), "HOLD"),
        (np.int64(-1), "SELL"),
        (1.0, "BUY"),
    ],
)
def test_label_mapping(fn, label, expected):
    assert fn(label) == expected


@pytest.mark.parametrize("bad", [2, -2, 0.5, None, "x", np.nan])
def test_unknown_labels_never_trade(bad):
    assert label_to_signal(bad) == "HOLD"


def test_mapping_matches_target_definition():
    # features/indicators.py: future > +0.5% -> 1 (BUY), < -0.5% -> -1 (SELL)
    from ai.labels import BUY, HOLD, SELL

    assert (BUY, HOLD, SELL) == (1, 0, -1)
