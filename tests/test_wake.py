"""Exercise room wake routines through Core with synthetic calendars and devices."""

import asyncio
from datetime import date, datetime, timedelta
import json
import logging
from unittest.mock import patch

from homeassistant.components.calendar import CalendarEntity, CalendarEvent
from homeassistant.components.calendar.const import DATA_COMPONENT
from homeassistant.components.calendar.services import async_setup_services
from homeassistant.components.script.services import SCRIPT_TURN_ONOFF_SCHEMA
from homeassistant.core import SupportsResponse, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_component import EntityComponent

from harness import CoreCase
from test_entry import BUTTON, LIGHT, MODES, MOTION

MONDAY = date(2026, 1, 5)
SCRIPT = "script.morning_chime"
GUEST = "person.visitor"
FIXED = {"label": "Routine", "fallback": "06:30:00"}


def at(wall):
    return datetime.fromisoformat(f"{MONDAY}T{wall}+00:00")


class Calendar(CalendarEntity):
    _attr_should_poll = False
    event = None

    def __init__(self, name, events):
        self._attr_name = name
        self.events = events
        self.queries = []

    async def async_get_events(self, hass, start_date, end_date):
        self.queries.append((start_date, end_date))
        if self.events is None:
            raise HomeAssistantError("Calendar provider offline")
        return self.events


