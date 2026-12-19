"""Native room selectors and validation shared by setup and options."""

import probatio as vol

from homeassistant.const import WEEKDAYS
from homeassistant.data_entry_flow import section
from homeassistant.helpers import config_validation as cv, device_registry as dr, entity_registry as er, selector

from .common import value
from .const import AIR_DEFAULTS, DOMAIN, SLEEP_SPEEDS
from .covers import BLINDS
from .measurements import METRICS

ACTUATORS = ("fan", "purifier", "humidifier", "blind", "vent")
GROUPS = ("comfort", "air", "shared_air", "covers", "activity", "night", "wake")
SIGNALS = ["binary_sensor", "input_boolean", "switch"]
DOOR_CLASSES = ["door", "opening"]
AIR_ERRORS = {
    "needs_airspace", "needs_particles", "needs_local_particles", "needs_ventilation_sensor",
    "outdoor_overlap", "duplicate_particles", "invalid_preclean", "invalid_exception",
    "invalid_air_level", "invalid_air_group", "invalid_doors", "feedback", "already_owned",
}
PLAN_DEFAULTS = {
    "ready_minutes": 0, "travel_minutes": 0,
    "earliest": "04:00:00", "latest": "11:00:00", "days": WEEKDAYS,
}


def entities(domain, multiple=True, device_class=None):
    options = {"domain": domain, "multiple": multiple}
    if device_class:
        options["device_class"] = device_class
    return selector.selector({"entity": options})


def number(low, high, step=1):
    return selector.selector({"number": {"min": low, "max": high, "step": step, "mode": "box"}})


def plan_selector():
    fields = {
        "label": selector.TextSelector(),
        "calendar": entities("calendar", False),
        "match": selector.TextSelector(),
        "all_day_start": selector.TimeSelector(),
        "ready_minutes": number(0, 240),
        "travel_minutes": number(0, 240),
        "travel_sensor": entities("sensor", False),
        "earliest": selector.TimeSelector(),
        "latest": selector.TimeSelector(),
        "fallback": selector.TimeSelector(),
        "days": selector.SelectSelector({"options": WEEKDAYS, "multiple": True, "translation_key": "days"}),
        "present": entities([*SIGNALS, "person"], False),
    }
    rows = {name: {"selector": field} for name, field in fields.items()}
    rows["label"]["required"] = True
    for key, default in PLAN_DEFAULTS.items():
        rows[key]["default"] = default
    return selector.ObjectSelector({
        "fields": rows, "multiple": True, "label_field": "label", "translation_key": "plans",
    })


