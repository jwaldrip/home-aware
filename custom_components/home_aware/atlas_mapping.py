"""Associate scan coordinates with Home Assistant without editing the registries."""

from collections import defaultdict
from math import cos, isfinite, pi, sin
import re
import unicodedata

from homeassistant.core import valid_entity_id
from homeassistant.helpers import area_registry as ar, device_registry as dr, entity_registry as er

from .const import DOMAIN, HVAC_ZONE
from .measurements import METRICS

_DOMAINS = {"light", "fan", "climate", "cover", "humidifier", "binary_sensor", "sensor", "switch", "media_player"}
_SENSORS = {"pm25", "humidity", "temperature", "illuminance", "carbon_dioxide", "volatile_organic_compounds_parts"}
_CONTACTS = {"door", "opening", "window", "garage_door"}
_FIELDS = {"presence", "sleep", "sleep_source", "bulbs", "doors", "lights", "thermostat", "fan", "purifier",
           "vent", "blind", "humidifier", "outdoor_pm25", "cooking", *METRICS}


def _key(name):
    return "".join(c for c in unicodedata.normalize("NFKC", name).casefold() if c.isalnum())


def match_rooms(hass, layout):
    by_name = defaultdict(set)
    for area in ar.async_get(hass).async_list_areas():
        for name in (area.name, *area.aliases):
            if key := _key(name):
                by_name[key].add(area.id)
    candidates = {}
    for room in layout["rooms"]:
        hits = by_name.get(_key(room["name"])) or by_name.get(_key(room["label"]))
        if hits and len(hits) == 1:
            candidates[room["id"]] = next(iter(hits))
    # Ambiguous pairs always require a person, not whichever room was scanned first.
    values = list(candidates.values())
    return {key: area for key, area in candidates.items() if values.count(area) == 1}


def room_index(manager):
    registry = er.async_get(manager.hass)

    def entity(item, domain, key):
        return registry.async_get_entity_id(domain, DOMAIN, f"{item.entry.entry_id}_{key}")

    rooms = {}
    for room in manager.rooms.values():
        if room.closed:
            continue
        rooms[room.area] = {
            "title": room.entry.title, "occupancy": entity(room, "binary_sensor", "occupancy"),
            "sleeping": room.comfort_sleep(), "airspace": room.cfg.get("airspace"),
            "controls": {k: entity(room, "switch", k + "_control") for k in room.scopes},
            "decisions": {k: entity(room, "sensor", k + "_decision") for k in room.scopes},
            "resume": entity(room, "button", "resume"),
            "measurements": {k: eid for k in (*METRICS, "airspace_pm25", "ventilation", "air_suggestion",
                                               "lighting_suggestion", "next_wake")
                             if (eid := entity(room, "sensor", k))},
            "devices": {k: v for k, v in room.cfg.items() if k in _FIELDS and v},
        }
    zones = []
    for controller in manager.controllers.values():
        areas = [manager.rooms[key].area if key in manager.rooms else None for key in controller.members]
        zones.append({"name": controller.entry.title, "rooms": [a for a in areas if a], "priority": areas[0],
                      "control": entity(controller, "switch", HVAC_ZONE + "_control"),
                      "decision": entity(controller, "sensor", HVAC_ZONE + "_decision")})
    return rooms, zones


def _class(hass, eid, entry=None):
    if (s := hass.states.get(eid)) and (kind := s.attributes.get("device_class")):
        return kind
    entry = entry or er.async_get(hass).async_get(eid)
    return (entry.device_class or entry.original_device_class) if entry else None


def _devices(manager, areas):
    devices = dr.async_get(manager.hass)
    assigned = {}
    for entry in er.async_get(manager.hass).entities.values():
        if entry.disabled or entry.hidden or entry.platform == DOMAIN or entry.domain not in _DOMAINS:
            continue
        area = entry.area_id
        if not area and entry.device_id and (device := devices.async_get(entry.device_id)):
            area = device.area_id
        if area in areas and (entry.domain != "sensor" or _class(manager.hass, entry.entity_id, entry) in _SENSORS):
            assigned[entry.entity_id] = area
    # Room equipment may not have a registry entry (e.g. YAML or a split light group).
    for room in manager.rooms.values():
        if room.area not in areas:
            continue
        for field in _FIELDS - {"outdoor_pm25", "lights"}:
            item = room.cfg.get(field)
            if item:
                for eid in (item if isinstance(item, (list, tuple)) else [item]):
                    if _known(manager.hass, eid):
                        assigned.setdefault(eid, room.area)
    return assigned


def _center(room):
    points = room["floor"]
    return [sum(axis) / len(points) for axis in zip(*points, strict=True)]


