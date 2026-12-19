"""Reviewed Atlas geometry can constrain a room decision, never grant control."""

from collections import defaultdict, deque
from math import atan2, degrees
from time import time

from homeassistant.core import callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.event import async_track_state_change_event, async_track_state_report_event

from .common import valid, value
from .measurements import measure


def _active(manager):
    settings = getattr(getattr(manager, "atlas", None), "settings", None)
    return settings if settings and settings.get("active") is True and settings.get("model") else None


def _fresh(state, now):
    return (valid(state) and not state.attributes.get("restored") and "entity_id" not in state.attributes
            and now - state.last_reported.timestamp() <= 3600)


def _reading(room, metric, now):
    # A neighbor's normal evaluation may still be queued behind this one.
    ids = (eid for eid in room.cfg.get(metric, ()) if _fresh(room.hass.states.get(eid), now))
    return measure(room.hass, metric, ids, now)


class _Topology:
    """Index the reviewed links once. Never cache an open route or a sensor value."""

    def __init__(self, manager, settings):
        self.hass = manager.hass
        self.settings = settings
        layout = settings["model"]["layout"]
        mapped = settings["membership"]
        self.volumes = {mapped[r["id"]]: r["volume_m3"] for r in layout["rooms"] if r["id"] in mapped}
        self.rooms = {r.area: r for r in manager.rooms.values() if not r.closed and r.area in self.volumes}
        self.edges = defaultdict(list)
        self.contacts = set()
        windows = {}
        for link in settings["links"]:
            if not link["enabled"]:
                continue
            a, b = link["rooms"]
            if link["kind"] == "window":
                if b == "outside" and a in mapped and settings.get("north_confirmed"):
                    windows[link["id"]] = a
                continue
            if a not in mapped or b not in mapped:
                continue
            first, second = mapped[a], mapped[b]
            self.edges[first].append((second, link))
            self.edges[second].append((first, link))
            if link.get("contact"):
                self.contacts.add(link["contact"])

        self.bearings = {}
        if windows:
            normals = {o["id"]: o["normal"] for o in layout["openings"] if o["id"] in windows}
            for placement in settings["placements"]:
                anchor = placement.get("anchor")
                if placement["status"] == "confirmed" and windows.get(anchor) == placement["room"]:
                    nx, _, nz = normals[anchor]
                    key = mapped[placement["room"]], placement["entity_id"]
                    self.bearings[key] = (settings["north_deg"] + degrees(atan2(nx, -nz))) % 360
        self.cancel = []
        self.pending = set()

    def opened(self, link, now):
        if link["kind"] in ("opening", "stairs"):
            return True
        eid = link.get("contact")
        if not eid or eid in self.pending:
            return None
        state = self.hass.states.get(eid)
        if (not _fresh(state, now) or state.state not in ("on", "off")
                or state.attributes.get("device_class") not in (None, "opening", "door", "garage_door")):
            return None
        return state.state == "on"

    def routes(self, origin, now, *, blocked=(), destination=None):
        """Return predecessors on shortest open paths, excluding any local air gates."""
        if origin not in self.volumes or origin in blocked:
            return {}
        previous = {origin: None}
        queue = deque([origin])
        while queue:
            area = queue.popleft()
            for other, link in self.edges.get(area, ()):
                if other not in previous and other not in blocked and (now is None or self.opened(link, now)):
                    previous[other] = area
                    if other == destination:
                        return previous
                    queue.append(other)
        return previous

    def watch(self, old):
        """Subscribe to inputs, not room decisions or occupancy projections."""
        environment = defaultdict(set)
        lights = defaultdict(set)
        components = {}
        for area, room in self.rooms.items():
            if (area, room.cfg.get("blind")) in self.bearings:
                environment["sun.sun"].add(room)
            if area not in self.edges:
                continue
            if room.bulbs:
                for other, link in self.edges[area]:
                    if link.get("contact"):
                        lights[link["contact"]].add(room)
                    if peer := self.rooms.get(other):
                        for eid in peer.cfg.get("sleep", ()):
                            lights[eid].add(room)
                        for key in ("sleep_source", "morning_when", "bedtime_when"):
                            if eid := peer.cfg.get(key):
                                lights[eid].add(room)
            # An intermediate door can split a route. Watch the whole component,
            # including closed doors, but not other disconnected parts of the house.
            if area not in components:
                possible = self.routes(area, None)
                peers = [self.rooms[a] for a in possible if a in self.rooms]
                contacts = {link["contact"] for a in possible for _, link in self.edges[a] if link.get("contact")}
                for member in possible:
                    components[member] = peers, contacts
            peers, contacts = components[area]
            for eid in contacts:
                environment[eid].add(room)
            for peer in peers:
                if peer is room:
                    continue
                if room.cfg.get("fan"):
                    for eid in peer.cfg.get("temperature", ()):
                        environment[eid].add(room)
                if room.cfg.get("vent") and peer.cfg.get("vent") and peer.cfg["thermostat"] == room.cfg["thermostat"]:
                    environment[peer.cfg["vent"]].add(room)
                if room.air_key:
                    for eid in peer.cfg.get("doors", ()):
                        environment[eid].add(room)

        registry = er.async_get(self.hass)
        mqtt = {eid for eid in self.contacts if (entry := registry.async_get(eid)) and entry.platform == "mqtt"}
        # MQTT may publish a retained value on startup. As with room air inputs,
        # wait for an additional report. Rebinding a listener is not a restart.
        self.pending = mqtt.copy() if old is None or not old.rooms else mqtt - (old.contacts - old.pending)

        def refresh(eid):
            for room in environment.get(eid, ()):
                room.schedule_environment()
            for room in lights.get(eid, ()):
                _dim_if_needed(room)

        @callback
        def update(event):
            eid = event.data["entity_id"]
            if eid in mqtt:
                new, before = event.data["new_state"], event.data["old_state"]
                if not _fresh(new, time()):
                    self.pending.add(eid)
                elif _fresh(before, time()) and before.state != new.state:
                    self.pending.discard(eid)
            refresh(eid)

        @callback
        def repeated(event):
            eid = event.data["entity_id"]
            last = event.data["old_last_reported"]
            if (eid in self.pending or (event.data["last_reported"] - last).total_seconds() > 3600) and (
                    _fresh(event.data["new_state"], time())):
                self.pending.discard(eid)
                refresh(eid)

        if watched := environment.keys() | lights.keys():
            self.cancel.append(async_track_state_change_event(self.hass, watched, update))
        if monitored := watched & self.contacts:
            self.cancel.append(async_track_state_report_event(self.hass, monitored, repeated))