def optional_sections(unit, initial, airspaces=(), error=None):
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
        vol.Required("preclean_minutes", default=AIR_DEFAULTS["preclean_minutes"]): number(0, 180),
        vol.Required("sleep_speed", default=AIR_DEFAULTS["sleep_speed"]): selector.SelectSelector({
            "options": list(SLEEP_SPEEDS), "mode": "dropdown", "translation_key": "sleep_speed",
        }),
        vol.Required("sleep_exception", default=AIR_DEFAULTS["sleep_exception"]): number(0, 500),
        vol.Required("co2_limit", default=1000): number(400, 5000),
        vol.Required("voc_limit", default=250): number(1, 5000),
    })
    shared_air = {
        vol.Optional("airspace"): selector.SelectSelector({
            "options": sorted(airspaces, key=str.casefold), "mode": "dropdown", "custom_value": True,
        }) if airspaces else selector.TextSelector(),
        vol.Optional("doors"): entities("binary_sensor", device_class=DOOR_CLASSES),
        vol.Optional("cooking"): entities(SIGNALS, False),
        vol.Optional("outdoor_pm25"): entities("sensor", device_class=METRICS["pm25"][0]),
        vol.Required("smoke_limit", default=AIR_DEFAULTS["smoke_limit"]): number(1, 500),
    }
    covers = {
        vol.Optional("blind"): entities("cover", False, list(BLINDS)),
        vol.Required("shade_position", default=20): number(0, 95),
        vol.Optional("vent"): entities("cover", False, "damper"),
    }
    activity = {
        vol.Optional("pulse"): entities(["binary_sensor", "event"]),
        vol.Optional("sustain"): entities(SIGNALS),
        vol.Required("activity_limit", default=120): number(1, 240),
    }
    night = {
        vol.Optional("bedtime"): selector.TimeSelector(),
        vol.Optional("night_end"): selector.TimeSelector(),
        vol.Optional("bedtime_when"): entities(SIGNALS, False),
        vol.Optional("morning_when"): entities(SIGNALS, False),
        vol.Required("bedtime_brightness", default=10): number(1, 100),
        vol.Required("bedtime_kelvin", default=2200): number(1500, 9000),
        vol.Optional("sleep_source"): entities("media_player", False),
        vol.Required("sleep_attribute", default="current_favorite_name"): selector.TextSelector(),
        vol.Required("sleep_value", default="Hush"): selector.TextSelector(),
    }
    wake = {
        vol.Optional("plans"): plan_selector(),
        vol.Required("ramp_minutes", default=15): number(0, 60),
        vol.Required("wake_brightness", default=50): number(1, 100),
        vol.Optional("alarm_script"): entities("script", False),
    }
    result = {}
    for name, fields in zip(GROUPS, (comfort, air, shared_air, covers, activity, night, wake), strict=True):
        schema = vol.Schema(fields)
        # The frontend uses the parent default before child defaults or
        # suggested values. Include saved settings and area suggestions here.
        defaults = {**schema({}), **initial.get(name, {})}
        expand = (name in ("air", "shared_air") and error in AIR_ERRORS) or (
            name == "night" and error == "invalid_preclean"
        )
        result[vol.Optional(name, default=defaults)] = section(schema, {"collapsed": not expand})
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


def normalize_times(settings, *keys):
    """Store wall times in a single format, including values entered without seconds."""
    for key in keys:
        if key in settings:
            raw = settings[key]
            if not isinstance(raw, str) or raw.count(":") not in (1, 2):
                raise ValueError("invalid_time")
            settings[key] = cv.time(raw).isoformat()


def normalize_plan(row):
    # Core validates the selectors in each object but returns the original row,
    # without applying defaults or coercing values from number inputs.
    plan = {**PLAN_DEFAULTS, **row}
    plan["label"] = plan["label"].strip()
    if not plan["label"] or not plan["days"] or not (plan.get("calendar") or plan.get("fallback")):
        raise ValueError("invalid_plan")
    normalize_times(plan, "earliest", "latest", "fallback", "all_day_start")
    if plan["earliest"] >= plan["latest"] or (
        "fallback" in plan and not plan["earliest"] <= plan["fallback"] <= plan["latest"]
    ):
        raise ValueError("invalid_wake_window")
    for key in ("ready_minutes", "travel_minutes"):
        minutes = value(plan[key])
        if minutes is None or not minutes.is_integer():
            raise ValueError("invalid_minutes")
        plan[key] = int(minutes)
    return plan


def validate_routines(cfg):
    cfg.setdefault("presence", [])
    if not cfg["presence"] and not cfg.get("activity", {}).get("pulse"):
        raise ValueError("no_presence")
    night = dict(cfg.get("night", {}))
    normalize_times(night, "bedtime", "night_end")
    if "bedtime" in night or "night_end" in night:
        if not night.get("bedtime") or not night.get("night_end") or night["bedtime"] == night["night_end"]:
            raise ValueError("invalid_bedtime")
    if night.get("sleep_source") and not (night["sleep_attribute"].strip() and night["sleep_value"].strip()):
        raise ValueError("invalid_sleep")
    if night:
        cfg["night"] = night
    wake = cfg.get("wake", {})
    if "plans" in wake:
        cfg["wake"] = {**wake, "plans": [normalize_plan(row) for row in wake["plans"]]}


