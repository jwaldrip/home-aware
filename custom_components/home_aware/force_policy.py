"""Plan a forced cycle. Ownership and thermostat commands belong to the controller."""

from datetime import datetime, time

from .climate_policy import (
    RECOVERY_MARGIN, Demand, _setpoint, comfort_band, zone_extremes, zone_limits,
)
from .common import value
from .measurements import convert

CONFIRM = 180
REST = 600
MAX_RUN = 7200
STARTS = 24


def in_window(cfg: dict, local_datetime: datetime) -> bool:
    """Evaluate a half-open window in Home Assistant's local wall time."""
    if cfg["window"] == "all_day":
        return True
    start = time.fromisoformat(cfg["start"])
    end = time.fromisoformat(cfg["end"])
    now = local_datetime.time()
    if start > end:
        return now >= start or now < end
    return start <= now < end


def force_target(cfg: dict, mode: str, native_grid: tuple[str, float, float], step: float) -> float | None:
    """Round inward on the thermostat's native grid, then return system units."""
    unit = cfg.get("unit")
    bounds = zone_limits((cfg.get("floor"), cfg.get("ceiling")), unit)
    native, minimum, maximum = native_grid
    minimum, maximum, step = value(minimum), value(maximum), value(step)
    if (bounds is None or native not in ("°F", "°C") or minimum is None or maximum is None
            or step is None or not 0 < step <= maximum - minimum or mode not in ("heat", "cool")):
        return None
    goal = value(cfg.get(f"{mode}_to"))
    if goal is None:
        return None
    lower, upper = bounds
    if mode == "heat":
        upper = min(goal, upper)
    else:
        lower = max(goal, lower)
    tick = _setpoint(convert(goal, unit, native),
                     max(minimum, convert(lower, unit, native)),
                     min(maximum, convert(upper, unit, native)), minimum, step)
    planned = convert(tick, native, unit)
    return planned if planned is not None and lower <= planned <= upper else None


def plan_force(cfg: dict, rooms: list[Demand], memory: dict, now: float) -> tuple[str, str | None]:
    """Plan within an active window, with the priority room first.

    Only want, want_since and want_limit change here. The last key latches a
    limit-driven request through the run so it stops at the recovery margin.
    The controller records actual starts and ends after acknowledgement.
    """
    action = memory.get("action")
    running = action in ("heat", "cool")

    def clear(reason, intent=None):
        memory.pop("want", None)
        memory.pop("want_since", None)
        if not running or intent == "off":
            memory.pop("want_limit", None)
        return reason, intent

    if cfg.get("strategy") != "forced":
        return clear("not_forced")
    mode = memory.get("mode")
    if mode not in ("off", "heat", "cool"):
        return clear("unrestorable_mode")
    unit = cfg.get("unit")
    bounds = zone_limits((cfg.get("floor"), cfg.get("ceiling")), unit)
    if bounds is None:
        return clear("invalid_limits")
    floor, ceiling = bounds
    coldest, hottest, complete = zone_extremes(rooms, unit)
    at_floor, at_ceiling = coldest <= floor, hottest >= ceiling
    # A known stop cannot wait for another sensor, the demand timer or a cap.
    if at_floor and at_ceiling:
        return clear("conflicting_limits", "off" if running else None)
    if action == "heat" and at_ceiling:
        return clear("ceiling", "off")
    if action == "cool" and at_floor:
        return clear("floor", "off")
    if running and now - memory["since"] >= MAX_RUN:
        return clear("max_run", "off")
    if not complete:
        return clear("invalid_room_temperature")

    priority = rooms[0]
    if not isinstance(priority.sleeping, bool):
        return clear("unknown_sleep")
    band = comfort_band(priority, unit)
    if band is None:
        return clear("invalid_comfort_band")
    low, high = band
    heat_to, cool_to = value(cfg.get("heat_to")), value(cfg.get("cool_to"))
    if heat_to is None or cool_to is None or not floor <= cool_to < low < high < heat_to <= ceiling:
        return clear("invalid_force_targets")
    temp = value(priority.temperature)

    if running:
        if at_floor or at_ceiling:
            memory["want_limit"] = True
        if memory.get("want_limit"):
            margin = RECOVERY_MARGIN[unit]
            satisfied = (coldest >= floor + margin and temp >= low if action == "heat"
                         else hottest <= ceiling - margin and temp <= high)
        else:
            satisfied = temp > high if action == "heat" else temp < low
        if satisfied:
            return clear("satisfied", "off")
        return "running", None

    if at_floor or at_ceiling:
        want = "heat" if at_floor else "cool"
    elif temp < low or temp > high:
        want = "heat" if temp < low else "cool"
        # A small overshoot after shutdown is not a reason to run the
        # opposite equipment. Hard room limits above still take precedence.
        if action == "off" and memory.get("last_direction") not in (None, want):
            margin = RECOVERY_MARGIN[unit]
            if (want == "heat" and temp > low - margin) or (want == "cool" and temp < high + margin):
                return clear("coasting")
    else:
        return clear("in_band")

    if memory.get("want") != want or memory["want_since"] > now:
        memory.update(want=want, want_since=now)
    memory["want_limit"] = at_floor or at_ceiling
    if now - memory["want_since"] < CONFIRM:
        return "confirming", None
    last_end = memory.get("last_end")
    if action == "off":
        last_end = max(memory["since"], last_end) if last_end is not None else memory["since"]
    if last_end is not None and now - last_end < REST:
        return "resting", None
    if sum(t > now - 86400 for t in memory.get("starts", ())) >= STARTS:
        return "start_cap", "release" if action == "off" else None
    if mode != "off" and mode != want:
        return "reversal", "off"
    return want, want
