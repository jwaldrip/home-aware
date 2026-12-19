"""Resolve light groups to individual bulbs, never to an area-wide service call."""

from homeassistant.core import HomeAssistant

from .common import Action, valid, value
from .measurements import measure


def leaves(hass: HomeAssistant, ids, protected=()) -> tuple[str, ...]:
    """Reject cycles and unsafe group members. Preserve order and deduplicate."""
    result = {}

    def visit(eid, path):
        if not isinstance(eid, str) or eid in path or len(path) > 8 or not eid.startswith("light."):
            raise ValueError("invalid_group")
        if eid in protected:
            raise ValueError("protected_light")
        state = hass.states.get(eid)
        if not valid(state):
            raise ValueError("missing_light")
        members = state.attributes.get("entity_id")
        if members is not None:
            if not members or not isinstance(members, (list, tuple, set, frozenset)):
                raise ValueError("invalid_group")
            for member in members:
                visit(member, path | {eid})
        else:
            if state.attributes.get("is_hue_group") or state.attributes.get("hue_type") in ("room", "zone"):
                raise ValueError("invalid_group")
            if not set(state.attributes.get("supported_color_modes") or ()) - {"onoff", "unknown"}:
                raise ValueError("power_relay")
            result[eid] = None

    for eid in ids:
        visit(eid, set())
    return tuple(result)


def safe_targets(hass, cfg, targets):
    """Validate the saved leaf set before every entry, adjustment or wake step."""
    try:
        current = leaves(hass, cfg["lights"], cfg.get("protected", []))
    except ValueError as err:
        return str(err)
    if not current or set(current) != set(targets):
        return "group_changed"
    if any(not hass.states.is_state(eid, "on") for eid in cfg.get("protected", [])):
        return "power_unavailable"
    return None


def color_bounds(attrs):
    return attrs.get("min_color_temp_kelvin") or 2000, attrs.get("max_color_temp_kelvin") or 6500


def light_data(hass, targets, brightness, kelvin):
    """Only request a color temperature within every tunable bulb's range."""
    lower, upper = 0, float("inf")
    for eid in targets:
        attrs = hass.states.get(eid).attributes
        if "color_temp" in attrs.get("supported_color_modes", ()):
            low, high = color_bounds(attrs)
            lower, upper = max(lower, low), min(upper, high)
    data = {"brightness_pct": brightness}
    if lower and lower <= upper:
        data["color_temp_kelvin"] = min(upper, max(lower, kelvin))
    return data


def sun_fraction(hass):
    sun = hass.states.get("sun.sun")
    elevation = value(sun.attributes.get("elevation")) if valid(sun) else None
    return None if elevation is None else min(1, max(0, (elevation + 6) / 21))


def light_plan(hass, cfg, targets, edge, sleeping, now, *, night=False, spill=False, daylight=False):
    """Ordinary adaptation never lights an off bulb outside an entry."""
    if reason := safe_targets(hass, cfg, targets):
        return reason, None
    lit = [eid for eid in targets if hass.states.is_state(eid, "on")]
    if edge == "exit":
        return ("vacant", Action("light.turn_off", tuple(lit), {})) if lit else ("already_off", None)
    if sleeping is not False:
        return "sleep_or_unknown", None
    if edge == "enter":
        if lit:
            return "already_on", None
        lux = measure(hass, "illuminance", cfg.get("illuminance", ()), now)
        if cfg.get("illuminance") and lux is None:
            return "missing_lux", None
        if lux is not None and lux >= cfg["dark_below"]:
            return "daylight", None
        if daylight:
            return "neighbor_daylight", None
    elif not lit:
        return "already_off", None

    if night:
        brightness, kelvin = cfg["bedtime_brightness"], cfg["bedtime_kelvin"]
    else:
        fraction = sun_fraction(hass)
        if fraction is None:
            return "missing_sun", None
        brightness = round(cfg["night_brightness"] + fraction * (cfg["day_brightness"] - cfg["night_brightness"]))
        kelvin = round(cfg["night_kelvin"] + fraction * (cfg["day_kelvin"] - cfg["night_kelvin"]))
    if spill:
        brightness = min(brightness, cfg.get("bedtime_brightness", 10), 10)
        kelvin = min(kelvin, cfg.get("bedtime_kelvin", 2200))
    selected = []
    for eid in targets if edge == "enter" else lit:
        state = hass.states.get(eid)
        a = state.attributes
        temp = "color_temp" in a.get("supported_color_modes", ())
        low, high = color_bounds(a)
        if edge != "enter":
            if (now - state.last_updated.timestamp() < 15 or a.get("effect") not in (None, "off", "no_effect")
                    or a.get("color_mode") not in ("color_temp", "brightness")):
                continue
            actual = (a.get("brightness") or 0) / 2.55
            if spill:
                # A neighbor can dim a lit bulb, never raise one or restart an off bulb.
                if actual <= brightness + 0.5:
                    continue
            else:
                if night and actual < brightness:
                    continue
                diff = abs(actual - brightness)
                if diff < 5 and (not temp or abs((a.get("color_temp_kelvin") or 0) - min(high, max(low, kelvin))) < 200):
                    continue
        selected.append(eid)
    if not selected:
        return "neighbor_sleep_cap" if spill else "steady", None
    return ("neighbor_sleep_cap" if spill else edge), Action(
        "light.turn_on", tuple(selected), light_data(hass, selected, brightness, kelvin))
