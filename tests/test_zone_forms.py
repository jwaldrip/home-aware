"""Exercise both native setup paths and their saved options in Core."""

import probatio
from homeassistant.const import WEEKDAYS
from homeassistant.helpers.config_validation import custom_serializer
from homeassistant.util.unit_system import METRIC_SYSTEM

from harness import CoreCase

MOTION = "binary_sensor.motion"
THERMOSTAT = "climate.central"
CAPABILITIES = {"hvac_modes": ["heat", "cool", "off"], "min_temp": 60, "max_temp": 88}


def fields(form):
    serialized = probatio.to_field_list(form["data_schema"], custom_serializer=custom_serializer)
    return {field["name"]: field for field in serialized}


class TestZoneForms(CoreCase):
    async def measured_room(self, name, **comfort):
        sensor = f"sensor.{name.lower()}_temperature"
        self.set(sensor, "70", {"unit_of_measurement": "°F", "device_class": "temperature"})
        self.set(MOTION, "off")
        return await self.add_room(name, {"presence": [MOTION], "comfort": {"temperature": [sensor], **comfort}})

    async def test_checklist_and_schedule_survive_edit(self):
        await self.add_room("Landing", {"presence": [MOTION]})
        result = await self.start_flow("hvac_zone")
        self.assertEqual(result["reason"], "no_rooms")
        den = await self.measured_room("Den", thermostat=THERMOSTAT)
        hall = await self.measured_room("Hall")
        self.set(THERMOSTAT, "off", CAPABILITIES)
        form = await self.start_flow("hvac_zone")
        selectors = fields(form)
        checklist = selectors["rooms"]["selector"]["select"]
        self.assertEqual(checklist["mode"], "list")
        self.assertTrue(checklist["multiple"])
        self.assertCountEqual(checklist["options"], [
            {"label": room.entry.title, "value": room.entry.entry_id} for room in (den, hall)
        ])
        self.assertEqual(selectors["priority"]["selector"]["select"]["options"], checklist["options"])
        self.assertEqual(selectors["strategy"]["default"], "gentle")
        zone = await self._submit(form, {
            "name": " Upstairs ", "thermostat": THERMOSTAT, "rooms": [den.entry.entry_id, hall.entry.entry_id],
            "priority": den.entry.entry_id, "strategy": "forced", "window": "scheduled",
            "start": "22:15", "end": "07:45:00", "hold": 0, "ceiling": 79,
        }, None)
        entry = zone.entry
        self.assertEqual(entry.title, "Upstairs")
        self.assertEqual(entry.unique_id, f"hvac_zone:{THERMOSTAT}")
        self.assertEqual(entry.data, {"kind": "hvac_zone", "thermostat": THERMOSTAT})
        self.assertEqual(entry.options, {
            "rooms": [den.entry.entry_id, hall.entry.entry_id], "priority": den.entry.entry_id,
            "window": "scheduled", "start": "22:15:00", "end": "07:45:00", "strategy": "forced",
            "floor": 62, "ceiling": 79, "heat_to": 78, "cool_to": 65, "hold": 0, "unit": "°F",
        })
        old = dict(entry.options)
        manager = self.hass.config_entries.options
        form = await manager.async_init(entry.entry_id)
        saved = fields(form)
        self.assertNotIn("thermostat", saved)
        self.assertEqual(form["description_placeholders"]["thermostat"], THERMOSTAT)
        for key in old.keys() - {"unit"}:
            self.assertEqual(saved[key]["default"], old[key], key)
        result = await manager.async_configure(form["flow_id"], {"name": "Upper floor", "priority": hall.entry.entry_id})
        self.assertEqual(result["type"], "create_entry", result)
        await self.settle()
        self.assertEqual(entry.title, "Upper floor")
        self.assertEqual(entry.options, {**old, "priority": hall.entry.entry_id})

    async def test_metric_limits_keep_their_unit_when_system_changes(self):
        previous = self.hass.config.units
        self.hass.config.units = METRIC_SYSTEM
        den = await self.measured_room("Den")
        zone = await self.add_zone("Lower floor", THERMOSTAT, [den], den)
        self.assertEqual(zone.entry.options, {
            "rooms": [den.entry.entry_id], "priority": den.entry.entry_id, "window": "all_day",
            "start": "21:00:00", "end": "08:00:00", "strategy": "gentle", "floor": 17,
            "ceiling": 27, "heat_to": 25.5, "cool_to": 18.5, "hold": 60, "unit": "°C",
        })
        self.hass.config.units = previous
        self.set(THERMOSTAT, "off", CAPABILITIES)
        manager = self.hass.config_entries.options
        form = await manager.async_init(zone.entry.entry_id)
        self.assertEqual(form["description_placeholders"]["unit"], "°C")
        result = await manager.async_configure(form["flow_id"], {"strategy": "forced"})
        self.assertEqual(result["type"], "create_entry", result)
        await self.settle()
        self.assertEqual(zone.entry.options["heat_to"], 25.5)
        self.assertEqual(zone.entry.options["unit"], "°C")

    async def test_zone_validation_and_thermostat_capabilities(self):
        den = await self.measured_room("Den")
        hall = await self.measured_room("Hall")
        for rooms, priority, options, reason in (
            ([], den, {}, "invalid_rooms"),
            ([den, den], den, {}, "invalid_rooms"),
            ([den], hall, {}, "invalid_priority"),
            ([den], den, {"window": "scheduled", "start": "08:00"}, "invalid_window"),
            ([den], den, {"floor": 80}, "invalid_band"),
            ([den], den, {"heat_to": "NaN"}, "invalid_targets"),
            ([den], den, {"strategy": "forced", "cool_to": 61}, "invalid_targets"),
            ([den], den, {"strategy": "forced", "heat_to": 65}, "invalid_targets"),
            ([den], den, {"strategy": "forced", "heat_to": 81}, "invalid_targets"),
            ([den], den, {"strategy": "forced"}, "unsupported_thermostat"),
        ):
            with self.subTest(options=options, reason=reason):
                await self.add_zone("Central", THERMOSTAT, rooms, priority, error=reason, **options)
        self.set(THERMOSTAT, "off", {**CAPABILITIES, "hvac_modes": ["heat", "off"]})
        await self.add_zone("Central", THERMOSTAT, [den], den, strategy="forced", error="unsupported_thermostat")
        self.set(THERMOSTAT, "off", {**CAPABILITIES, "max_temp": 77})
        await self.add_zone("Central", THERMOSTAT, [den], den, strategy="forced", error="unsupported_targets")
        self.assertEqual(len(self.hass.config_entries.async_entries("home_aware")), 2)

    async def test_ownership_is_checked_in_both_directions(self):
        den = await self.measured_room("Den", thermostat=THERMOSTAT)
        hall = await self.measured_room("Hall")
        study = await self.measured_room("Study", thermostat="climate.other")
        await self.add_zone("Shared", THERMOSTAT, [hall], hall, error="unlisted_room")
        await self.add_zone("Shared", THERMOSTAT, [den, study], den, error="wrong_thermostat")
        zone = await self.add_zone("Shared", THERMOSTAT, [den, hall], den)
        await self.add_zone("Duplicate", THERMOSTAT, [den, hall], den, error="duplicate_thermostat")
        await self.add_zone("Overlap", "climate.other", [hall, study], study, error="zone_overlap")
        manager = self.hass.config_entries.options
        for entry, updates, reason in (
            (zone.entry, {"rooms": [hall.entry.entry_id], "priority": hall.entry.entry_id}, "unlisted_room"),
            (hall.entry, {"presence": [MOTION], "comfort": {}}, "needs_temperature"),
            (den.entry, {"presence": [MOTION], "comfort": {"temperature": ["sensor.den_temperature"],
                                                           "thermostat": "climate.other"}}, "wrong_thermostat"),
            (study.entry, {"presence": [MOTION], "comfort": {"temperature": ["sensor.study_temperature"],
                                                             "thermostat": THERMOSTAT}}, "unlisted_room"),
            (hall.entry, {"presence": [MOTION], "covers": {"vent": "cover.hall"}}, "needs_thermostat"),
        ):
            with self.subTest(title=entry.title, reason=reason):
                before = dict(entry.options)
                form = await manager.async_init(entry.entry_id)
                result = await manager.async_configure(form["flow_id"], updates)
                self.assertEqual(result["errors"], {"base": reason})
                self.assertEqual(entry.options, before)
                manager.async_abort(form["flow_id"])


