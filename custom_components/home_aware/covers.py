"""Explicit position controls only. Duct pressure protection belongs at the HVAC plant."""

from homeassistant.components.cover import CoverEntityFeature

from .common import Action, valid, value

BLINDS = ("blind", "curtain", "shade", "shutter")


def position(state, allowed):
    if not valid(state) or state.state not in ("open", "closed"):
        return None
    a = state.attributes
    if (a.get("device_class") not in allowed or a.get("entity_id") is not None
            or not (a.get("supported_features", 0) & CoverEntityFeature.SET_POSITION)):
        return None
    pos = value(a.get("current_position"))
    return pos if pos is not None and 0 <= pos <= 100 else None


def move(state, target):
    return Action("cover.set_cover_position", (state.entity_id,), {"position": int(target)})


def plan_blind(state, temp, limits, elevation, sleeping, shade, *, bearing=None, azimuth=None):
    pos = position(state, BLINDS)
    low, high = limits
    if pos is None or temp is None or low is None or high is None or elevation is None:
        return "missing_input_or_unsupported", None
    if sleeping is not False or elevation < 5:
        return "sleep_or_dark", None
    if bearing is not None:
        if azimuth is None or not 0 <= azimuth <= 360 or elevation > 90:
            return "missing_solar_angles", None
        if abs((azimuth - bearing + 180) % 360 - 180) >= 90 or elevation == 90:
            return "window_not_sunlit", None
    if temp > high and pos > shade:
        return "reduce_solar_gain", move(state, shade)
    if temp < low and pos < 100:
        return "allow_solar_gain", move(state, 100)
    return "steady", None


def plan_vent(state, temp, limits, thermostat, occupied, sleeping, now, *, shared=()):
    pos = position(state, ("damper",))
    low, high = limits
    if pos is None or not valid(thermostat) or temp is None or low is None or high is None:
        return "missing_input_or_unsupported", None
    if sleeping is None or now - thermostat.last_reported.timestamp() > 3600:
        return "unknown_sleep_or_stale_thermostat", None
    mode = (thermostat.state, thermostat.attributes.get("hvac_action"))
    if ((occupied or sleeping) and pos < 100
            and ((mode == ("heat", "heating") and temp < low)
                 or (mode == ("cool", "cooling") and temp > high))):
        # Give isolated rooms full flow. Where another register already supplies
        # the same open space, request a smaller increase. Never throttle a vent.
        if any((position(peer, ("damper",)) or 0) >= 75 for peer in shared):
            return "shared_supply", move(state, 75) if pos < 75 else None
        return "open_for_demand", move(state, 100)
    return "no_matching_demand", None
