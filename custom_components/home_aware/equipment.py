"""Collect independent room proposals without giving policies service access."""

from .air import plan_fan, plan_humidity
from .common import valid, value
from .covers import plan_blind, plan_vent
from .forms import ACTUATORS
from .measurements import read_band

DWELL = {"fan": 300, "purifier": 600, "humidifier": 900, "blind": 900, "vent": 900}


def evaluate(room):
    cfg, hass, readings = room.cfg, room.hass, room.metrics
    sleeping = room.comfort_sleep()
    temp = readings.get("temperature")
    limits = read_band(hass, cfg, sleeping)
    for scope in ACTUATORS:
        if scope not in room.scopes or room.held(scope) or scope in room.jobs:
            continue
        target = hass.states.get(cfg[scope])
        if not valid(target) or target.attributes.get("entity_id") is not None:
            room.report(scope, "blocked", reason="unavailable_or_group")
            continue
        if scope == "fan":
            reason, plan = plan_fan(target, temp, limits[1], room.occupied, sleeping, hass.config.units.temperature_unit)
        elif scope == "purifier":
            if target.attributes.get("restored"):
                room.report(scope, "blocked", reason="unavailable_or_group")
            else:
                room.filtration.evaluate(target, sleeping, DWELL[scope])
            continue
        elif scope == "humidifier":
            reason, plan = plan_humidity(target, readings.get("humidity"), cfg["humidity_low"], cfg["humidity_high"])
        elif scope == "blind":
            sun = hass.states.get("sun.sun")
            elevation = value(sun.attributes.get("elevation")) if valid(sun) else None
            reason, plan = plan_blind(target, temp, limits, elevation, sleeping, cfg["shade_position"])
        else:
            thermostat = cfg["thermostat"]
            if room.manager.claimed(thermostat):
                zone = room.manager.controllers.get(thermostat)
                if zone is None or not zone.serves(room):
                    room.report(scope, "idle", reason="no_zone_demand")
                    continue
                # An active priority window may explicitly serve a vacant room.
                occupied = True
            else:
                occupied = room.occupied
            reason, plan = plan_vent(target, temp, limits, hass.states.get(thermostat),
                                     occupied, sleeping, room.now())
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
