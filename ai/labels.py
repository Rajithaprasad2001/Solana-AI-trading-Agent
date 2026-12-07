"""Legacy import path. The label definition lives in app/ml/labels.py.

     1 -> BUY   0 -> HOLD   -1 -> SELL   (unknown -> HOLD)
"""

from __future__ import annotations

import os
import sys

_BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _BASE not in sys.path:
    sys.path.insert(0, _BASE)

from app.ml.labels import BUY, HOLD, SELL, SIGNAL_BY_LABEL, label_to_signal  # noqa: E402,F401
