"""Plan one temperature change for all rooms sharing a thermostat."""

from dataclasses import dataclass
from decimal import Decimal
from math import ceil, floor, inf

from homeassistant.components.climate.const import ClimateEntityFeature, HVACMode
from homeassistant.core import State

from .common import Action, valid, value
from .measurements import convert


@dataclass(frozen=True, slots=True)
class Demand:
    area: str
    temperature: float | None
    low: float | None
    high: float | None
    occupied: bool | None
    sleeping: bool | None
    sleep_low: float
    sleep_high: float
    requesting: bool = True


def _setpoint(requested: float, lower: float, upper: float, minimum: float, step: float) -> float | None:
    """Choose the nearest legal device tick, including nonzero grid offsets."""
    if lower > upper:
        return None
    # Decimal keeps ticks like 0.1 on the correct side of an inclusive limit.
    origin, size, low, high, goal = (Decimal(str(n)) for n in (minimum, step, lower, upper, requested))
    first = ceil((low - origin) / size)
    last = floor((high - origin) / size)
    if first > last:
        return None
    tick = min(last, max(first, round((goal - origin) / size)))
    return float(origin + tick * size)


def plan_climate(
    thermostat: State, rooms: list[Demand], base: float, unit: str,
    *, native_grid: tuple[str, float, float] | None = None,
) -> tuple[str, Action | None]:
    """Offset the manual baseline by at most 3 °F, never the previous proposal."""
    if not valid(thermostat) or thermostat.domain != "climate":
        return "thermostat_unavailable", None
    if thermostat.state not in (HVACMode.HEAT, HVACMode.COOL):
        return "unsupported_mode", None
    attrs = thermostat.attributes
    features = attrs.get("supported_features")
    if (not isinstance(features, int) or isinstance(features, bool) or features < 0
            or not features & ClimateEntityFeature.TARGET_TEMPERATURE
            or attrs.get("target_temp_low") is not None or attrs.get("target_temp_high") is not None):
        return "unsupported_target", None
    if unit not in ("°C", "°F") or attrs.get("temperature_unit", unit) != unit:
        return "unit_mismatch", None
    if unit == "°F":
        safe_low, safe_high, delta = 50, 89.6, 3
        ambient_low, ambient_high = 32, 104
    else:
        safe_low, safe_high, delta = 10, 32, 5 / 3
        ambient_low, ambient_high = 0, 40

    # Core reports temperatures rounded in system units, but steps in device units.
    native, minimum, maximum = native_grid or (unit, attrs.get("min_temp"), attrs.get("max_temp"))
    minimum, maximum = value(minimum), value(maximum)
    step = value(attrs.get("target_temp_step"))
    target = value(attrs.get("temperature"))
    current = value(attrs.get("current_temperature"))
    baseline = value(base)
    if (native not in ("°C", "°F") or minimum is None or maximum is None
            or step is None or not 0 < step <= maximum - minimum
            or target is None or not minimum <= convert(target, unit, native) <= maximum or baseline is None
            or current is None or not ambient_low <= current <= ambient_high):
        return "invalid_thermostat", None

    # Translate each room's band into a rise or fall at the thermostat. The
    # most demanding edge sets the goal; the opposite edge limits other rooms' exposure.
    min_rise, max_rise = -inf, inf
    guard_low, guard_high = -inf, inf
    for room in rooms:
        if not isinstance(room.occupied, bool) or not isinstance(room.sleeping, bool):
            return "unknown_presence", None
        if not room.occupied and not room.sleeping:
            continue
        measured = value(room.temperature)
        if measured is None or not ambient_low <= measured <= ambient_high:
            return "invalid_room_temperature", None
        low = value(room.sleep_low if room.sleeping else room.low)
        high = value(room.sleep_high if room.sleeping else room.high)
        if low is None or high is None or low < safe_low or high > safe_high or low + 0.5 > high:
            return "invalid_comfort_band", None
        guard_low = max(guard_low, low - measured)
        guard_high = min(guard_high, high - measured)
        if room.requesting:
            min_rise = max(min_rise, low - measured)
            max_rise = min(max_rise, high - measured)

    lower = max(safe_low, baseline - delta)
    upper = min(safe_high, baseline + delta)
    reason, requested = "baseline", baseline
    if min_rise > 0:
        if guard_high <= 0:
            return "conflicting_demand", None
        if thermostat.state != HVACMode.HEAT:
            return "mode_mismatch", None
        reason, requested = "heat", current + min_rise
        lower = max(lower, baseline)
        upper = min(upper, current + guard_high)
    elif max_rise < 0:
        if guard_low >= 0:
            return "conflicting_demand", None
        if thermostat.state != HVACMode.COOL:
            return "mode_mismatch", None
        reason, requested = "cool", current + max_rise
        lower = max(lower, current + guard_low)
        upper = min(upper, baseline)
    elif ((baseline > target and baseline > current + guard_high)
          or (baseline < target and baseline < current + guard_low)):
        return "conflicting_demand", None

    tick = _setpoint(requested=convert(requested, unit, native),
                     lower=max(minimum, convert(lower, unit, native)),
                     upper=min(maximum, convert(upper, unit, native)),
                     minimum=minimum, step=step)
    planned = convert(tick, native, unit)
    if planned is None or not lower <= planned <= upper:
        return "no_safe_target", None
    if abs(tick - convert(target, unit, native)) < step / 2:
        return "steady", None
    return reason, Action("climate.set_temperature", (thermostat.entity_id,), {"temperature": planned})
