"""Collect independent room proposals without giving policies service access."""

from . import spatial
from .air import _current, _speeds, plan_fan, plan_humidity
from .common import Action, valid, value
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
            unit = hass.config.units.temperature_unit
            occupied = room.occupied
            if target.state == "off" and occupied:
                # Vacancy grace keeps a running fan going, but never starts one.
                occupied = room.awareness.presence()
            reason, plan = plan_fan(target, temp, limits[1], occupied, sleeping, unit)
            if (reason == "warm_room" and plan and plan.data.get("percentage") == 100
                    and spatial.cooler_air(room, temp, unit)):
                # Only moderate an escalation; preserve the fan's own speed grid.
                speeds = _speeds(target)
                medium = speeds[1]
                if medium < 100:
                    reason = "cooler_connected_room"
                    current = _current(target, speeds)
                    if current is None or current >= medium - 1:
                        plan = None
                    else:
                        plan = Action(plan.service, plan.targets, {"percentage": medium})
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
            bearing, azimuth = spatial.solar_angles(room, sun)
            reason, plan = plan_blind(target, temp, limits, elevation, sleeping, cfg["shade_position"],
                                      bearing=bearing, azimuth=azimuth)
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
            now = room.now()
            reason, plan = plan_vent(target, temp, limits, hass.states.get(thermostat),
                                     occupied, sleeping, now, shared=spatial.shared_registers(room, now))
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
        if state.state != "on" or pct is None:
            return state.state == "on"
        speeds = _speeds(state)
        actual = _current(state, speeds) if speeds else None
        return actual is not None and abs(actual - pct) <= 1
    if action.service == "humidifier.set_humidity":
        return state.state == "on" and state.attributes.get("humidity") == action.data["humidity"]
    if action.service == "cover.set_cover_position":
        return (state.state in ("opening", "closing") or
                state.attributes.get("current_position") == action.data["position"])
    return False
