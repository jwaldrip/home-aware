"""Shared controller inputs and action proposals."""

from dataclasses import dataclass
from math import isfinite

from homeassistant.core import State


@dataclass(frozen=True, slots=True)
class Action:
    service: str
    targets: tuple[str, ...]
    data: dict


def valid(state: State | None) -> bool:
    return state is not None and state.state not in ("unknown", "unavailable")


def value(raw) -> float | None:
    try:
        n = float(raw)
    except (ValueError, TypeError):
        return None
    return n if isfinite(n) else None
