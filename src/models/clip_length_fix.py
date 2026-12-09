from __future__ import annotations

from enum import Enum


class ClipLengthFix(str, Enum):
    """What the operator chose to do with a stock or uploaded clip that is shorter than its scene (2026-12-09).

    SLOW: play the clip slower so it lasts as long as the scene (never more than 15% slower).
    HOLD: freeze the clip's last frame for the missing seconds (never more than 2 s).
    Never applied automatically; the original file is never changed (the fix is made on a copy at render).
    """

    SLOW = "slow"
    HOLD = "hold"
