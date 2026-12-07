"""Turning a model's JSON into values Metaculus accepts. Pure functions."""
from __future__ import annotations

import datetime as dt
import math

PERCENTILES = (5, 10, 20, 40, 60, 80, 90, 95)
#: Log scoring makes certainty ruinous: one wrong 0% loses more than many right ones gain.
FLOOR, CEILING = 0.01, 0.99


class BadForecast(ValueError):
    """The answer cannot be used; it is dropped rather than repaired by guessing."""


def _number(value, what: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise BadForecast(f"{what} is not a number: {value!r}")
    return float(value)


def probability(value) -> float:
    """From a percentage, 0 to 100."""
    p = _number(value, "the probability")
    if not 0 <= p <= 100:
        raise BadForecast(f"the probability is not between 0 and 100: {p}")
    return min(CEILING, max(FLOOR, p / 100))


def options(answer, names: list[str]) -> list[tuple[str, float]]:
    """Every option exactly once, summing to 1, none below the floor."""
    if not isinstance(answer, list):
        raise BadForecast("no list of options")
    given: dict[str, float] = {}
    for row in answer:
        name = row.get("option") if isinstance(row, dict) else None
        if name not in names or name in given:
            raise BadForecast(f"unknown or repeated option: {name!r}")
        p = _number(row.get("percent"), f"the percent for {name}")
        if p < 0:
            raise BadForecast("a negative percent")
        given[name] = p
    if set(given) != set(names):
        raise BadForecast(f"missing options: {sorted(set(names) - set(given))}")
    total = sum(given.values())
    if not 90 <= total <= 110:
        raise BadForecast(f"the percents add up to {total:g}")
    floor = min(FLOOR, 0.5 / len(names))
    shares = {n: max(floor, given[n] / total) for n in names}
    total = sum(shares.values())
    return [(n, shares[n] / total) for n in names]


def increasing(values: dict, lower: float | None, upper: float | None) -> list[tuple[float, float]]:
    """(percentile 0-1, value) pairs, strictly increasing. Equal neighbours are nudged
    apart by a sliver of the range; values in the wrong order are refused."""
    got = [_number(values.get(f"p{p}"), f"percentile {p}") for p in PERCENTILES]
    if any(b < a for a, b in zip(got, got[1:])):
        raise BadForecast(f"percentiles are out of order: {got}")
    span = (upper - lower) if lower is not None and upper is not None and upper > lower else max(
        abs(got[-1] - got[0]), abs(got[-1]), 1.0)
    step = span * 1e-6
    out = [got[0]]
    for v in got[1:]:
        out.append(max(v, out[-1] + step))
    return [(p / 100, v) for p, v in zip(PERCENTILES, out)]


def timestamps(values: dict) -> dict:
    """ISO dates to seconds (UTC), for :func:`increasing`."""
    out = {}
    for p in PERCENTILES:
        raw = values.get(f"p{p}")
        if not isinstance(raw, str):
            raise BadForecast(f"percentile {p} is not a date: {raw!r}")
        try:
            when = dt.datetime.fromisoformat(raw.strip().replace("Z", "+00:00"))
        except ValueError as exc:
            raise BadForecast(f"percentile {p} is not a date: {raw!r}") from exc
        out[f"p{p}"] = (when if when.tzinfo else when.replace(tzinfo=dt.timezone.utc)).timestamp()
    return out
