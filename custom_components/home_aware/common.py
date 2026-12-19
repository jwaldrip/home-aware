"""Shared controller inputs and action proposals."""

from dataclasses import dataclass
from datetime import datetime, time
from math import isfinite
from zoneinfo import ZoneInfo

from homeassistant.auth.permissions.const import POLICY_CONTROL
from homeassistant.const import ENTITY_MATCH_ALL
from homeassistant.core import State
from homeassistant.helpers.target import (
    TargetSelection, async_extract_excluded_entity_ids, async_extract_referenced_entity_ids,
)


def local_time(hass, timestamp):
    return datetime.fromtimestamp(timestamp, ZoneInfo(hass.config.time_zone))


def local_clock(day, wall, zone):
    """Use the first occurrence of a repeated clock time. Skip a nonexistent one."""
    local = datetime.combine(day, time.fromisoformat(wall), zone)
    if datetime.fromtimestamp(local.timestamp(), zone) != local:
        return None
    return local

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
    selection = TargetSelection(target)
    if ENTITY_MATCH_ALL in selection.entity_ids:
        ids = set(hass.states.async_entity_ids(None if domain == "homeassistant" else domain))
        ids.difference_update(async_extract_excluded_entity_ids(hass, selection))
    else:
        selected = async_extract_referenced_entity_ids(hass, selection)
        ids = selected.referenced | selected.indirectly_referenced
    if domain != "homeassistant":
        ids = {eid for eid in ids if eid.startswith(domain + ".")}
    if domain == "scene":
        for scene in tuple(ids):
            if state := hass.states.get(scene):
                members = state.attributes.get("entity_id") or ()
                ids.update([members] if isinstance(members, str) else members)
    return ids


async def authorized_thermostat_call(hass, event, eid):
    """Service events precede the entity-level authorization check in Core."""
    ids = service_targets(hass, event.data)
    if eid not in ids:
        return False
    if not (user_id := event.context.user_id):
        return True
    user = await hass.auth.async_get_user(user_id)
    if not user or not user.is_active:
        return False
    if user.is_admin:
        return True
    if event.data["service_data"].get("entity_id") == ENTITY_MATCH_ALL:
        return user.permissions.check_entity(eid, POLICY_CONTROL)
    return all(user.permissions.check_entity(target, POLICY_CONTROL) for target in ids)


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
