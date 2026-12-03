"""Single source of the FnO position ``full`` label (F46 Phase 2, R3).

``full`` is the key the Manoeuvre page builds ``lotKey`` from (``full + "_L" + <lot index>``), so the
DB path (``/api/v1/portfolio/positions`` → ``_position_to_row``) and the Kite live path
(``/api/v1/experience/fno/manoeuvre/live``) must produce byte-identical strings. The logic below
was moved unchanged out of ``rita.api.v1.portfolio._position_to_row``. Pure, no I/O.

Examples: ``BANKNIFTY 60000 CE JAN`` (int-valued strike, float or int input), ``NIFTY 24512.5 PE
OCT``, ``BANKNIFTY FUT JAN``.
"""
from __future__ import annotations

from typing import Any, Optional


def position_full_label(underlying: Any, option_type: Optional[str], strike: Any, exp: str) -> str:
    """Return the ``full`` label exactly as ``_position_to_row`` always built it."""
    if option_type:
        strike_str = str(int(strike)) if strike and strike == int(strike) else str(strike)
        return f"{underlying} {strike_str} {option_type} {exp}"
    return f"{underlying} FUT {exp}"
