"""Home Assistant selectors for the room's optional environmental controls."""

import probatio as vol

from homeassistant.data_entry_flow import section
from homeassistant.helpers import device_registry as dr, entity_registry as er, selector

from .const import DOMAIN
from .covers import BLINDS
from .measurements import METRICS

ACTUATORS = ("fan", "purifier", "humidifier", "blind", "vent")
GROUPS = ("comfort", "air", "covers")


def entities(domain, multiple=True, device_class=None):
    options = {"domain": domain, "multiple": multiple}
    if device_class:
        options["device_class"] = device_class
    return selector.selector({"entity": options})


def number(low, high, step=1):
    return selector.selector({"number": {"min": low, "max": high, "step": step, "mode": "box"}})


def optional_sections(unit, initial):
    fahrenheit = unit == "°F"
    comfort = {
        vol.Optional("temperature"): entities("sensor", device_class="temperature"),
        vol.Optional("thermostat"): entities("climate", False),
        vol.Optional("climate_enabled"): entities(["input_boolean", "switch"], False),
        vol.Optional("fan"): entities("fan", False),
        vol.Optional("low_helper"): entities(["input_number", "number"], False),
        vol.Optional("high_helper"): entities(["input_number", "number"], False),
    }
    for name, f, c in (("low", 68, 20), ("high", 74, 23.5), ("sleep_low", 66, 19), ("sleep_high", 72, 22)):
        comfort[vol.Required(name, default=f if fahrenheit else c)] = (
            number(50, 89, 0.5) if fahrenheit else number(10, 32, 0.5)
        )
    air = {
        vol.Optional(name): entities("sensor", device_class=METRICS[name][0])
        for name in ("humidity", "pm25", "co2", "voc")
    }
    air.update({
        vol.Optional("humidifier"): entities("humidifier", False),
        vol.Optional("purifier"): entities("fan", False),
        vol.Required("humidity_low", default=35): number(30, 55),
        vol.Required("humidity_high", default=55): number(35, 60),
        vol.Required("pm_target", default=10): number(1, 100),
        vol.Required("co2_limit", default=1000): number(400, 5000),
        vol.Required("voc_limit", default=250): number(1, 5000),
    })
    covers = {
        vol.Optional("blind"): entities("cover", False, list(BLINDS)),
        vol.Required("shade_position", default=20): number(0, 95),
        vol.Optional("vent"): entities("cover", False, "damper"),
    }
    result = {}
    for name, fields in zip(GROUPS, (comfort, air, covers), strict=True):
        schema = vol.Schema(fields)
        # The frontend uses the parent default before child defaults or
        # suggested values. Include saved settings and area suggestions here.
        defaults = {**schema({}), **initial.get(name, {})}
        result[vol.Optional(name, default=defaults)] = section(schema, {"collapsed": True})
    return result


def flatten(options):
    result = dict(options)
    for group in GROUPS:
        result.update(result.pop(group, {}))
    return result


def suggestions(hass, area):
    """Suggest physical presence and area-preferred sensors. Never opt in outputs."""
    registry = er.async_get(hass)
    devices = dr.async_get(hass)
    entries = list(er.async_entries_for_area(registry, area.id))
    for device in dr.async_entries_for_area(devices, area.id):
        entries.extend(e for e in er.async_entries_for_device(registry, device.id) if not e.area_id)
    result = {}
    for entity in entries:
        if entity.disabled or entity.hidden or entity.platform == DOMAIN:
            continue
        cls = entity.device_class or entity.original_device_class
        if entity.domain == "binary_sensor" and cls in ("motion", "occupancy"):
            result.setdefault("presence", []).append(entity.entity_id)
        if entity.domain == "sensor" and cls in ("temperature", "humidity"):
            if entity.entity_id == getattr(area, f"{cls}_entity_id"):
                group = "comfort" if cls == "temperature" else "air"
                result[group] = {cls: [entity.entity_id]}
    return result


def validate_equipment(hass, cfg):
    if (cfg["low"] >= cfg["high"] or cfg["sleep_low"] >= cfg["sleep_high"]
            or cfg["humidity_low"] >= cfg["humidity_high"]):
        raise ValueError("invalid_band")
    if any(cfg.get(k) for k in ("thermostat", "fan", "blind", "vent")) and not cfg.get("temperature"):
        raise ValueError("needs_temperature")
    if cfg.get("vent") and not cfg.get("thermostat"):
        raise ValueError("needs_thermostat")
    if cfg.get("purifier") and not cfg.get("pm25"):
        raise ValueError("needs_particles")
    if cfg.get("humidifier") and not cfg.get("humidity"):
        raise ValueError("needs_humidity")
    outputs = [cfg[k] for k in ACTUATORS if cfg.get(k)]
    if len(outputs) != len(set(outputs)):
        raise ValueError("already_owned")
    for key, allowed in (("blind", BLINDS), ("vent", ("damper",))):
        if eid := cfg.get(key):
            state = hass.states.get(eid)
            if state is None or state.attributes.get("device_class") not in allowed:
                raise ValueError("unsafe_cover")
    registry = er.async_get(hass)
    for item in cfg.values():
        for eid in item if isinstance(item, list) else [item]:
            if isinstance(eid, str) and (entity := registry.async_get(eid)) and entity.platform == DOMAIN:
                raise ValueError("feedback")
    return set(outputs)