class TestWake(CoreCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.now = at("06:00").timestamp()
        self.enterContext(patch("custom_components.home_aware.room.time", lambda: self.now))
        self.set(MOTION, "off")
        self.set(SCRIPT, "off")
        self.set(LIGHT, "off", MODES)
        self.set(GUEST, "home")

        @callback
        def alarm(call):
            self.calls.append(call)

        self.hass.services.async_register("script", "turn_on", alarm, schema=SCRIPT_TURN_ONOFF_SCHEMA)
        self.record("light", ["turn_on", "turn_off"])

    async def calendars(self, *providers):
        # Real Core entity service, schema and per-entity response wrapping.
        component = self.hass.data[DATA_COMPONENT] = EntityComponent(logging.getLogger(__name__), "calendar", self.hass)
        component.register_shutdown()
        async_setup_services(self.hass)
        await component.async_add_entities(providers)

    async def room(self, *plans, minutes=0, **opts):
        wake = {"plans": list(plans), "ramp_minutes": minutes, "wake_brightness": 61, "alarm_script": SCRIPT}
        return await self.add_room("Study", {"presence": [MOTION], "wake": wake, **opts})

    async def tick(self, room, wall):
        self.now = at(wall).timestamp()
        room.tick(None)
        await self.settle()

    async def test_calendar_school_days_meeting_and_dynamic_travel(self):
        school = Calendar("Term", [CalendarEvent(MONDAY, MONDAY + timedelta(days=2), "School day")])
        meetings = Calendar("Work", [
            CalendarEvent(at("06:20"), at("07:15"), "Unrelated"),
            CalendarEvent(at("09:00"), at("10:00"), "Team review"),
            CalendarEvent(at("07:45"), at("08:00"), "TEAM briefing", location="Private address"),
        ])
        await self.calendars(school, meetings)
        self.set("sensor.drive", "30", {"unit_of_measurement": "min"})
        room = await self.room(
            {"label": "School", "calendar": school.entity_id, "match": "school", "all_day_start": "08:00",
             "ready_minutes": 45, "travel_minutes": 15, "days": ["mon"]},
            {"label": "Meeting", "calendar": meetings.entity_id, "match": "team", "present": GUEST,
             "ready_minutes": 30, "travel_sensor": "sensor.drive"},
            {"label": "Other", "calendar": meetings.entity_id, "match": "Absent topic"},
            lights=[LIGHT], minutes=15,
        )
        self.assertEqual(room.wake.next_wake, at("06:45"))
        sensor = self.hass.states.get(self.entity(room, "sensor", "next_wake"))
        self.assertEqual(datetime.fromisoformat(sensor.state), at("06:45"))
        attrs = room.wake.attributes
        self.assertEqual(attrs["selected"], "Meeting")
        self.assertEqual(attrs["ramp_start"], at("06:30").isoformat())
        self.assertEqual([p["status"] for p in attrs["plans"]],
                         ["all_day", "event", "no_events", "off_day", "no_events", "no_events"])
        self.assertNotIn("briefing", json.dumps(attrs))
        self.assertNotIn("Private address", json.dumps(attrs))
        self.set("sensor.drive", "10", {"unit_of_measurement": "min"})
        await self.settle()
        self.assertEqual(room.wake.next_wake, at("07:00"))
        self.set("sensor.drive", "unavailable")
        await self.settle()
        self.assertEqual(room.wake.attributes["plans"][1]["status"], "travel_unavailable")
        self.assertEqual(meetings.queries, [(at("00:00"), at("00:00") + timedelta(days=2))])
        await self.tick(room, "06:15")
        self.assertEqual(len(meetings.queries), 2)
        meetings.events = [CalendarEvent(at("07:00"), at("08:00"), "Team")]
        self.set(meetings.entity_id, "on")
        self.set("sensor.drive", "5", {"unit_of_measurement": "min"})
        await self.settle()
        self.assertEqual(room.wake.next_wake, at("06:25"))
        self.assertEqual(len(school.queries), 2)
        self.assertFalse(self.calls)

    async def test_missing_empty_and_provider_error_need_a_literal_fallback(self):
        empty, failed = Calendar("Empty", []), Calendar("Offline", None)
        await self.calendars(empty, failed)
        room = await self.room(
            {"label": "No fallback", "calendar": failed.entity_id},
            {"label": "Free day", "calendar": empty.entity_id, "fallback": "07:30", "ready_minutes": 95},
            {"label": "No feed", "calendar": "calendar.missing", "fallback": "07:15", "travel_minutes": 20},
        )
        self.assertEqual([p["status"] for p in room.wake.attributes["plans"][:3]],
                         ["unavailable", "no_events", "unavailable"])
        self.assertIsNone(room.wake.attributes["plans"][0]["wake_at"])
        self.assertEqual(room.wake.next_wake, at("07:15"))
        await self.enable(room, "alarm")
        await self.tick(room, "07:15")
        self.assertEqual([c.data["variables"] for c in self.calls],
                         [{"area_id": room.area, "wake_at": at("07:15").isoformat()}])

    async def test_malformed_response_and_untimed_event_do_not_invent_wakes(self):
        @callback
        def query(call):
            eid = call.data["entity_id"]
            if eid == "calendar.bad":
                return {eid: {"events": [{"summary": "School", "start": "bogus"}]}}
            return {eid: {"events": [{"summary": "School", "start": "2026-01-05", "end": "2026-01-06"}]}}

        self.hass.services.async_register("calendar", "get_events", query, supports_response=SupportsResponse.ONLY)
        self.set("calendar.bad", "off")
        self.set("calendar.term", "off")
        room = await self.room({"label": "Bad", "calendar": "calendar.bad"},
                               {"label": "School", "calendar": "calendar.term"})
        self.assertIsNone(room.wake.next_wake)
        self.assertEqual([p["status"] for p in room.wake.attributes["plans"][:2]], ["malformed", "untimed"])
        await self.enable(room, "alarm")
        await self.tick(room, "07:00")
        self.assertFalse(self.calls)

    async def test_preview_does_not_end_bedtime_or_consume_a_wake(self):
        room = await self.room(FIXED, lights=[LIGHT], night={"bedtime": "21:00", "night_end": "08:00"})
        await self.tick(room, "06:30")
        self.assertEqual(room.decisions["wake"][0], "would_turn_on")
        self.assertEqual(room.decisions["alarm"][0], "would_turn_on")
        self.assertTrue(room.awareness.night())
        self.assertFalse(room.wake.suppress_lighting())
        self.assertFalse(room.saved.get("wake_ledger"))
        self.assertFalse(self.calls)

    async def test_instant_wake_and_alarm_once_even_after_reload_and_replan(self):
        room = await self.room({**FIXED, "present": GUEST}, {"label": "Later", "fallback": "07:00"},
                               lights=[LIGHT], night={"bedtime": "21:00", "night_end": "08:00"})
        await self.enable(room, "wake")
        await self.enable(room, "alarm")
        await self.tick(room, "06:30")
        self.assertEqual([c.domain for c in self.calls], ["light", "script"])
        self.assertEqual(self.calls[0].data["brightness_pct"], 61)
        self.assertEqual(self.calls[1].data["entity_id"], [SCRIPT])
        self.assertFalse(room.awareness.night())
        self.assertTrue(room.wake.suppress_lighting())
        await self.hass.config_entries.async_reload(room.entry.entry_id)
        await self.settle()
        reloaded = room.entry.runtime_data
        self.assertTrue(reloaded.active["alarm"])
        self.assertTrue(reloaded.active["wake"])
        self.set(GUEST, "not_home")
        await self.tick(reloaded, "07:00")
        self.assertEqual([c.domain for c in self.calls], ["light", "script"])
        self.assertEqual(reloaded.wake.next_wake, at("07:00") + timedelta(days=1))

    async def test_manual_off_ends_ramp_but_keeps_alarm(self):
        room = await self.room(FIXED, minutes=2, lights=[LIGHT])
        await self.enable(room, "wake")
        await self.enable(room, "alarm")
        await self.tick(room, "06:28")
        self.assertTrue(room.wake.suppress_lighting())
        self.set(LIGHT, "on", {**MODES, "brightness": 3, "color_temp_kelvin": 2200})
        await self.settle()
        await self.tick(room, "06:29")
        self.assertEqual([c.data["brightness_pct"] for c in self.calls], [1, 31])
        self.set(LIGHT, "off", MODES)
        await self.settle()
        self.assertTrue(room.held("lighting"))
        self.assertFalse(room.wake.suppress_lighting())
        room.resume()
        await self.tick(room, "06:29:30")
        await self.tick(room, "06:30")
        self.assertEqual([c.domain for c in self.calls], ["light", "light", "script"])

    async def test_final_light_feedback_does_not_trigger_immediate_vacancy_off(self):
        room = await self.room(FIXED, minutes=1, lights=[LIGHT], vacancy=120)
        await self.enable(room, "lighting")
        await self.enable(room, "wake")
        await self.tick(room, "06:29")
        self.set(LIGHT, "on", {**MODES, "brightness": 3, "color_temp_kelvin": 2200})
        await self.settle()
        await self.tick(room, "06:30")
        self.set(LIGHT, "on", {**MODES, "brightness": 156, "color_temp_kelvin": 2200})
        await self.settle()
        self.assertEqual([c.service for c in self.calls], ["turn_on", "turn_on"])
        self.assertEqual(self.calls[1].data["brightness_pct"], 61)
        self.assertEqual(self.calls[1].data["color_temp_kelvin"], 2200)
        self.assertTrue(room.wake.suppress_lighting())
        await self.tick(room, "06:32")
        self.assertFalse(room.wake.suppress_lighting())

    async def test_button_during_reservation_cancels_only_lights(self):
        self.set(BUTTON, "unknown")
        room = await self.room(FIXED, lights=[LIGHT], buttons=[BUTTON])
        await self.enable(room, "wake")
        await self.enable(room, "alarm")
        self.now = at("06:30").timestamp()
        room.tick(None)
        self.set(BUTTON, at("06:30").isoformat(), {"event_type": "initial_press"})
        await self.settle()
        self.assertTrue(room.held("lighting"))
        self.assertFalse(room.wake.suppress_lighting())
        self.assertEqual([c.domain for c in self.calls], ["script"])

    async def test_no_alarm_catchup_after_reload(self):
        room = await self.room(FIXED)
        await self.enable(room, "alarm")
        self.now = at("06:30:10").timestamp()
        await self.hass.config_entries.async_reload(room.entry.entry_id)
        await self.settle()
        reloaded = room.entry.runtime_data
        await self.tick(reloaded, "06:30:30")
        self.assertEqual(reloaded.wake.next_wake, at("06:30") + timedelta(days=1))
        self.assertFalse(self.calls)

    async def test_no_light_catchup_after_missed_start(self):
        self.now = at("06:28:15").timestamp()
        room = await self.room(FIXED, minutes=2, lights=[LIGHT])
        await self.enable(room, "wake")
        await self.enable(room, "alarm")
        await self.tick(room, "06:28:30")
        await self.tick(room, "06:30:10")
        self.assertEqual([c.domain for c in self.calls], ["script"])

    async def test_presence_loss_during_save_prevents_both_calls(self):
        stay = "input_boolean.overnight"
        self.set(stay, "on")
        room = await self.room({**FIXED, "present": GUEST}, lights=[LIGHT], night={"morning_when": stay})
        await self.enable(room, "wake")
        await self.enable(room, "alarm")
        self.set(GUEST, "not_home")
        await self.settle()
        self.assertIsNone(room.wake.next_wake)
        self.set(GUEST, "home", {"restored": True})
        await self.settle()
        self.assertIsNone(room.wake.next_wake)
        self.set(GUEST, "home")
        await self.settle()
        self.assertEqual(room.wake.next_wake, at("06:30"))
        entered, release = asyncio.Event(), asyncio.Event()
        save = room.store.async_save

        async def delayed(data):
            entered.set()
            await release.wait()
            await save(data)

        with patch.object(room.store, "async_save", delayed):
            self.now = at("06:30").timestamp()
            room.tick(None)
            try:
                await asyncio.wait_for(entered.wait(), 2)
                self.assertFalse(self.calls)
                self.set(stay, "unavailable")
            finally:
                release.set()
            await self.settle()
        self.assertFalse(self.calls)
        self.assertFalse(room.wake.suppress_lighting())

    async def test_cancelled_appointment_without_entity_change_blocks_due_ramp_and_alarm(self):
        other = CalendarEvent(at("07:00"), at("07:30"), "Unrelated")
        calendar = Calendar("Office", [other, CalendarEvent(at("08:00"), at("09:00"), "Review")])
        await self.calendars(calendar)
        room = await self.room({"label": "Work", "calendar": calendar.entity_id, "match": "Review",
                                "ready_minutes": 90}, lights=[LIGHT], minutes=2)
        await self.enable(room, "alarm")
        await self.enable(room, "wake")
        await self.tick(room, "06:20")
        self.assertEqual(room.wake.next_wake, at("06:30"))
        calendar.events = [other]
        await self.tick(room, "06:28")
        self.assertEqual(len(calendar.queries), 3)
        self.assertIsNone(room.wake.next_wake)
        await self.tick(room, "06:30")
        self.assertFalse(self.calls)
        self.assertFalse(room.saved.get("wake_ledger"))

    async def test_alarm_refresh_after_ramp_and_bounded_fallback_on_failure(self):
        calendar = Calendar("Meetings", [CalendarEvent(at("08:00"), at("09:00"), "Review")])
        await self.calendars(calendar)
        room = await self.room({"label": "Work", "calendar": calendar.entity_id, "ready_minutes": 90,
                                "fallback": "06:35"}, minutes=2, lights=[LIGHT])
        await self.enable(room, "wake")
        await self.enable(room, "alarm")
        await self.tick(room, "06:20")
        await self.tick(room, "06:28")
        self.assertEqual([c.domain for c in self.calls], ["light"])
        calendar.events = None
        await self.tick(room, "06:30")
        self.assertEqual([c.domain for c in self.calls], ["light"])
        self.assertEqual(room.wake.next_wake, at("06:35"))
        await self.tick(room, "06:35")
        self.assertEqual(len(calendar.queries), 5)
        self.assertEqual([c.domain for c in self.calls], ["light", "script"])
        self.assertEqual(self.calls[-1].data["variables"]["wake_at"], at("06:35").isoformat())

    async def test_unrelated_calendar_change_during_reservation_keeps_alarm(self):
        calendar = Calendar("Later", [])
        await self.calendars(calendar)
        room = await self.room(FIXED, {"label": "Weekend", "calendar": calendar.entity_id, "days": ["sat"]})
        await self.enable(room, "alarm")
        await self.tick(room, "06:20")
        save = room.store.async_save

        async def invalidate(data):
            self.set(calendar.entity_id, "on")
            await save(data)

        with patch.object(room.store, "async_save", invalidate):
            await self.tick(room, "06:30")
        await self.tick(room, "06:30:30")
        self.assertEqual([c.domain for c in self.calls], ["script"])
        self.assertEqual(len(calendar.queries), 3)

    async def test_calendar_change_during_save_releases_unsent_reservation_across_reload(self):
        calendar = Calendar("Work", [CalendarEvent(at("07:00"), at("08:00"), "Review")])
        await self.calendars(calendar)
        room = await self.room({"label": "Work", "calendar": calendar.entity_id, "ready_minutes": 30})
        await self.enable(room, "alarm")
        save = room.store.async_save

        async def move(data):
            calendar.events = [CalendarEvent(at("08:00"), at("09:00"), "Review")]
            self.set(calendar.entity_id, "on")
            await save(data)

        with patch.object(room.store, "async_save", move):
            await self.tick(room, "06:30")
        self.assertFalse(self.calls)
        await self.hass.config_entries.async_reload(room.entry.entry_id)
        await self.settle()
        reloaded = room.entry.runtime_data
        self.assertEqual(reloaded.wake.next_wake, at("07:30"))
        await self.tick(reloaded, "07:30")
        self.assertEqual([c.domain for c in self.calls], ["script"])

    async def test_restart_ranks_remaining_rows_and_later_events_in_the_same_row(self):
        self.now = at("06:40").timestamp()
        calendar = Calendar("Work", [CalendarEvent(at("07:00"), at("08:00"), "Early"),
                                     CalendarEvent(at("07:40"), at("08:00"), "Later")])
        await self.calendars(calendar)
        room = await self.room(FIXED, {"label": "Second", "fallback": "07:00", "present": GUEST},
                               {"label": "Work", "calendar": calendar.entity_id, "ready_minutes": 30})
        self.assertEqual(room.wake.next_wake, at("07:00"))
        await self.enable(room, "alarm")
        self.set(GUEST, "not_home")
        await self.settle()
        self.assertEqual(room.wake.next_wake, at("07:10"))
        await self.tick(room, "07:10")
        self.assertEqual([c.data["variables"]["wake_at"] for c in self.calls], [at("07:10").isoformat()])

    async def test_morning_gate_blocks_pre_midnight_ramp(self):
        self.now = (at("23:40") - timedelta(days=1)).timestamp()
        tonight, morning = "input_boolean.tonight", "input_boolean.stayed"
        self.set(tonight, "on")
        self.set(morning, "off")
        room = await self.room({"label": "Shift", "fallback": "00:15", "earliest": "00:00", "days": ["mon"]},
                               minutes=30, lights=[LIGHT], night={"bedtime_when": tonight, "morning_when": morning})
        await self.enable(room, "wake")
        await self.enable(room, "alarm")
        self.assertEqual(room.wake.next_wake, at("00:15"))
        self.assertEqual(room.wake.attributes["ramp_start"], at("00:00").isoformat())
        self.now = (at("23:45") - timedelta(days=1)).timestamp()
        room.tick(None)
        await self.settle()
        await self.tick(room, "00:00")
        self.assertFalse(self.calls)
        self.assertIsNone(room.wake.next_wake)
        self.set(morning, "on")
        await self.settle()
        self.assertEqual([c.data["brightness_pct"] for c in self.calls], [1])
        self.set(morning, "off")
        await self.settle()
        await self.tick(room, "00:15")
        self.assertEqual([c.domain for c in self.calls], ["light"])

    async def test_reservation_must_reach_storage(self):
        room = await self.room(FIXED)
        await self.enable(room, "alarm")
        room.store.make_read_only()
        await self.tick(room, "06:30")
        self.assertFalse(self.calls)
        self.assertEqual(room.decisions["alarm"], ("blocked", {"reason": "wake_storage"}))

    async def test_protected_relay_and_changed_group_block_wake(self):
        group, feed = "light.cluster", "light.feed"
        self.set(group, "off", {"entity_id": [LIGHT]})
        self.set(feed, "on", {"supported_color_modes": {"onoff"}})
        room = await self.room(FIXED, minutes=2, lights=[group], protected=[feed])
        await self.enable(room, "wake")
        await self.tick(room, "06:28")
        self.set(LIGHT, "on", {**MODES, "brightness": 3, "color_temp_kelvin": 2200})
        await self.settle()
        self.set(group, "on", {"entity_id": [LIGHT, feed]})
        await self.tick(room, "06:29")
        self.assertEqual(room.decisions["wake"][1]["reason"], "protected_light")
        self.assertFalse(room.wake.suppress_lighting())
        self.assertEqual([c.data["entity_id"] for c in self.calls], [[LIGHT]])
