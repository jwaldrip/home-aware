"""One editable config entry per Home Assistant area."""

import probatio as vol

from homeassistant import config_entries
from homeassistant.core import callback
from homeassistant.helpers import area_registry as ar, selector

from .const import DEFAULTS, DOMAIN
from .forms import ACTUATORS, entities, flatten, number, optional_sections, suggestions, validate_equipment
from .lighting import leaves
from .measurements import convert


def room_schema(hass, options):
    fields = {
        vol.Required("presence"): entities("binary_sensor"),
        vol.Optional("sleep"): entities(["binary_sensor", "input_boolean", "switch"]),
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
    fields.update(optional_sections(hass.config.units.temperature_unit, options))
    return vol.Schema(fields)


def validate_room(hass, cfg, current=None):
    if not cfg.get("presence"):
        raise ValueError("no_presence")
    cfg["unit"] = str(hass.config.units.temperature_unit)
    cfg["bulbs"] = list(leaves(hass, cfg.get("lights", []), cfg.get("protected", [])))
    equipment = validate_equipment(hass, flatten(cfg))
    for other in hass.config_entries.async_entries(DOMAIN):
        if other.entry_id == current:
            continue
        other_cfg = flatten(other.options)
        if equipment.intersection(other_cfg.get(k) for k in ACTUATORS):
            raise ValueError("already_owned")
        assigned = set(other.options.get("bulbs", []))
        if assigned.intersection(cfg["bulbs"]) or assigned.intersection(cfg.get("protected", [])):
            raise ValueError("already_owned")
        if set(other.options.get("protected", [])).intersection(cfg["bulbs"]):
            raise ValueError("protected_light")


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
        schema = self.add_suggested_values_to_schema(room_schema(self.hass, initial), initial)
        return self.async_show_form(step_id="room", data_schema=schema, errors=errors)


class HomeAwareFlow(RoomForm, config_entries.ConfigFlow, domain=DOMAIN):
    VERSION = 1

    async def async_step_user(self, user_input=None):
        if user_input:
            self.area = ar.async_get(self.hass).async_get_area(user_input["area_id"])
            if self.area is None:
                return self.async_abort(reason="missing_area")
            await self.async_set_unique_id(self.area.id)
            self._abort_if_unique_id_configured()
            return await self.async_step_room()
        return self.async_show_form(
            step_id="user", data_schema=vol.Schema({vol.Required("area_id"): selector.AreaSelector()})
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry):
        return RoomOptions()


class RoomOptions(RoomForm, config_entries.OptionsFlowWithReload):
    async def async_step_init(self, user_input=None):
        return await self.async_step_room(user_input)
