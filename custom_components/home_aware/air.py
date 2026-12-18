"""Room fan, particle filtration and humidity proposals. No service calls here."""

from math import ceil, floor, remainder

from homeassistant.components.fan import FanEntityFeature
from homeassistant.components.humidifier import HumidifierDeviceClass
from homeassistant.core import State

from .common import Action, valid, value

_SPEEDS = (33, 66, 100)  # HA maps an ordered list of three speeds to these percentages.
_SPEED_NAMES = ("low", "medium", "high")


def _fan_block(state: State) -> str | None:
    if not valid(state) or state.domain != "fan" or state.state not in ("on", "off"):
        return "fan_unavailable"
    features = state.attributes.get("supported_features")
    if not isinstance(features, int) or features < 0:
        return "unknown_fan_features"
    preset = state.attributes.get("preset_mode")
    if preset is not None and str(preset).casefold() not in _SPEED_NAMES:
        return "active_preset"
    return None


def _stop(state: State, reason: str) -> tuple[str, Action | None]:
    if state.state == "off":
        return "already_off", None
    if not state.attributes["supported_features"] & FanEntityFeature.TURN_OFF:
        return "cannot_turn_off", None
    return reason, Action("fan.turn_off", (state.entity_id,), {})


def _regulate(
    state: State, reading: float, start: float, spacing: float, margin: float,
    sleeping: bool | None, reason: str, clear: str,
) -> tuple[str, Action | None]:
    """Use the observed power and speed for hysteresis at each of the three levels."""
    running = state.state == "on"
    if reading <= start - margin:
        return _stop(state, clear)
    if not running and reading < start:
        return "below_threshold", None
    if sleeping is None:
        return "sleep_unknown", None

    attrs = state.attributes
    features = attrs["supported_features"]
    if not running and not (features & FanEntityFeature.TURN_ON and features & FanEntityFeature.TURN_OFF):
        return "cannot_cycle_fan", None
    if not features & FanEntityFeature.SET_SPEED:
        if running:
            return "already_on", None
        if sleeping:
            return "no_sleep_speed", None
        return reason, Action("fan.turn_on", (state.entity_id,), {})

    step = value(attrs.get("percentage_step", 1))
    if step is None or not 0 < step <= 100:
        return "unknown_speed_step", None
    speeds = _SPEEDS
    if step > 1:
        # Map thirds to actual speed positions, then use HA's floor convention.
        count = round(100 / step)
        speeds = tuple(max(1, round(pct * count / 100)) * 100 // count for pct in _SPEEDS)
    if sleeping and speeds[0] == 100:
        return "no_sleep_speed", None

    current = 0
    if running:
        current = value(attrs.get("percentage"))
        if current is None or not 0 < current <= 100:
            preset = str(attrs.get("preset_mode")).casefold()
            if preset not in _SPEED_NAMES:
                return "unknown_fan_speed", None
            current = speeds[_SPEED_NAMES.index(preset)]

    requested = speeds[0]
    if sleeping:
        if running and current <= requested + 1:
            return "sleep_speed", None
        reason = "sleep_cap"
    else:
        for level in (1, 2):
            threshold = start + level * spacing
            if reading >= threshold or (current >= speeds[level] - 1 and reading > threshold - margin):
                requested = speeds[level]
    # Some integrations round a third up rather than down on readback.
    if running and abs(current - requested) <= 1:
        return "steady", None
    service = "fan.set_percentage" if running else "fan.turn_on"
    return reason, Action(service, (state.entity_id,), {"percentage": requested})


def plan_fan(
    state: State, temperature: float | None, high: float | None, occupied: bool | None,
    sleeping: bool | None, unit: str,
) -> tuple[str, Action | None]:
    """Start at the upper comfort limit; step by 1 C and release half a step below."""
    if block := _fan_block(state):
        return block, None
    if occupied is False:
        return _stop(state, "vacant")
    if occupied is not True:
        return "occupancy_unknown", None
    if unit not in ("°C", "°F"):
        return "temperature_unit_unknown", None
    temperature, high = value(temperature), value(high)
    if temperature is None or high is None:
        return "missing_temperature_or_limit", None
    spacing = 1.8 if unit == "°F" else 1.0
    return _regulate(state, temperature, high, spacing, spacing / 2, sleeping, "warm_room", "room_cooled")


def plan_purifier(
    state: State, pm25: float | None, target: float, sleeping: bool | None,
) -> tuple[str, Action | None]:
    """Filter at 1, 1.5 and 2 times the PM2.5 target. Stop at 80% of target."""
    if block := _fan_block(state):
        return block, None
    pm25, target = value(pm25), value(target)
    if pm25 is None or pm25 < 0 or target is None or target <= 0:
        return "missing_pm25_or_target", None
    return _regulate(state, pm25, target, target / 2, target / 5, sleeping, "pm25_high", "pm25_clear")


def plan_humidity(
    state: State, humidity: float | None, low: float, high: float,
) -> tuple[str, Action | None]:
    """Adjust the native regulator of an already powered device, never its power or mode."""
    if not valid(state) or state.domain != "humidifier" or state.state != "on":
        return "humidity_device_not_running", None
    attrs = state.attributes
    kind = attrs.get("device_class")
    if kind not in (HumidifierDeviceClass.HUMIDIFIER, HumidifierDeviceClass.DEHUMIDIFIER):
        return "unknown_humidity_device", None
    if attrs.get("mode") not in (None, "normal", "auto"):
        return "active_humidity_mode", None
    humidity, low, high = value(humidity), value(low), value(high)
    if (humidity is None or not 0 <= humidity <= 100 or low is None or high is None
            or not 30 <= low < high <= 60):
        return "missing_humidity_or_range", None

    # HA has a MODES flag, but no setpoint flag. Require a reported target and limits.
    current = value(attrs.get("humidity"))
    minimum, maximum = value(attrs.get("min_humidity")), value(attrs.get("max_humidity"))
    step = value(attrs.get("target_humidity_step", 1))
    if (current is None or minimum is None or maximum is None or not 0 <= minimum <= current <= maximum <= 100
            or step is None or not 0 < step <= 100):
        return "unknown_humidity_capability", None
    humidify = kind == HumidifierDeviceClass.HUMIDIFIER
    if (humidify and humidity >= low and current <= high) or (not humidify and humidity <= high and current >= low):
        return "humidity_satisfied", None

    # The service accepts whole percentages. Choose the nearest in-band step at the
    # dry end for a humidifier and the wet end for a dehumidifier.
    candidates = range(ceil(max(low, minimum)), floor(min(high, maximum)) + 1)
    for target in candidates if humidify else reversed(candidates):
        if abs(remainder(target - minimum, step)) < 1e-6:
            if target == current:
                return "steady", None
            reason = "humidifier_target" if humidify else "dehumidifier_target"
            return reason, Action("humidifier.set_humidity", (state.entity_id,), {"humidity": target})
    return "no_safe_humidity_target", None


def advisories(
    co2: float | None, voc: float | None, co2_limit: float, voc_limit: float,
) -> list[str]:
    """Report CO2 (ppm) and VOC (ppb) separately. Neither controls filtration."""
    alerts = []
    for reading, limit, reason in ((co2, co2_limit, "co2_high"), (voc, voc_limit, "voc_high")):
        reading, limit = value(reading), value(limit)
        if reading is not None and limit is not None and reading >= limit > 0:
            alerts.append(reason)
    return alerts