def _dim_if_needed(room):
    if (room.bulbs and room.occupied and not room.vacancy_cancel and not room.closed
            and any(room.hass.states.is_state(eid, "on") for eid in room.bulbs)):
        room.schedule("spill")


def changed(manager):
    """Replace listeners on import, activation, remapping and room load/unload."""
    old = getattr(manager, "_topology", None)
    if old:
        for cancel in old.cancel:
            cancel()
    settings = _active(manager)
    if not settings and not old:
        return
    graph = manager._topology = _Topology(manager, settings) if settings and manager.rooms else None
    if graph:
        graph.watch(old)
    for room in manager.rooms.values():
        if graph and room.area in graph.rooms:
            _dim_if_needed(room)
        elif not old or room.area not in old.rooms:
            continue
        room.schedule_environment()
        # A newly mapped source also stops sharing with still-unmapped peers.
        manager.share_changed(room)


def topology(manager):
    if not (settings := _active(manager)):
        return None
    graph = getattr(manager, "_topology", None)
    if graph is None or graph.settings is not settings:
        # A room can read sensors before registration installs its listeners.
        return _Topology(manager, settings)
    return graph


def for_room(room):
    graph = topology(getattr(room, "manager", None))
    return graph if graph and room.area in graph.volumes else None


def open_path(manager, area_id, other_area):
    """Reviewed physical route, independent of occupancy, equipment or air sharing."""
    if not (graph := topology(manager)):
        return []
    room = graph.rooms.get(area_id)
    previous = graph.routes(area_id, room.now() if room else time(), destination=other_area)
    if other_area not in previous:
        return []
    path = []
    while other_area is not None:
        path.append(other_area)
        other_area = previous[other_area]
    path.reverse()
    return path


def check_spill(room):
    """Also catch bedtime, door expiry or the end of a bulb's settling interval."""
    if room.bulbs and (graph := for_room(room)) and room.area in graph.edges:
        _dim_if_needed(room)


def light_guards(room, edge, now):
    """Light spills through an uncertain door. Daylight needs a known open neighbor."""
    if edge == "exit" or not (graph := for_room(room)):
        return False, False
    spill = daylight = False
    check_lux = edge == "enter" and not room.cfg.get("illuminance")
    for other, link in graph.edges.get(room.area, ()):
        opened = graph.opened(link, now)
        if opened is False:
            continue
        peer = graph.rooms.get(other)
        if peer is None or peer.comfort_sleep() is not False:
            spill = True
        if opened and peer and check_lux and not daylight:
            lux = _reading(peer, "illuminance", now)
            if lux is not None and lux >= 2 * room.cfg["dark_below"]:
                sun = room.hass.states.get("sun.sun")
                elevation = value(sun.attributes.get("elevation")) if _fresh(sun, now) else None
                daylight = elevation is not None and elevation >= 5
    return spill, daylight


def _peers(room, now):
    if graph := for_room(room):
        for area in graph.routes(room.area, now):
            if area != room.area and (peer := graph.rooms.get(area)):
                yield peer


def cooler_air(room, temp, unit):
    now = room.now()
    for peer in _peers(room, now):
        other = _reading(peer, "temperature", now)
        if other is not None and temp - other >= (1.8 if unit == "°F" else 1):
            return True
    return False


def shared_registers(room, now):
    """Only a live damper on the same plant can already be supplying this airspace."""
    for peer in _peers(room, now):
        if (eid := peer.cfg.get("vent")) and peer.cfg["thermostat"] == room.cfg["thermostat"]:
            state = room.hass.states.get(eid)
            if _fresh(state, now) and state.state == "open":
                yield state


def solar_angles(room, sun):
    if graph := for_room(room):
        key = room.area, room.cfg["blind"]
        if key in graph.bearings:
            azimuth = value(sun.attributes.get("azimuth")) if _fresh(sun, room.now()) else None
            return graph.bearings[key], azimuth
    return None, None


def mixing_groups(manager, demands, now):
    """Only current requesters in a shared air volume may temper each other's demand."""
    if not (graph := topology(manager)):
        return None
    remaining = {r.area for r in demands if r.requesting and (r.occupied or r.sleeping) and r.area in graph.volumes}
    groups = {}
    while len(remaining) > 1:
        area = next(iter(remaining))
        group = remaining.intersection(graph.routes(area, now))
        remaining.difference_update(group)
        if len(group) > 1:
            for member in group:
                groups[member] = area, graph.volumes[member]
    return groups or None
