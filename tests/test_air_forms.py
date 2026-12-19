"""Create and edit rooms through Core without writing to any real device."""

import probatio
from homeassistant.data_entry_flow import InvalidData
from homeassistant.helpers import area_registry, device_registry, entity_registry
from homeassistant.helpers.config_validation import custom_serializer

from harness import CoreCase

MOTION = "binary_sensor.motion"
INDOOR = "sensor.indoor_pm"
OUTDOOR = "sensor.outdoor_pm"
FILTER = "fan.filter"
DOOR = "binary_sensor.interior_door"
NIGHT = {"bedtime": "00:15", "night_end": "07:00", "bedtime_when": "input_boolean.staying"}


def sections(form):
    fields = probatio.to_field_list(form["data_schema"], custom_serializer=custom_serializer)
    return {field["name"]: field for field in fields if field.get("type") == "expandable"}


def choices(section, name):
    return next(field["selector"] for field in section["schema"] if field["name"] == name)


class TestAirForms(CoreCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.set(MOTION, "off")
        self.set(DOOR, "on", {"device_class": "door"})
        self.set(FILTER, "off", {"supported_features": 57, "percentage_step": 100 / 3, "percentage": 0})
        self.set(NIGHT["bedtime_when"], "off")
        for eid in (INDOOR, OUTDOOR):
            self.set(eid, "5", {"device_class": "pm25", "unit_of_measurement": "µg/m³"})
        self.record("fan", ["turn_on", "turn_off", "set_percentage"])

    async def test_first_zone_retry_edit_and_clear(self):
        registry = entity_registry.async_get(self.hass)
        rh = registry.async_get_or_create("sensor", "test", "humidity", original_device_class="humidity")
        self.set(rh.entity_id, "40", {"device_class": "humidity", "unit_of_measurement": "%"})
        area = area_registry.async_get(self.hass).async_create("Kitchen", humidity_entity_id=rh.entity_id)
        registry.async_update_entity(rh.entity_id, area_id=area.id)
        flow = self.hass.config_entries.flow
        start = await self.start_flow("area")
        form = await flow.async_configure(start["flow_id"], {"area_id": area.id})
        groups = sections(form)
        self.assertEqual(groups["air"]["default"]["humidity"], [rh.entity_id])
        self.assertEqual(groups["air"]["default"]["sleep_speed"], "low")
        self.assertEqual(groups["shared_air"]["default"], {"smoke_limit": 35})
        self.assertIn("text", choices(groups["shared_air"], "airspace"))
        self.assertEqual(choices(groups["air"], "sleep_speed")["select"]["options"], ["off", "low", "medium"])
        air = {**groups["air"]["default"], "pm25": [INDOOR], "co2": ["sensor.carbon"], "purifier": FILTER,
               "preclean_minutes": 30, "sleep_speed": "medium", "pm_target": 12, "sleep_exception": 12}
        shared = {"airspace": "  Main floor  ", "doors": [DOOR], "cooking": "input_boolean.cooking",
                  "outdoor_pm25": [OUTDOOR], "smoke_limit": 22}
        failed = await flow.async_configure(form["flow_id"], {
            "presence": [MOTION], "air": air, "shared_air": shared, "night": NIGHT,
        })
        self.assertEqual(failed["errors"], {"base": "invalid_exception"})
        retry = sections(failed)
        for key, attempted in (("air", air), ("shared_air", shared)):
            self.assertTrue(retry[key]["expanded"])
            self.assertEqual(retry[key]["default"], attempted)
        retry_groups = {key: group["default"] for key, group in retry.items()}
        retry_groups["air"] = {**retry_groups["air"], "sleep_exception": 45}
        room = await self._submit(failed, {"presence": [MOTION], **retry_groups}, None)
        entry = room.entry
        self.assertEqual(entry.options["shared_air"], {**shared, "airspace": "Main floor"})
        self.assertEqual(room.cfg["bedtime"], "00:15:00")
        self.assertEqual(room.cfg["sleep_exception"], 45)
        self.assertEqual(self.calls, [])
        await self.enable(room, "purifier")
        manager = self.hass.config_entries.options
        edit = await manager.async_init(entry.entry_id)
        saved = sections(edit)
        for key in ("air", "shared_air"):
            self.assertEqual(saved[key]["default"], entry.options[key])
        picker = choices(saved["shared_air"], "airspace")["select"]
        self.assertTrue(picker["custom_value"])
        self.assertEqual(picker["options"], ["Main floor"])
        unchanged = {key: group["default"] for key, group in saved.items()}
        result = await manager.async_configure(edit["flow_id"], {"presence": [MOTION], **unchanged})
        self.assertEqual(result["type"], "create_entry", result)
        await self.settle()
        self.assertTrue(self.hass.states.is_state(self.entity(room, "switch", "purifier_control"), "on"))
        edit = await manager.async_init(entry.entry_id)
        result = await manager.async_configure(edit["flow_id"], {
            "presence": [MOTION], "shared_air": {"airspace": "   ", "doors": [DOOR]},
        })
        self.assertEqual(result["errors"], {"base": "needs_airspace"})
        self.assertEqual(entry.options["shared_air"]["airspace"], "Main floor")
        self.assertTrue(self.hass.states.is_state(self.entity(room, "switch", "purifier_control"), "on"))
        result = await manager.async_configure(edit["flow_id"], {
            "presence": [MOTION], "shared_air": {"airspace": "", "doors": [], "outdoor_pm25": []},
        })
        self.assertEqual(result["type"], "create_entry", result)
        await self.settle()
        self.assertNotIn("airspace", entry.options["shared_air"])
        self.assertNotIn("cooking", entry.runtime_data.cfg)
        self.assertFalse(entry.runtime_data.cfg.get("doors"))
        self.assertFalse(entry.runtime_data.cfg.get("outdoor_pm25"))
        self.assertEqual(entry.options["air"], retry_groups["air"])
        self.assertTrue(self.hass.states.is_state(self.entity(room, "switch", "purifier_control"), "off"))
        self.assertEqual(self.calls, [])

    async def test_shared_source_or_explicit_preclean_can_replace_local_pm(self):
        source = await self.add_room("Hall", {
            "presence": [MOTION], "air": {"pm25": [INDOOR]}, "shared_air": {"airspace": "Straße"},
        })
        await self.add_room("Independent", {"presence": [MOTION], "air": {"pm25": [INDOOR]},
                                           "shared_air": {"airspace": "Separate"}})
        await self.add_room("Repeated", {"presence": [MOTION], "air": {"pm25": [INDOOR]},
                                        "shared_air": {"airspace": " STRASSE "}}, "duplicate_particles")
        await self.add_room("No monitor", {"presence": [MOTION], "air": {"purifier": FILTER},
                                          "shared_air": {"airspace": "Other"}}, "needs_particles")
        room = await self.add_room("Study", {"presence": [MOTION], "air": {"purifier": FILTER},
                                            "shared_air": {"airspace": " STRASSE ", "doors": [DOOR]}})
        self.assertEqual(room.cfg["airspace"], "Straße")
        manager = self.hass.config_entries.options
        edit = await manager.async_init(source.entry.entry_id)
        result = await manager.async_configure(edit["flow_id"], {"presence": [MOTION], "air": {}})
        self.assertEqual(result["type"], "create_entry", result)
        await self.settle()
        self.assertNotIn("pm25", source.entry.runtime_data.cfg)
        edit = await manager.async_init(room.entry.entry_id)
        result = await manager.async_configure(edit["flow_id"], {"presence": [MOTION]})
        self.assertEqual(result["errors"], {"base": "needs_particles"})
        result = await manager.async_configure(edit["flow_id"], {
            "presence": [MOTION], "shared_air": {}, "night": NIGHT,
            "air": {"purifier": FILTER, "preclean_minutes": 180, "sleep_speed": "off"},
        })
        self.assertEqual(result["type"], "create_entry", result)
        await self.settle()
        self.assertNotIn("airspace", room.entry.runtime_data.cfg)
        self.assertEqual(room.entry.runtime_data.cfg["preclean_minutes"], 180)
        self.assertEqual(room.entry.runtime_data.cfg["sleep_speed"], "off")
        self.assertEqual(self.calls, [])

    async def test_invalid_inputs_cannot_connect_rooms_or_drive_their_own_controls(self):
        source = await self.add_room("Source", {
            "presence": [MOTION], "air": {"purifier": FILTER, "pm25": [INDOOR], "voc": ["sensor.voc"]},
            "shared_air": {"airspace": "Downstairs", "outdoor_pm25": [OUTDOOR], "cooking": "switch.range"},
            "protected": ["switch.relay"], "comfort": {"climate_enabled": "input_boolean.allowed"},
        })
        pm = self.entity(source, "sensor", "pm25")
        control = self.entity(source, "switch", "purifier_control")
        self.set("sensor.aggregate", "5", {"entity_id": [INDOOR, OUTDOOR]})
        self.set("switch.kitchen", "on", {"entity_id": [control]})
        self.set("fan.group", "off", {"entity_id": [FILTER]})
        self.set("binary_sensor.motion", "on", {"device_class": "motion"})
        device = device_registry.async_get(self.hass).async_get_or_create(
            config_entry_id=source.entry.entry_id, identifiers={("test", "filter")},
        )
        registry = entity_registry.async_get(self.hass)
        fan = registry.async_get_or_create("fan", "test", "fan", device_id=device.id)
        boost = registry.async_get_or_create("switch", "test", "boost", device_id=device.id)
        cases = (
            ("Missing door zone", {}, {"doors": [DOOR]}, "needs_airspace"),
            ("Not a door", {}, {"airspace": "Downstairs", "doors": [MOTION]}, "invalid_doors"),
            ("No advisory", {}, {"outdoor_pm25": [OUTDOOR]}, "needs_ventilation_sensor"),
            ("Dual role", {"pm25": ["sensor.both"], "co2": ["sensor.co2"]}, {"outdoor_pm25": ["sensor.both"]}, "outdoor_overlap"),
            ("Inside to outside", {"co2": ["sensor.co2"]}, {"outdoor_pm25": [INDOOR]}, "outdoor_overlap"),
            ("Outside to inside", {"pm25": [OUTDOOR]}, {}, "outdoor_overlap"),
            ("No bedtime", {"purifier": "fan.new", "preclean_minutes": 5}, {}, "invalid_preclean"),
            ("Exception below target", {"sleep_exception": 4}, {}, "invalid_exception"),
            ("Invalid threshold", {}, {"smoke_limit": "nan"}, "invalid_air_level"),
            ("No local PM", {}, {"airspace": "Downstairs", "cooking": "switch.range"}, "needs_local_particles"),
            ("Own PM", {"pm25": [pm]}, {}, "feedback"),
            ("Own output", {"pm25": [INDOOR]}, {"cooking": control}, "feedback"),
            ("Power", {"pm25": [INDOOR]}, {"cooking": "switch.relay"}, "feedback"),
            ("Thermostat gate", {"pm25": [INDOOR]}, {"cooking": "input_boolean.allowed"}, "feedback"),
            ("Equipment switch", {"pm25": [INDOOR], "purifier": fan.entity_id}, {"cooking": boost.entity_id}, "feedback"),
            ("Nested PM", {"pm25": ["sensor.aggregate"]}, {}, "invalid_air_group"),
            ("Nested signal", {"pm25": [INDOOR]}, {"cooking": "switch.kitchen"}, "invalid_air_group"),
            ("Nested filter", {"pm25": [INDOOR], "purifier": "fan.group"}, {}, "invalid_air_group"),
        )
        for name, air, shared, reason in cases:
            with self.subTest(name=name):
                await self.add_room(name, {"presence": [MOTION], "air": air, "shared_air": shared}, reason)
        await self.add_room("No purifier", {"presence": [MOTION], "night": NIGHT, "air": {"preclean_minutes": 5}},
                            "invalid_preclean")
        await self.add_room("Becomes relay", {"presence": [MOTION], "protected": ["switch.range"]}, "feedback")
        self.assertEqual(self.calls, [])

    async def test_selector_limits_reject_out_of_range_or_unknown_settings(self):
        room = await self.add_room("Study", {"presence": [MOTION]})
        manager = self.hass.config_entries.options
        edit = await manager.async_init(room.entry.entry_id)
        for section, key, bad in (
            ("air", "preclean_minutes", 181), ("air", "sleep_speed", "high"),
            ("air", "sleep_exception", -1), ("air", "sleep_exception", 501),
            ("shared_air", "smoke_limit", 0), ("shared_air", "smoke_limit", 501),
            ("shared_air", "cooking", FILTER),
        ):
            with self.subTest(key=key, bad=bad), self.assertRaises(InvalidData) as error:
                await manager.async_configure(edit["flow_id"], {"presence": [MOTION], section: {key: bad}})
            self.assertEqual(error.exception.path, [section, key])
        manager.async_abort(edit["flow_id"])
