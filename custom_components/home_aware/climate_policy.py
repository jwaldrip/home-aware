"""Plan one temperature change for all rooms sharing a thermostat."""

from dataclasses import dataclass
from decimal import Decimal
from math import ceil, floor, inf

from homeassistant.components.climate.const import ClimateEntityFeature, HVACMode
from homeassistant.core import State

from .common import Action, valid, value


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


def plan_climate(thermostat: State, rooms: list[Demand], base: float, unit: str) -> tuple[str, Action | None]:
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
        safe_low, safe_high, delta, default_step = 50, 89.6, 3, 1
        ambient_low, ambient_high = 32, 104
    else:
        safe_low, safe_high, delta, default_step = 10, 32, 5 / 3, 0.5
        ambient_low, ambient_high = 0, 40

    minimum = value(attrs.get("min_temp"))
    maximum = value(attrs.get("max_temp"))
    step = value(attrs.get("target_temp_step", default_step))
    target = value(attrs.get("temperature"))
    current = value(attrs.get("current_temperature"))
    baseline = value(base)
    if (minimum is None or maximum is None or step is None or not 0 < step <= maximum - minimum
            or target is None or not minimum <= target <= maximum or baseline is None
            or current is None or not ambient_low <= current <= ambient_high):
        return "invalid_thermostat", None

    # Translate each room's band into a rise or fall at the thermostat. The
    # most demanding edge sets the goal; the opposite edge limits other rooms' exposure.
    min_rise, max_rise = -inf, inf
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
        min_rise = max(min_rise, low - measured)
        max_rise = min(max_rise, high - measured)

    lower = max(minimum, safe_low, baseline - delta)
    upper = min(maximum, safe_high, baseline + delta)
    reason, requested = "baseline", baseline
    if min_rise > 0:
        if max_rise <= 0:
            return "conflicting_demand", None
        if thermostat.state != HVACMode.HEAT:
            return "mode_mismatch", None
        reason, requested = "heat", current + min_rise
        lower = max(lower, baseline)
        upper = min(upper, current + max_rise)
    elif max_rise < 0:
        if min_rise >= 0:
            return "conflicting_demand", None
        if thermostat.state != HVACMode.COOL:
            return "mode_mismatch", None
        reason, requested = "cool", current + max_rise
        lower = max(lower, current + min_rise)
        upper = min(upper, baseline)

    planned = _setpoint(requested, lower, upper, minimum, step)
    if planned is None or not lower <= planned <= upper:
        return "no_safe_target", None
    if abs(planned - target) < step / 2:
        return "steady", None
    return reason, Action("climate.set_temperature", (thermostat.entity_id,), {"temperature": planned})
