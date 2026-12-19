"""A room may exchange indoor readings, never equipment permissions, with its peers."""

from dataclasses import dataclass

from .common import valid
from .measurements import measure


def _signal(hass, eid):
    state = hass.states.get(eid)
    if not valid(state) or state.attributes.get("restored"):
        return None
    return state.state


def _doors(room):
    doors = room.cfg.get("doors")
    if not doors:
        return None
    result = "closed"
    for eid in doors:
        match _signal(room.hass, eid):
            case "on":
                return "open"
            case "off":
                continue
            case _:
                result = "unknown"
    return result


@dataclass(frozen=True, slots=True)
class Reading:
    pm25: float | None
    source: str | None
    basis: str
    doors: str | None
    cooking: bool


def _cooking(room, pm):
    return (pm is not None and pm >= room.cfg["pm_target"]
            and bool(eid := room.cfg.get("cooking")) and _signal(room.hass, eid) == "on")


def read_airspace(room, now):
    """Use each source's own cooking threshold. A closed or uncertain door isolates both ways."""
    doors = _doors(room)
    pm = room.metrics.get("pm25")
    source = room.entry.title if pm is not None else None
    cooking = _cooking(room, pm)
    if not room.air_key or doors in ("closed", "unknown"):
        return Reading(pm, source, "isolated" if doors else "local", doors, cooking)

    for peer in room.manager.rooms.values():
        if (peer is room or peer.closed or peer.air_key != room.air_key
                or not peer.cfg.get("pm25") or _doors(peer) in ("closed", "unknown")):
            continue
        # A peer's own callback may still be queued. Never use its cached reading.
        sample = measure(room.hass, "pm25", peer.cfg["pm25"], now)
        if sample is None:
            continue
        if pm is None or sample > pm:
            pm, source = sample, peer.entry.title
        cooking = cooking or _cooking(peer, sample)
    return Reading(pm, source, "airspace", doors, cooking)
