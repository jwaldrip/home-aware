"""A room may exchange indoor readings, never equipment permissions, with its peers."""

from dataclasses import dataclass

from homeassistant.core import callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.event import async_track_state_report_event

from . import spatial
from .common import valid
from .measurements import measure


def _usable(state):
    return valid(state) and not state.attributes.get("restored") and "entity_id" not in state.attributes


class AirInputs:
    """MQTT can republish an unmarked cached value on setup. Wait for another report."""

    def __init__(self, room):
        self.room = room
        cfg = room.cfg
        self.shared = set(cfg.get("pm25", ())) | set(cfg.get("doors", ()))
        if cooking := cfg.get("cooking"):
            self.shared.add(cooking)
        registry = er.async_get(room.hass)
        inputs = self.shared.union(*(cfg.get(k, ()) for k in ("outdoor_pm25", "co2", "voc")))
        self.mqtt = {eid for eid in inputs if (entry := registry.async_get(eid)) and entry.platform == "mqtt"}
        self.pending = self.mqtt.copy()

    def start(self):
        if self.mqtt:
            self.room.cancels.append(async_track_state_report_event(self.room.hass, self.mqtt, self._repeated))

    @callback
    def _repeated(self, event):
        eid = event.data["entity_id"]
        if eid in self.pending and _usable(event.data["new_state"]):
            self.pending.remove(eid)
            self.room.schedule_environment()
            if eid in self.shared:
                self.room.manager.share_changed(self.room)

    def changed(self, eid, old, new):
        if eid in self.mqtt:
            if not _usable(new) or not _usable(old):
                self.pending.add(eid)
            elif old.state != new.state or old.attributes == new.attributes:
                self.pending.discard(eid)
        if eid in self.shared:
            self.room.manager.share_changed(self.room)

    def signal(self, eid):
        state = self.room.hass.states.get(eid)
        return state.state if eid not in self.pending and _usable(state) else None

    def particles(self, ids, now):
        if self.pending:
            ids = [eid for eid in ids if eid not in self.pending]
        return measure(self.room.hass, "pm25", ids, now)


def _doors(room):
    doors = room.cfg.get("doors")
    if not doors:
        return None
    result = "closed"
    for eid in doors:
        match room.air_inputs.signal(eid):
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
    borrowed: bool


def _cooking(room, pm):
    return (pm is not None and pm >= room.cfg["pm_target"]
            and bool(eid := room.cfg.get("cooking")) and room.air_inputs.signal(eid) == "on")


def read_airspace(room, now):
    """Use each source's own cooking threshold. A closed or uncertain door isolates both ways."""
    doors = _doors(room)
    pm = room.metrics.get("pm25")
    source = room.entry.title if pm is not None else None
    cooking = _cooking(room, pm)
    if not room.air_key or doors in ("closed", "unknown"):
        return Reading(pm, source, "isolated" if doors else "local", doors, cooking, False)

    graph = spatial.topology(room.manager)
    mapped = graph and room.area in graph.volumes
    if mapped:
        # An unloaded intermediary cannot vouch for its local door contacts.
        blocked = {area for area in graph.volumes
                   if (peer := graph.rooms.get(area)) is None or _doors(peer) in ("closed", "unknown")}
        reachable = graph.routes(room.area, now, blocked=blocked)
    borrowed = connected = separated = False
    for peer in room.manager.rooms.values():
        if peer is room or peer.closed or peer.air_key != room.air_key:
            continue
        # A single unreviewed endpoint must not bridge two isolated mapped rooms.
        if (mapped and peer.area not in reachable) or (graph and not mapped and peer.area in graph.volumes):
            separated = True
            continue
        if _doors(peer) in ("closed", "unknown"):
            continue
        connected = True
        if not peer.cfg.get("pm25"):
            continue
        # A peer's own callback may still be queued. Never use its cached reading.
        sample = peer.air_inputs.particles(peer.cfg["pm25"], now)
        if sample is None:
            continue
        if pm is None or sample > pm:
            pm, source, borrowed = sample, peer.entry.title, True
        if not cooking and _cooking(peer, sample):
            cooking = borrowed = True
    basis = "isolated" if (mapped or separated) and not connected else "airspace"
    return Reading(pm, source, basis, doors, cooking, borrowed)
