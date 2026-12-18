"""Wake planning uses local dates but measures preparation in elapsed time."""

from datetime import date, datetime
import unittest
from zoneinfo import ZoneInfo

from custom_components.home_aware.wake_policy import calendar_starts, wake_time

ZONE = ZoneInfo("America/New_York")


class TestWakePolicy(unittest.TestCase):
    def test_spring_preparation_skips_the_gap_and_invalid_fallback_stays_off(self):
        day = date(2026, 3, 8)
        event = datetime(2026, 3, 8, 3, 30, tzinfo=ZONE)
        row = {"earliest": "00:00", "ready_minutes": 60, "fallback": "02:30"}
        _, wake = wake_time(None, row, day, ZONE, True, ("event", event))
        self.assertEqual(wake.isoformat(), "2026-03-08T01:30:00-05:00")
        self.assertEqual(wake_time(None, row, day, ZONE, True, ("no_events", None)), ("clock_gap", None))

    def test_repeated_fallback_uses_first_occurrence_only(self):
        row = {"fallback": "01:30", "earliest": "00:00"}
        _, wake = wake_time(None, row, date(2026, 11, 1), ZONE, True, ("fixed", None))
        self.assertEqual(wake.isoformat(), "2026-11-01T01:30:00-04:00")

    def test_local_day_filter_clamps_early_and_late_without_waking_after_event(self):
        day = date(2026, 1, 5)
        row = {"earliest": "06:00", "latest": "08:00", "ready_minutes": 45, "fallback": "06:45"}
        events = [{"summary": "Appointment", "start": f"2026-01-05T{start}:00+00:00",
                   "end": "2026-01-05T18:00:00+00:00"} for start in ("04:30", "10:30", "11:30", "17:00")]
        response = {"calendar.work": {"events": events}}
        source = calendar_starts(response, "calendar.work", {0: row}, day, ZONE)[0, day][0]
        self.assertEqual(source[1].isoformat(), "2026-01-05T06:30:00-05:00")
        _, wake = wake_time(None, row, day, ZONE, True, source)
        self.assertEqual(wake.isoformat(), "2026-01-05T06:00:00-05:00")
        late = ("event", datetime(2026, 1, 5, 13, 15, tzinfo=ZONE))
        self.assertEqual(wake_time(None, row, day, ZONE, True, late)[1].hour, 8)
        self.assertEqual(wake_time(None, row, day, ZONE, True, ("too_early", None)), ("too_early", None))
