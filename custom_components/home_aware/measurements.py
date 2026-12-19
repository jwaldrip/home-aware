"""Read only selected room sensors. Never blend air and soil, or ppm and ppb."""

from statistics import median

from .common import valid, value

# Class, canonical unit, range for an indoor sensor, aggregation.
METRICS = {
    "temperature": ("temperature", None, -20, 60, median),
    "humidity": ("humidity", "%", 0, 100, median),
    "illuminance": ("illuminance", "lx", 0, 200000, median),
    "pm25": ("pm25", "µg/m³", 0, 2000, max),
    "co2": ("carbon_dioxide", "ppm", 200, 50000, max),
    "voc": ("volatile_organic_compounds_parts", "ppb", 0, 100000, max),
}


def convert(n, source, target):
    if n is None or source not in ("°C", "°F") or target not in ("°C", "°F"):
        return None
    if source == target:
        return n
    return (n - 32) / 1.8 if target == "°C" else n * 1.8 + 32


def measure(hass, metric, ids, now):
    device_class, expected, low, high, aggregate = METRICS[metric]
    samples = []
    for eid in ids:
        state = hass.states.get(eid)
        if not valid(state) or now - state.last_reported.timestamp() > 3600:
            continue
        if metric in ("pm25", "co2", "voc") and (
                state.attributes.get("restored") or "entity_id" in state.attributes):
            continue
        if state.attributes.get("device_class") != device_class:
            continue
        unit = state.attributes.get("unit_of_measurement")
        n = value(state.state)
        if metric == "temperature":
            n = convert(n, unit, "°C")
        elif (unit or "").replace("μ", "µ") != expected:
            continue
        if n is not None and low <= n <= high:
            samples.append(n)
    if not samples:
        return None
    result = aggregate(samples)
    if metric == "temperature":
        result = convert(result, "°C", hass.config.units.temperature_unit)
    return round(result, 2)


def read_band(hass, cfg, sleeping):
    unit = hass.config.units.temperature_unit
    def limit(key):
        source = cfg["unit"]
        n = cfg[key]
        if not sleeping and (eid := cfg.get(key + "_helper")):
            state = hass.states.get(eid)
            if not valid(state):
                return None
            n = value(state.state)
            source = state.attributes.get("unit_of_measurement") or source
        return convert(n, source, unit)

    prefix = "sleep_" if sleeping else ""
    low, high = limit(prefix + "low"), limit(prefix + "high")
    if (low is None or high is None or high - low < 0.5
            or not convert(10, "°C", unit) <= low < high <= convert(32, "°C", unit)):
        return None, None
    return low, high
