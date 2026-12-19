"""Set up and edit one HVAC zone without rewriting its member rooms."""

import probatio as vol

from homeassistant import config_entries
from homeassistant.helpers import selector

from .common import valid, value
from .const import DOMAIN, HVAC_ZONE
from .forms import entities, flatten, normalize_times, number, reject_feedback, validate_cooking
from .measurements import convert


def zone_schema(rooms, unit, initial, editing):
    fahrenheit = unit == "°F"
    defaults = {
        "window": "all_day", "start": "21:00:00", "end": "08:00:00",
        "strategy": "gentle", "floor": 62 if fahrenheit else 17, "ceiling": 80 if fahrenheit else 27,
        "heat_to": 78 if fahrenheit else 25.5, "cool_to": 65 if fahrenheit else 18.5, "hold": 60,
        **initial,
    }

    def required(key):
        return vol.Required(key, default=defaults[key]) if key in defaults else vol.Required(key)

    fields = {required("name"): selector.TextSelector()}
    if not editing:
        fields[required("thermostat")] = entities("climate", False)
    choices = [{"label": entry.title, "value": entry.entry_id} for entry in rooms]
    fields.update({
        required("rooms"): selector.SelectSelector({"options": choices, "mode": "list", "multiple": True}),
        required("priority"): selector.SelectSelector({"options": choices, "mode": "dropdown"}),
        required("window"): selector.SelectSelector({"options": ["all_day", "scheduled"], "translation_key": "window"}),
        required("start"): selector.TimeSelector(),
        required("end"): selector.TimeSelector(),
        required("strategy"): selector.SelectSelector({"options": ["gentle", "forced"], "translation_key": "strategy"}),
    })
    for key in ("floor", "ceiling", "heat_to", "cool_to"):
        fields[required(key)] = number(50, 89.6, 0.5) if fahrenheit else number(10, 32, 0.5)
    fields[required("hold")] = number(0, 1440)
    return vol.Schema(fields)


def validate_binding(room, member, thermostat):
    """Enforce the same ownership rules from either side of a room edit."""
    if member:
        if not room.get("temperature"):
            raise ValueError("needs_temperature")
        if room.get("thermostat") and room["thermostat"] != thermostat:
            raise ValueError("wrong_thermostat")
    elif room.get("thermostat") == thermostat:
        raise ValueError("unlisted_room")


def validate_forced(hass, thermostat, cfg):
    if not cfg["floor"] <= cfg["cool_to"] < cfg["heat_to"] <= cfg["ceiling"]:
        raise ValueError("invalid_targets")
    state = hass.states.get(thermostat)
    attrs = state.attributes if valid(state) else {}
    modes = attrs.get("hvac_modes")
    if not isinstance(modes, (list, tuple, set, frozenset)) or not all(mode in modes for mode in ("heat", "cool", "off")):
        raise ValueError("unsupported_thermostat")
    # Climate capabilities are displayed in HA's current unit. A saved zone
    # retains its own unit even if the system switched since it was created.
    unit = attrs.get("temperature_unit", hass.config.units.temperature_unit)
    minimum = convert(value(attrs.get("min_temp")), unit, cfg["unit"])
    maximum = convert(value(attrs.get("max_temp")), unit, cfg["unit"])
    if minimum is None or maximum is None or not minimum <= cfg["cool_to"] < cfg["heat_to"] <= maximum:
        raise ValueError("unsupported_targets")


def validate_zone(hass, rooms, thermostat, cfg, current):
    reject_feedback(hass, [thermostat])
    members = set(cfg["rooms"])
    if not members or len(members) != len(cfg["rooms"]) or not members.issubset(rooms):
        raise ValueError("invalid_rooms")
    if cfg["priority"] not in members:
        raise ValueError("invalid_priority")
    for other in hass.config_entries.async_entries(DOMAIN):
        if other.entry_id == current:
            continue
        if other.data.get("kind") == HVAC_ZONE:
            if other.data["thermostat"] == thermostat:
                raise ValueError("duplicate_thermostat")
            if members.intersection(other.options["rooms"]):
                raise ValueError("zone_overlap")
        else:
            room = flatten(other.options)
            validate_cooking(hass, room.get("cooking"), {"thermostat": thermostat})
            validate_binding(room, other.entry_id in members, thermostat)
    normalize_times(cfg, "start", "end")
    if cfg["start"] == cfg["end"]:
        raise ValueError("invalid_window")
    if not cfg["floor"] < cfg["ceiling"]:
        raise ValueError("invalid_band")
    if value(cfg["heat_to"]) is None or value(cfg["cool_to"]) is None:
        raise ValueError("invalid_targets")
    if cfg["strategy"] == "forced":
        validate_forced(hass, thermostat, cfg)


class ZoneForm:
    async def async_step_hvac_zone(self, user_input=None):
        entry = self.config_entry if isinstance(self, config_entries.OptionsFlow) else None
        rooms = {item.entry_id: item for item in self.hass.config_entries.async_entries(DOMAIN)
                 if "area_id" in item.data and flatten(item.options).get("temperature")}
        if not rooms:
            return self.async_abort(reason="no_rooms")
        unit = entry.options["unit"] if entry else str(self.hass.config.units.temperature_unit)
        errors = {}
        if user_input is not None:
            cfg = {**user_input, "unit": unit}
            name = cfg.pop("name").strip()
            thermostat = entry.data["thermostat"] if entry else cfg.pop("thermostat")
            try:
                if not name:
                    raise ValueError("invalid_name")
                validate_zone(self.hass, rooms, thermostat, cfg, entry.entry_id if entry else None)
            except ValueError as err:
                errors["base"] = str(err)
            else:
                if entry:
                    if name != entry.title:
                        self.hass.config_entries.async_update_entry(entry, title=name)
                    return self.async_create_entry(title="", data=cfg)
                await self.async_set_unique_id(f"{HVAC_ZONE}:{thermostat}")
                self._abort_if_unique_id_configured()
                return self.async_create_entry(
                    title=name, data={"kind": HVAC_ZONE, "thermostat": thermostat}, options=cfg,
                )
        initial = user_input if user_input is not None else ({**entry.options, "name": entry.title} if entry else {})
        placeholders = {"unit": unit}
        if entry:
            placeholders.update(name=entry.title, thermostat=entry.data["thermostat"])
        return self.async_show_form(
            step_id=HVAC_ZONE, data_schema=zone_schema(rooms.values(), unit, initial, entry is not None),
            errors=errors, description_placeholders=placeholders,
        )
