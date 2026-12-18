"""Shared controller inputs and action proposals."""

from dataclasses import dataclass
from datetime import datetime
from math import isfinite
from zoneinfo import ZoneInfo

from homeassistant.core import State
from homeassistant.helpers.target import TargetSelection, async_extract_referenced_entity_ids


def local_time(hass, timestamp):
    return datetime.fromtimestamp(timestamp, ZoneInfo(hass.config.time_zone))


def service_targets(hass, data):
    """Resolve service targets, including scenes that would cause no state change."""
    domain, service = data["domain"], data["service"]
    target = data["service_data"]
    if domain == "homeassistant" and service not in ("turn_on", "turn_off", "toggle"):
        return set()
    if domain == "scene":
        if service == "apply":
            return set(target.get("entities", {}))
        if service != "turn_on":
            return set()
    selected = async_extract_referenced_entity_ids(hass, TargetSelection(target))
    ids = selected.referenced | selected.indirectly_referenced
    if "all" in ids:
        ids = set(hass.states.async_entity_ids(None if domain == "homeassistant" else domain))
    if domain != "homeassistant":
        ids = {eid for eid in ids if eid.startswith(domain + ".")}
    if domain == "scene":
        for scene in tuple(ids):
            if state := hass.states.get(scene):
                members = state.attributes.get("entity_id") or ()
                ids.update([members] if isinstance(members, str) else members)
    return ids


def changes_thermostat(data):
    return data["domain"] == "scene" or (
        data["domain"] in ("climate", "homeassistant") and
        data["service"] in ("set_temperature", "set_hvac_mode", "set_preset_mode", "turn_on", "turn_off", "toggle")
    )


@dataclass(frozen=True, slots=True)
class Action:
    service: str
    targets: tuple[str, ...]
    data: dict


def valid(state: State | None) -> bool:
    return state is not None and state.state not in ("unknown", "unavailable")


def value(raw) -> float | None:
    if isinstance(raw, bool):
        return None
    try:
        n = float(raw)
    except (ValueError, TypeError, OverflowError):
        return None
    return n if isfinite(n) else None
