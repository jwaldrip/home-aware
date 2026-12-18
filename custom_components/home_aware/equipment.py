"""Collect independent room proposals without giving policies service access."""

from .air import advisories, plan_fan, plan_humidity, plan_purifier
from .common import valid, value
from .covers import plan_blind, plan_vent
from .forms import ACTUATORS
from .measurements import read_band

DWELL = {"fan": 300, "purifier": 600, "humidifier": 900, "blind": 900, "vent": 900}


def evaluate(room):
    cfg, hass, readings = room.cfg, room.hass, room.metrics
    sleeping = room.signal("sleep")
    temp = readings.get("temperature")
    limits = read_band(hass, cfg, sleeping)
    room.advice = advisories(readings.get("co2"), readings.get("voc"), cfg["co2_limit"], cfg["voc_limit"])
    for scope in ACTUATORS:
        if scope not in room.scopes or room.held(scope) or scope in room.busy:
            continue
        target = hass.states.get(cfg[scope])
        if not valid(target) or target.attributes.get("entity_id") is not None:
            room.report(scope, "blocked", reason="unavailable_or_group")
            continue
        if scope == "fan":
            reason, plan = plan_fan(target, temp, limits[1], room.occupied, sleeping, hass.config.units.temperature_unit)
        elif scope == "purifier":
            reason, plan = plan_purifier(target, readings.get("pm25"), cfg["pm_target"], sleeping)
        elif scope == "humidifier":
            reason, plan = plan_humidity(target, readings.get("humidity"), cfg["humidity_low"], cfg["humidity_high"])
        elif scope == "blind":
            sun = hass.states.get("sun.sun")
            elevation = value(sun.attributes.get("elevation")) if valid(sun) else None
            reason, plan = plan_blind(target, temp, limits, elevation, sleeping, cfg["shade_position"])
        else:
            reason, plan = plan_vent(target, temp, limits, hass.states.get(cfg["thermostat"]),
                                     sleeping is True or room.occupied is True)
        if plan is None:
            room.report(scope, "idle", reason=reason)
        else:
            room.submit(scope, plan, reason, DWELL[scope])


def matches(state, expected, now):
    if not expected or expected[1] < now:
        return False
    _, _, action = expected
    if action.service == "fan.turn_off":
        return state.state == "off"
    if action.service.startswith("fan."):
        pct = action.data.get("percentage")
        actual = value(state.attributes.get("percentage"))
        return state.state == "on" and (pct is None or (actual is not None and abs(actual - pct) <= 1))
    if action.service == "humidifier.set_humidity":
        return state.state == "on" and state.attributes.get("humidity") == action.data["humidity"]
    if action.service == "cover.set_cover_position":
        return (state.state in ("opening", "closing") or
                state.attributes.get("current_position") == action.data["position"])
    return False
