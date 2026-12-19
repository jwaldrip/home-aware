"""Native setup and options for rooms and named HVAC zones."""

import probatio as vol

from homeassistant import config_entries
from homeassistant.core import callback
from homeassistant.helpers import area_registry as ar, selector

from .const import DEFAULTS, DOMAIN, HVAC_ZONE
from .forms import (
    ACTUATORS, SIGNALS, entities, flatten, number, optional_sections, suggestions,
    validate_cooking, validate_equipment, validate_routines,
)
from .lighting import leaves
from .measurements import convert
from .zone_form import ZoneForm, validate_binding


def room_schema(hass, options, error=None):
    fields = {
        vol.Optional("presence"): entities("binary_sensor"),
        vol.Optional("sleep"): entities(SIGNALS),
        vol.Optional("lights"): entities("light"),
        vol.Optional("buttons"): entities("event"),
        vol.Optional("scenes"): entities("scene"),
        vol.Optional("protected"): entities(["light", "switch"]),
        vol.Optional("illuminance"): entities("sensor", device_class="illuminance"),
    }
    limits = {
        "vacancy": (5, 7200), "hold": (0, 1440), "dark_below": (1, 200000),
        "day_brightness": (1, 100), "night_brightness": (1, 100),
        "day_kelvin": (1500, 9000), "night_kelvin": (1500, 9000),
    }
    for field, limits_pair in limits.items():
        fields[vol.Required(field, default=options.get(field, DEFAULTS[field]))] = number(*limits_pair)
    airspaces = {name for entry in hass.config_entries.async_entries(DOMAIN)
                 if (name := entry.options.get("shared_air", {}).get("airspace"))}
    fields.update(optional_sections(hass.config.units.temperature_unit, options, airspaces, error))
    return vol.Schema(fields)


def validate_room(hass, cfg, current=None):
    validate_routines(cfg)
    cfg["unit"] = str(hass.config.units.temperature_unit)
    cfg["bulbs"] = list(leaves(hass, cfg.get("lights", []), cfg.get("protected", [])))
    shared = cfg["shared_air"] = dict(cfg["shared_air"])
    if name := shared.pop("airspace", "").strip():
        shared["airspace"] = name
    room = flatten(cfg)
    equipment = validate_equipment(hass, room)
    indoor = set(room.get("pm25", ()))
    outdoor = set(room.get("outdoor_pm25", ()))
    if indoor & outdoor:
        raise ValueError("outdoor_overlap")
    shared_pm = False
    for other in hass.config_entries.async_entries(DOMAIN):
        if other.entry_id == current:
            continue
        if other.data.get("kind") == HVAC_ZONE:
            validate_cooking(hass, room.get("cooking"), other.data)
            validate_binding(room, current in other.options["rooms"], other.data["thermostat"])
            continue
        other_cfg = flatten(other.options)
        validate_cooking(hass, room.get("cooking"), other_cfg)
        validate_cooking(hass, other_cfg.get("cooking"), room)
        peer_pm = other_cfg.get("pm25", ())
        if indoor.intersection(other_cfg.get("outdoor_pm25", ())) or outdoor.intersection(peer_pm):
            raise ValueError("outdoor_overlap")
        peer_name = other_cfg.get("airspace", "").strip()
        if name and peer_name.casefold() == name.casefold():
            shared["airspace"] = peer_name
            if indoor.intersection(peer_pm):
                raise ValueError("duplicate_particles")
            shared_pm |= bool(peer_pm)
        if equipment.intersection(other_cfg.get(k) for k in ACTUATORS):
            raise ValueError("already_owned")
        assigned = set(other.options.get("bulbs", []))
        if assigned.intersection(cfg["bulbs"]) or assigned.intersection(cfg.get("protected", [])):
            raise ValueError("already_owned")
        if set(other.options.get("protected", [])).intersection(cfg["bulbs"]):
            raise ValueError("protected_light")
    # Validate only this room: removing a source must not strand its owner in the form.
    if room.get("purifier") and not (indoor or shared_pm or room["preclean_minutes"]):
        raise ValueError("needs_particles")


class RoomForm:
    async def async_step_room(self, user_input=None):
        editing = isinstance(self, config_entries.OptionsFlow)
        options = self.config_entry.options if editing else {}
        errors = {}
        if user_input is not None:
            cfg = dict(user_input)
            try:
                validate_room(self.hass, cfg, self.config_entry.entry_id if editing else None)
            except ValueError as err:
                errors["base"] = str(err)
            else:
                if editing:
                    return self.async_create_entry(title="", data=cfg)
                self._abort_if_unique_id_configured()
                return self.async_create_entry(title=self.area.name, data={"area_id": self.area.id}, options=cfg)
        initial = user_input if user_input is not None else (
            options if editing else suggestions(self.hass, self.area)
        )
        unit = self.hass.config.units.temperature_unit
        if initial.get("unit", unit) != unit:
            comfort = dict(initial["comfort"])
            for key in ("low", "high", "sleep_low", "sleep_high"):
                comfort[key] = round(convert(comfort[key], initial["unit"], unit) * 2) / 2
            initial = {**initial, "comfort": comfort}
        schema = self.add_suggested_values_to_schema(room_schema(self.hass, initial, errors.get("base")), initial)
        name = self.config_entry.title if editing else self.area.name
        return self.async_show_form(
            step_id="room", data_schema=schema, errors=errors, description_placeholders={"name": name},
        )


class HomeAwareFlow(RoomForm, ZoneForm, config_entries.ConfigFlow, domain=DOMAIN):
    VERSION = 1

    async def async_step_user(self, user_input=None):
        return self.async_show_menu(step_id="user", menu_options=["area", HVAC_ZONE])

    async def async_step_area(self, user_input=None):
        if user_input:
            self.area = ar.async_get(self.hass).async_get_area(user_input["area_id"])
            if self.area is None:
                return self.async_abort(reason="missing_area")
            await self.async_set_unique_id(self.area.id)
            self._abort_if_unique_id_configured()
            return await self.async_step_room()
        return self.async_show_form(
            step_id="area", data_schema=vol.Schema({vol.Required("area_id"): selector.AreaSelector()}), last_step=False,
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry):
        return HomeAwareOptions()


class HomeAwareOptions(RoomForm, ZoneForm, config_entries.OptionsFlowWithReload):
    async def async_step_init(self, user_input=None):
        if self.config_entry.data.get("kind") == HVAC_ZONE:
            return await self.async_step_hvac_zone(user_input)
        return await self.async_step_room(user_input)
