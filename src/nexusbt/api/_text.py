"""The forms of 3.9's format rules, for the first screen's text (T3.13d, #920): a ratio as a
percentage, a Sharpe with two decimals, a count, an amount in its currency, a figure that has
no value, and a place whose source is not built yet. Stored values are never rounded here;
only the text is."""

from __future__ import annotations

import math
from typing import Literal

from nexusbt.research._metrics import Value

MINUS = "\N{MINUS SIGN}"  # 3.9 writes a negative value with U+2212, not a hyphen
_SMALL = 0.05  # a percentage of a smaller size would print as 0.0% at one decimal


def _finite(x: float) -> None:
    """A NaN or an infinity has no form here: `figure` turns it into an n/a before it gets
    to one, and a caller that skips it has a bug, not a figure to print."""
    if not math.isfinite(x):
        raise ValueError(f"{x} has no printed form; use figure() for a metric")


def _signed(text: str, negative: bool) -> str:
    return (MINUS if negative else "") + text


def pct(ratio: float) -> str:
    """`0.094` as `9.4%`. A value that is not 0 but would read `0.0%` (under 0.05% in size) has
    two significant digits (`0.0040%`, minus `0.030%`); an exact 0, `-0.0` included, is `0.0%`."""
    _finite(ratio)
    if ratio == 0:
        return "0.0%"
    size = abs(ratio) * 100
    places = 1 if size >= _SMALL else 1 - math.floor(math.log10(size))
    return _signed(f"{size:.{places}f}", ratio < 0) + "%"


def decimals(value: float, places: int = 2) -> str:
    """A Sharpe, a t or a DSR: two decimals; a value that rounds to 0 has no sign."""
    _finite(value)
    text = f"{abs(value):.{places}f}"
    return _signed(text, value < 0 and float(text) != 0)


def count(n: int) -> str:
    return _signed(f"{abs(n):,}", n < 0)


def money(amount: float, currency: str) -> str:
    """KRW as an integer with commas, USD with two decimals (3.9); another currency's form is
    not written there, so it is not guessed. A negative amount has the minus sign of 3.9, and
    one that rounds to 0 has none."""
    _finite(amount)
    places = {"KRW": 0, "USD": 2}.get(currency)
    if places is None:
        raise NotImplementedError(f"amounts in {currency}: 3.9 gives the forms of KRW and USD only")
    text = f"{abs(amount):,.{places}f}"
    return _signed(text, amount < 0 and float(text.replace(",", "")) != 0)


def not_built(ticket: str) -> str:
    """3.9's "a line not built yet" form, naming what it waits for."""
    return f"n/a (not built yet; available after ticket {ticket})"


def figure(found: Value, form: Literal["pct", "dec2"] = "pct") -> str:
    """A metric as text, or `n/a ({reason})` where it has no value; never `nan` or `inf`."""
    if found.value is None:
        return f"n/a ({found.reason})"
    if not math.isfinite(found.value):
        return "n/a (no finite value)"
    return pct(found.value) if form == "pct" else decimals(found.value)
