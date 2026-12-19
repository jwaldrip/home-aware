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


def _speeds(state: State) -> tuple[int, ...] | None:
    step = value(state.attributes.get("percentage_step", 1))
    if step is None or not 0 < step <= 100:
        return None
    if step <= 1:
        return _SPEEDS
    # Map thirds to actual speed positions, then use HA's floor convention.
    count = round(100 / step)
    return tuple(max(1, round(pct * count / 100)) * 100 // count for pct in _SPEEDS)


def _current(state: State, speeds: tuple[int, ...]) -> float | None:
    if state.state == "off":
        return 0
    current = value(state.attributes.get("percentage"))
    if current is not None and 0 < current <= 100:
        return current
    preset = str(state.attributes.get("preset_mode")).casefold()
    return speeds[_SPEED_NAMES.index(preset)] if preset in _SPEED_NAMES else None


def _regulate(
    state: State, reading: float | None, start: float, spacing: float, margin: float,
    sleeping: bool | None, reason: str, clear: str, *, sleep_speed: str | None = None,
    boost: str | None = None,
) -> tuple[str, Action | None]:
    """Use the observed power and speed for hysteresis at each of the three levels."""
    running = state.state == "on"
    if not boost and reading is not None:
        if reading <= start - margin:
            return _stop(state, clear)
        if not running and reading < start:
            return "below_threshold", None
    if sleeping is None:
        return "sleep_unknown", None

    features = state.attributes["supported_features"]
    if not running and not (features & FanEntityFeature.TURN_ON and features & FanEntityFeature.TURN_OFF):
        return "cannot_cycle_fan", None
    if not features & FanEntityFeature.SET_SPEED:
        if running:
            return "already_on", None
        if sleeping:
            return "no_sleep_speed", None
        return boost or reason, Action("fan.turn_on", (state.entity_id,), {})

    speeds = _speeds(state)
    if speeds is None:
        return "unknown_speed_step", None
    if sleeping and speeds[0] == 100:
        return "no_sleep_speed", None
    current = _current(state, speeds)
    if current is None:
        return "unknown_fan_speed", None

    level = 0
    if reading is not None:
        for index in (1, 2):
            threshold = start + index * spacing
            if reading >= threshold or (current >= speeds[index] - 1 and reading > threshold - margin):
                level = index
    if sleeping:
        cap = 1 if sleep_speed == "medium" else 0
        requested = speeds[min(level, cap)]
        if running and current <= requested + 1 and cap == 0:
            return "sleep_speed", None
        reason = "sleep_cap"
    elif boost == "cooking" or (boost == "preclean" and level < 2):
        requested = speeds[2 if boost == "cooking" else 1]
        reason = boost
    else:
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


def purifier_level(state: State) -> int | None:
    """Classify readback on the unit's own grid. Binary power has no quiet speed."""
    if _fan_block(state):
        return None
    if state.state == "off":
        return 0
    if not state.attributes["supported_features"] & FanEntityFeature.SET_SPEED:
        return 3
    speeds = _speeds(state)
    if speeds is None or (current := _current(state, speeds)) is None:
        return None
    if current <= speeds[0] + 1 and speeds[0] < 100:
        return 1
    return 2 if current <= speeds[1] + 1 and speeds[1] < 100 else 3


def exception_active(
    state: State, pm25: float | None, target: float, exception: float, sleep_speed: str,
) -> bool:
    """Keep an above-cap run until PM falls a fifth of the target below the exception."""
    pm25, target, exception = value(pm25), value(target), value(exception)
    if pm25 is None or target is None or exception is None or not exception > target > 0:
        return False
    if pm25 >= exception:
        return True
    if pm25 <= exception - target / 5:
        return False
    level = purifier_level(state)
    return level is not None and level > {"off": 0, "low": 1, "medium": 2}[sleep_speed]


def stop_purifier(state: State, reason: str) -> tuple[str, Action | None]:
    if block := _fan_block(state):
        return block, None
    return _stop(state, reason)


def cap_purifier(state: State, sleep_speed: str) -> tuple[str, Action | None]:
    """Reduce an existing run at bedtime without assuming any particle reading."""
    if block := _fan_block(state):
        return block, None
    if state.state == "off" or sleep_speed == "off":
        return _stop(state, "sleep_off")
    if not state.attributes["supported_features"] & FanEntityFeature.SET_SPEED:
        return _stop(state, "sleep_cap")
    speeds = _speeds(state)
    if speeds is None:
        return "unknown_speed_step", None
    if speeds[0] == 100:
        return _stop(state, "sleep_cap")
    current = _current(state, speeds)
    if current is None:
        return "unknown_fan_speed", None
    cap = speeds[1 if sleep_speed == "medium" else 0]
    if current <= cap + 1:
        return "sleep_speed", None
    return "sleep_cap", Action("fan.set_percentage", (state.entity_id,), {"percentage": cap})


def plan_purifier(
    state: State, pm25: float | None, target: float, sleeping: bool | None, *,
    sleep_speed: str = "low", exception: float = 0, preclean: bool = False, cooking: bool = False,
) -> tuple[str, Action | None]:
    """Filter at 1, 1.5 and 2 times the PM2.5 target. Stop at 80% of target."""
    if block := _fan_block(state):
        return block, None
    pm25, target = value(pm25), value(target)
    boost = None
    if sleeping is False:
        if cooking and pm25 is not None:
            boost = "cooking"
        elif preclean:
            boost = "preclean"
    if target is None or target <= 0 or (pm25 is None and not boost) or (pm25 is not None and pm25 < 0):
        return "missing_pm25_or_target", None
    reason = "pm25_high"
    if sleeping:
        if exception_active(state, pm25, target, exception, sleep_speed):
            sleeping = False
            reason = "pm25_exception"
        elif sleep_speed == "off":
            return _stop(state, "sleep_off")
    return _regulate(state, pm25, target, target / 2, target / 5, sleeping, reason, "pm25_clear",
                     sleep_speed=sleep_speed, boost=boost)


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


def ventilation(
    advice: list[str], complete: bool, outdoor: float | None, configured: bool, smoke_limit: float,
) -> tuple[str | None, list[str], str | None]:
    """Keep indoor warnings visible even when outside air rules out ventilation."""
    if configured:
        outdoor, smoke_limit = value(outdoor), value(smoke_limit)
        if outdoor is None or outdoor < 0 or smoke_limit is None or smoke_limit <= 0:
            return None, [*advice, "outdoor_unknown"], "unknown"
        if outdoor >= smoke_limit:
            return "keep_closed", [*advice, "outdoor_smoke"], "smoke"
    base = "ventilate" if advice else "within_limits" if complete else None
    return base, advice, "clear" if configured else None