class TestRoomRoutines(CoreCase):
    async def test_edit_legacy_room_without_routine_sections(self):
        room = await self.add_room("Library", {"presence": [MOTION], "comfort": {"low": 69}})
        entry = room.entry
        legacy = {key: val for key, val in entry.options.items() if key not in ("night", "wake", "activity")}
        self.hass.config_entries.async_update_entry(entry, options=legacy)
        self.assertTrue(await self.hass.config_entries.async_reload(entry.entry_id))
        await self.settle()
        self.assertEqual(entry.runtime_data.cfg["low"], 69)
        manager = self.hass.config_entries.options
        form = await manager.async_init(entry.entry_id)
        result = await manager.async_configure(form["flow_id"], {
            "presence": [MOTION], "activity": {"sustain": ["switch.reading"]},
        })
        self.assertEqual(result["type"], "create_entry", result)
        await self.settle()
        cfg = entry.runtime_data.cfg
        self.assertEqual(cfg["low"], 69)
        self.assertEqual(cfg["sustain"], ["switch.reading"])
        self.assertEqual(cfg["ramp_minutes"], 15)
        self.assertFalse(cfg.get("plans"))
        self.assertFalse(cfg.get("bedtime"))

    async def test_pulse_only_room_with_bedtime_and_two_wake_plans(self):
        room = await self.add_room("Loft", {
            "sleep": ["binary_sensor.bed"],
            "activity": {"pulse": ["event.door"], "sustain": ["switch.workbench"]},
            "night": {"bedtime": "22:00", "night_end": "08:30", "bedtime_when": "input_boolean.tonight",
                      "morning_when": "input_boolean.stayed", "sleep_source": "media_player.sound_machine"},
            "wake": {"plans": [
                {"label": "School", "calendar": "calendar.term", "all_day_start": "08:15",
                 "travel_sensor": "sensor.drive", "present": "person.student", "ready_minutes": 35},
                {"label": "Saturday", "days": ["sat"], "fallback": "09:00"},
            ], "ramp_minutes": 0, "alarm_script": "script.chime"},
        })
        self.assertEqual(room.cfg["presence"], [])
        self.assertEqual(room.cfg["activity_limit"], 120)
        self.assertEqual(room.cfg["sleep_attribute"], "current_favorite_name")
        self.assertEqual(room.cfg["sleep_value"], "Hush")
        self.assertEqual(room.cfg["bedtime"], "22:00:00")
        school, saturday = room.cfg["plans"]
        self.assertEqual(school["all_day_start"], "08:15:00")
        self.assertEqual(school["days"], WEEKDAYS)
        self.assertEqual(school["travel_minutes"], 0)
        self.assertNotIn("fallback", school)
        self.assertEqual(saturday, {"label": "Saturday", "days": ["sat"], "fallback": "09:00:00",
                                     "earliest": "04:00:00", "latest": "11:00:00", "ready_minutes": 0,
                                     "travel_minutes": 0})
        manager = self.hass.config_entries.options
        form = await manager.async_init(room.entry.entry_id)
        specs = fields(form)
        wake = specs["wake"]
        plan_selector = next(item for item in wake["schema"] if item["name"] == "plans")["selector"]["object"]
        self.assertTrue(plan_selector["multiple"])
        self.assertIn("time", plan_selector["fields"]["all_day_start"]["selector"])
        self.assertNotIn("default", plan_selector["fields"]["fallback"])
        self.assertEqual(wake["default"]["plans"], [school, saturday])
        groups = {key: spec["default"] for key, spec in specs.items() if spec.get("type") == "expandable"}
        groups["wake"] = {**groups["wake"], "wake_brightness": 60}
        result = await manager.async_configure(form["flow_id"], {"sleep": ["binary_sensor.bed"], **groups})
        self.assertEqual(result["type"], "create_entry", result)
        await self.settle()
        cfg = room.entry.runtime_data.cfg
        self.assertEqual(cfg["plans"], [school, saturday])
        self.assertEqual(cfg["wake_brightness"], 60)
        self.assertEqual(cfg["ramp_minutes"], 0)
        self.assertEqual(cfg["morning_when"], "input_boolean.stayed")

    async def test_invalid_inputs_cannot_start_occupancy_or_schedule_an_alarm(self):
        await self.add_room("Sustain", {"activity": {"sustain": ["switch.desk"]}}, "no_presence")
        source = await self.add_room("Source", {"presence": [MOTION]})
        own = self.entity(source, "binary_sensor", "occupancy")
        for label, night in (("Missing end", {"bedtime": "22:00"}),
                             ("Same time", {"bedtime": "22:00", "night_end": "22:00:00"})):
            await self.add_room(label, {"presence": [MOTION], "night": night}, "invalid_bedtime")
        for label, row, reason in (
            ("Missing source", {}, "invalid_plan"),
            ("Never", {"fallback": "07:00", "days": []}, "invalid_plan"),
            ("Late", {"fallback": "12:30"}, "invalid_wake_window"),
            ("Reversed", {"calendar": "calendar.work", "latest": "03:30"}, "invalid_wake_window"),
            ("Own signal", {"fallback": "07:00", "present": own}, "feedback"),
            ("Fraction", {"fallback": "07:00", "ready_minutes": 0.5}, "invalid_minutes"),
        ):
            with self.subTest(label=label):
                await self.add_room(label, {"presence": [MOTION], "wake": {"plans": [{"label": label, **row}]}}, reason)