def propose(manager, model, membership):
    layout = model["layout"]
    rooms = {r["id"]: r for r in layout["rooms"]}
    areas = {v: k for k, v in membership.items()}
    devices = _devices(manager, areas)
    hints = {h["entity_id"]: h["position"] for h in model["light_hints"]}
    objects = defaultdict(list)
    for obj in layout["objects"]:
        objects[obj["room"], obj["category"].casefold()].append(obj)
    for opening in layout["openings"]:
        for rid in opening["rooms"]:
            objects[rid, opening["kind"]].append(opening)
    positions = []
    taken = defaultdict(int)
    for eid, area in sorted(devices.items()):
        domain = eid.split(".", 1)[0]
        rid = areas[area]
        room = rooms[rid]
        x, z = _center(room)
        source, anchor = "rule", None
        kind = _class(manager.hass, eid)
        role = {"media_player": "television", "climate": "thermostat", "light": "lamp"}.get(domain)
        if domain == "binary_sensor" and kind in _CONTACTS:
            role = "window" if kind == "window" else "door"
        elif domain == "cover" and kind in ("blind", "shade", "curtain", "shutter"):
            role = "window"
        elif domain == "binary_sensor" and "bed" in eid:
            role = "bed"
        elif domain == "switch" and "oven" in eid:
            role = "oven"
        targets = objects[rid, role]
        if domain == "light" and eid in hints:
            pos, source = hints[eid], "camera"
        elif len(targets) == 1:
            anchor, pos = targets[0]["id"], targets[0]["center"]
        else:
            n = taken[rid]
            taken[rid] += 1
            radius = min(0.18 * room["area_m2"] ** 0.5, 1.4) * (0.6 if n % 2 else 1)
            y = room["height"] - 0.12 if domain in ("light", "fan") else min(1.3, room["height"] / 2)
            pos = [round(x + radius * cos(n * pi * 0.76), 3), room["elevation"] + y,
                   round(z + radius * sin(n * pi * 0.76), 3)]
        positions.append({"entity_id": eid, "room": rid, "position": pos, "anchor": anchor,
                          "source": source, "status": "proposed"})
        if len(positions) == 1000:
            break
    return positions


def _require(ok, message):
    if not ok:
        raise ValueError(message)


def validate_membership(hass, layout, mapping):
    ids = {r["id"] for r in layout["rooms"]}
    _require(isinstance(mapping, dict) and mapping.keys() <= ids, "Unknown scan room")
    areas = ar.async_get(hass)
    result = {}
    for rid, area in mapping.items():
        if area is not None:
            _require(isinstance(area, str) and areas.async_get_area(area) and area not in result.values(),
                     "Each area can be mapped to one room")
            result[rid] = area
    return result


def _number(n):
    return type(n) in (float, int) and abs(n) <= 360 and isfinite(n)


def _known(hass, eid):
    return (isinstance(eid, str) and valid_entity_id(eid) and eid.split(".")[0] in _DOMAINS
            and (hass.states.get(eid) is not None or er.async_get(hass).async_get(eid) is not None))


def validate_edit(hass, model, body):
    fields = {"links", "placements", "membership", "active", "north_deg", "north_confirmed", "revision"}
    _require(set(body) == fields, "Incomplete layout review")
    layout = model["layout"]
    membership = validate_membership(hass, layout, body["membership"])
    _require(type(body["active"]) is bool and type(body["north_confirmed"]) is bool
             and _number(body["north_deg"]) and 0 <= body["north_deg"] < 360, "Invalid spatial settings")
    _require(not body["active"] or membership, "Match a room before activating spatial control")
    rooms = {r["id"] for r in layout["rooms"]}
    openings = {r["id"]: r for r in layout["openings"]}
    anchors = {r["id"]: (r["room"],) for r in layout["objects"]}
    seen = set()
    contacts = set()
    links = body["links"]
    _require(isinstance(links, list) and len(links) <= 1024, "Invalid connection list")
    for link in links:
        _require(isinstance(link, dict) and set(link) == {"id", "rooms", "kind", "enabled", "contact"},
                 "Invalid connection")
        key, kind, ends, contact = (link[k] for k in ("id", "kind", "rooms", "contact"))
        _require(isinstance(key, str) and key not in seen and type(link["enabled"]) is bool, "Invalid connection ID")
        seen.add(key)
        if key in openings:
            _require(kind == openings[key]["kind"], "Opening type changed")
        else:
            _require(re.fullmatch(r"manual_[a-z0-9_-]{1,64}", key) and kind in ("opening", "stairs"),
                     "Additional connections must be open passages or stairs")
        _require(isinstance(ends, list) and len(ends) == 2 and all(isinstance(v, str) for v in ends)
                 and ends[0] in rooms and ends[1] in rooms | {"outside"} and ends[0] != ends[1], "Invalid endpoints")
        if contact is not None:
            _require(kind in ("door", "window") and _known(hass, contact) and contact.startswith("binary_sensor.")
                     and _class(hass, contact) in (_CONTACTS - ({"window"} if kind == "door" else {"door", "garage_door"})),
                     "Select a matching door or window contact")
            entry = er.async_get(hass).async_get(contact)
            state = hass.states.get(contact)
            _require(not entry or entry.platform not in (DOMAIN, "group"), "Use an individual contact")
            _require(not state or "entity_id" not in state.attributes, "Use an individual contact")
            _require(contact not in contacts, "Each contact can be assigned to one opening")
            contacts.add(contact)
        anchors[key] = ends
    _require(openings.keys() <= seen, "Keep or disable each scanned opening")
    seen.clear()
    places = body["placements"]
    _require(isinstance(places, list) and len(places) <= 1000, "Invalid placement list")
    for row in places:
        _require(isinstance(row, dict) and set(row) == {"entity_id", "room", "position", "anchor", "status", "source"},
                 "Invalid placement")
        eid, rid, pos, anchor = (row[k] for k in ("entity_id", "room", "position", "anchor"))
        _require(_known(hass, eid) and eid not in seen and isinstance(rid, str) and rid in membership,
                 "Choose a known entity once in a mapped room")
        seen.add(eid)
        _require(row["source"] in ("camera", "user", "rule") and row["status"] in ("proposed", "confirmed"),
                 "Invalid confirmation")
        _require(anchor is None or (isinstance(anchor, str) and rid in anchors.get(anchor, ())), "Anchor is outside room")
        _require(isinstance(pos, list) and len(pos) == 3 and all(_number(n) and abs(n) <= 200 for n in pos),
                 "Use three finite coordinates")
    return {**body, "membership": membership, "model": model}
