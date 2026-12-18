"""Resolve light groups to individual bulbs, never to an area-wide service call."""

from statistics import median

from homeassistant.core import HomeAssistant

from .common import Action, valid, value


def leaves(hass: HomeAssistant, ids, protected=()) -> tuple[str, ...]:
    """Reject cycles and unsafe group members. Preserve order and deduplicate."""
    result = {}

    def visit(eid, path):
        if eid in path or len(path) > 8 or not eid.startswith("light."):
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
            if not set(state.attributes.get("supported_color_modes") or ()) - {"onoff", "unknown"}:
                raise ValueError("power_relay")
            result[eid] = None

    for eid in ids:
        visit(eid, set())
    return tuple(result)


def light_plan(hass, cfg, targets, edge, sleeping, now):
    """Only a genuine entry can turn an off light on."""
    try:
        current = leaves(hass, cfg["lights"], cfg.get("protected", []))
    except ValueError as err:
        return str(err), None
    if set(current) != set(targets):
        return "group_changed", None
    if any(not hass.states.is_state(eid, "on") for eid in cfg.get("protected", [])):
        return "power_unavailable", None
    lit = [eid for eid in targets if hass.states.is_state(eid, "on")]
    if edge == "exit":
        return ("vacant", Action("light.turn_off", tuple(lit), {})) if lit else ("already_off", None)
    if sleeping is not False:
        return "sleep_or_unknown", None
    if edge == "enter":
        if lit:
            return "already_on", None
        readings = []
        for eid in cfg.get("illuminance", []):
            state = hass.states.get(eid)
            lux = value(state.state) if valid(state) else None
            if (lux is not None and 0 <= lux <= 200000 and state.attributes.get("unit_of_measurement") == "lx"
                    and now - state.last_reported.timestamp() <= 3600):
                readings.append(lux)
        if cfg.get("illuminance") and not readings:
            return "missing_lux", None
        if readings and median(readings) >= cfg["dark_below"]:
            return "daylight", None
    elif not lit:
        return "already_off", None

    sun = hass.states.get("sun.sun")
    elevation = value(sun.attributes.get("elevation")) if valid(sun) else None
    if elevation is None:
        return "missing_sun", None
    fraction = min(1, max(0, (elevation + 6) / 21))
    brightness = round(cfg["night_brightness"] + fraction * (cfg["day_brightness"] - cfg["night_brightness"]))
    kelvin = round(cfg["night_kelvin"] + fraction * (cfg["day_kelvin"] - cfg["night_kelvin"]))
    selected = []
    bounds = []
    for eid in targets if edge == "enter" else lit:
        state = hass.states.get(eid)
        a = state.attributes
        temp = "color_temp" in a.get("supported_color_modes", ())
        low, high = a.get("min_color_temp_kelvin") or 2000, a.get("max_color_temp_kelvin") or 6500
        if edge != "enter":
            if (now - state.last_updated.timestamp() < 15 or a.get("effect") not in (None, "off", "no_effect")
                    or a.get("color_mode") not in ("color_temp", "brightness")):
                continue
            diff = abs((a.get("brightness") or 0) / 2.55 - brightness)
            if diff < 5 and (not temp or abs((a.get("color_temp_kelvin") or 0) - min(high, max(low, kelvin))) < 200):
                continue
        selected.append(eid)
        if temp:
            bounds.append((low, high))
    if not selected:
        return "steady", None
    data = {"brightness_pct": brightness}
    if bounds:
        lower = max(low for low, high in bounds)
        upper = min(high for low, high in bounds)
        if lower <= upper:
            data["color_temp_kelvin"] = min(upper, max(lower, kelvin))
    return edge, Action("light.turn_on", tuple(selected), data)