def reject_feedback(hass, ids):
    registry = er.async_get(hass)
    if any((entry := registry.async_get(eid)) and entry.platform == DOMAIN for eid in ids):
        raise ValueError("feedback")


def validate_cooking(hass, signal, cfg):
    """A cooking signal must be independent of this room's equipment and controls."""
    if not signal:
        return
    if signal in cfg.get("protected", ()) or signal == cfg.get("climate_enabled"):
        raise ValueError("feedback")
    registry = er.async_get(hass)
    source = registry.async_get(signal)
    if source and source.device_id:
        for key in (*ACTUATORS, "thermostat"):
            if (eid := cfg.get(key)) and (entry := registry.async_get(eid)) and entry.device_id == source.device_id:
                raise ValueError("feedback")


def validate_air(hass, cfg):
    if any(value(cfg[key]) is None for key in ("pm_target", "sleep_exception", "preclean_minutes", "smoke_limit")):
        raise ValueError("invalid_air_level")
    if cfg["sleep_exception"] and cfg["sleep_exception"] <= cfg["pm_target"]:
        raise ValueError("invalid_exception")
    if cfg["preclean_minutes"] and not (cfg.get("purifier") and cfg.get("bedtime")):
        raise ValueError("invalid_preclean")
    if cfg.get("doors") and not cfg.get("airspace"):
        raise ValueError("needs_airspace")
    if cfg.get("outdoor_pm25") and not (cfg.get("co2") or cfg.get("voc")):
        raise ValueError("needs_ventilation_sensor")
    if cfg.get("cooking") and not cfg.get("pm25"):
        raise ValueError("needs_local_particles")
    validate_cooking(hass, cfg.get("cooking"), cfg)
    registry = er.async_get(hass)
    for key in ("purifier", "pm25", "outdoor_pm25", "doors", "cooking", "co2", "voc"):
        if not (item := cfg.get(key)):
            continue
        for eid in item if isinstance(item, list) else (item,):
            entry = registry.async_get(eid)
            state = hass.states.get(eid)
            if (entry and entry.platform == "group") or (state and state.attributes.get("entity_id") is not None):
                raise ValueError("invalid_air_group")
            if key == "doors":
                cls = state.attributes.get("device_class") if state else None
                if not cls and entry:
                    cls = entry.device_class or entry.original_device_class
                if cls not in DOOR_CLASSES:
                    raise ValueError("invalid_doors")


def validate_equipment(hass, cfg):
    if (cfg["low"] >= cfg["high"] or cfg["sleep_low"] >= cfg["sleep_high"]
            or cfg["humidity_low"] >= cfg["humidity_high"]):
        raise ValueError("invalid_band")
    if any(cfg.get(k) for k in ("thermostat", "fan", "blind", "vent")) and not cfg.get("temperature"):
        raise ValueError("needs_temperature")
    if cfg.get("vent") and not cfg.get("thermostat"):
        raise ValueError("needs_thermostat")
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
    metadata = ("sleep_attribute", "sleep_value", "plans", "airspace", "sleep_speed")
    ids = (eid for key, item in cfg.items() if key not in metadata
           for eid in (item if isinstance(item, list) else [item]) if isinstance(eid, str))
    reject_feedback(hass, ids)
    plans = cfg.get("plans", ())
    reject_feedback(hass, (row[key] for row in plans for key in ("calendar", "travel_sensor", "present") if key in row))
    gates = {*cfg.get("sustain", ()), *cfg.get("sleep", ()), cfg.get("bedtime_when"), cfg.get("morning_when")}
    gates.update(row.get("present") for row in plans)
    if gates.intersection(cfg.get("protected", ())):
        raise ValueError("feedback")
    validate_air(hass, cfg)
    return set(outputs)
