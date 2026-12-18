"""Plan one wake per local date and reserve each output before operating it."""

import asyncio
from datetime import date, datetime, time, timedelta
from typing import NamedTuple

from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.storage import Store

from .common import Action, local_time, valid
from .const import LIGHTING
from .lighting import light_data, safe_targets
from .wake_policy import calendar_starts, wake_time

# The room ticks every 30 seconds. Never replay missed starts after a restart.
DUE_SECONDS = 60
REFRESH_SECONDS = 15 * 60


class _Occurrence(NamedTuple):
    timestamp: float
    index: int
    day: date


class Wake:
    def __init__(self, room):
        self.room = room
        self.rows = room.cfg.get("plans", ())
        self.watched = {row[key] for row in self.rows for key in ("calendar", "travel_sensor", "present")
                        if row.get(key)}
        self.watched.update(room.cfg[k] for k in ("bedtime_when", "morning_when") if room.cfg.get(k))
        self.calendars = {}
        for i, row in enumerate(self.rows):
            if eid := row.get("calendar"):
                self.calendars.setdefault(eid, {})[i] = row
        self.next_wake = None
        self.attributes = {}
        self._duration = room.cfg.get("ramp_minutes", 15) * 60
        self._started = None
        self._window = None
        self._refresh_at = 0
        self._dirty = set()
        self._sources = {}
        self._reading = self._saving = None
        self._ramp = self._dispatched = None
        self._light_until = 0
        self._level = None
        self._completed = self._skip_light = None

    def start(self):
        if self.rows:
            self._started = self.room.now()
            self.tick()

    async def stop(self):
        self._started = None
        if self._reading:
            self._reading.cancel()
        # Let an atomic save finish before the room flushes the rest of its state.
        tasks = [task for task in (self._reading, self._saving) if task]
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    def manual(self):
        """A manual takeover ends this ramp, even if a hold expires before the alarm."""
        self._light_until = 0
        if self._ramp:
            self._skip_light = self._ramp.day
            self._ramp = None
        if "wake" in self.room.jobs:
            self.room.cancel_write("wake")

    def suppress_lighting(self):
        return self._ramp is not None or self.room.now() < self._light_until

    def changed(self, eid, old, new):
        if self._started is None or eid not in self.watched:
            return
        if eid in self.calendars:
            self._dirty.add(eid)
        elif self._dispatched and ("wake" in self.room.jobs or "alarm" in self.room.jobs):
            # A person can leave while the service handler is still pending.
            if not self._current(self._dispatched):
                self.manual()
                if "alarm" in self.room.jobs:
                    self.room.cancel_write("alarm")
        self.tick()

    def tick(self):
        self._tick(frozenset())

    def _tick(self, fresh):
        room = self.room
        if self._started is None or room.closed:
            return
        now = room.now()
        local = local_time(room.hass, now)
        window = (local.date(), local.tzinfo)
        if window != self._window or now >= self._refresh_at:
            self._dirty.update(self.calendars)
            self._window = window
            self._refresh_at = now + REFRESH_SECONDS
        if self._reading or self._saving:
            return
        if self._dirty:
            self._reading = room.hass.async_create_task(self._refresh(window, fresh), eager_start=False)
            return
        self._evaluate(now, *window, fresh)

    async def _read(self, eid, today, zone):
        hass = self.room.hass
        state = hass.states.get(eid)
        if not valid(state) or state.attributes.get("restored"):
            return "unavailable"
        try:
            async with asyncio.timeout(10):
                response = await hass.services.async_call(
                    "calendar", "get_events",
                    {"entity_id": eid, "start_date_time": datetime.combine(today, time.min, zone),
                     "end_date_time": datetime.combine(today + timedelta(days=2), time.min, zone)},
                    blocking=True, return_response=True,
                )
        except Exception:
            # Third-party calendar errors can include private event data.
            return "unavailable"
        try:
            return calendar_starts(response, eid, self.calendars[eid], today, zone)
        except (KeyError, TypeError, ValueError, AttributeError, OverflowError):
            return "malformed"

    async def _fetch(self, window):
        fetching, self._dirty = self._dirty, set()
        results = await asyncio.gather(*(self._read(eid, *window) for eid in fetching))
        if self._window == window:
            self._sources.update(zip(fetching, results, strict=True))
        return fetching

    async def _refresh(self, window, fresh):
        try:
            fetched = await self._fetch(window)
        finally:
            self._reading = None
        # A poll can itself change a calendar. Coalesce invalidations until the
        # next tick instead of driving an unbounded service-call loop.
        if not self._dirty:
            self._tick(fresh | fetched)

    def _pick(self, day, zone, now, details=None):
        room = self.room
        stay = room.awareness.eligible(day)
        earliest = None
        for i, row in enumerate(self.rows):
            if eid := row.get("calendar"):
                calendar = self._sources[eid]
                sources = ([(calendar, None)] if isinstance(calendar, str)
                           else calendar.get((i, day), [("no_events", None)]))
            else:
                sources = [("fixed", None)]
            for source in sources:
                status, at = wake_time(room.hass, row, day, zone, stay, source)
                if at is None or (self._started <= at.timestamp() and now < at.timestamp() + DUE_SECONDS):
                    break
                status, at = "missed", None
            if details is not None:
                details.append({"label": row["label"], "date": day.isoformat(), "status": status,
                                "wake_at": at.isoformat() if at else None,
                                "fallback": at is not None and source[1] is None})
            if at and (earliest is None or at.timestamp() < earliest.timestamp):
                earliest = _Occurrence(at.timestamp(), i, day)
        return earliest

    def _current(self, slot):
        now = self.room.now()
        local = local_time(self.room.hass, now)
        return (self._window == (local.date(), local.tzinfo) and not self._dirty
                and self._pick(slot.day, local.tzinfo, now) == slot)

    def _ramp_start(self, slot):
        start = slot.timestamp - self._duration
        if self.room.cfg.get("morning_when"):
            # Tomorrow's stay is a forecast. Its morning gate becomes authoritative
            # only when that date starts, even for a ramp spanning midnight.
            midnight = datetime.combine(slot.day, time.min, self._window[1])
            start = max(start, midnight.timestamp())
        return start

    def _due(self, start, now):
        return self._started <= start <= now < start + DUE_SECONDS

    def _evaluate(self, now, today, zone, fresh):
        room = self.room
        ledger = room.saved.get("wake_ledger", {})
        details = []
        slot = None
        for day in (today, today + timedelta(days=1)):
            candidate = self._pick(day, zone, now, details)
            if (not slot and candidate and day != self._completed
                    and day.isoformat() > ledger.get("alarm", "")):
                slot = candidate
        self.next_wake = local_time(room.hass, slot.timestamp) if slot else None
        start = self._ramp_start(slot) if slot else None
        attrs = {"plans": details, "selected": self.rows[slot.index]["label"] if slot else None,
                 "ramp_start": local_time(room.hass, start).isoformat() if slot and room.bulbs else None}
        if attrs != self.attributes:
            self.attributes = attrs
            room.update()
        if self._ramp and (self._ramp != slot or now < start):
            self.manual()
        if not slot:
            return
        day = slot.day.isoformat()
        due = self._due(slot.timestamp, now)
        start_due = ("wake" in room.scopes and self._due(start, now) and slot.day != self._skip_light
                     and day > ledger.get("wake", ""))
        # The calendar entity can still show the same unrelated next event after
        # a cancellation. Refresh each winner once in this evaluation, even on
        # fallback, and rank again before reserving anything.
        eid = self.rows[slot.index].get("calendar")
        if (start_due or due) and eid and eid not in fresh:
            self._dirty.add(eid)
            self._tick(fresh)
            return
        claims = []
        if self._ramp:
            self._step(slot, now)
        elif start_due:
            self._skip_light = slot.day
            if action := self._light(slot, now, first=True):
                if room.active.get("wake"):
                    self._ramp, self._level = slot, None
                    claims.append("wake")
                else:
                    room.submit("wake", action, "wake_ramp")
        if due:
            self._completed = slot.day
            if "alarm" in room.scopes and not room.held("alarm"):
                if room.active.get("alarm"):
                    claims.append("alarm")
                else:
                    room.submit("alarm", self._alarm(slot), "wake_time")
        if claims:
            previous = {scope: ledger.get(scope) for scope in claims}
            room.saved.setdefault("wake_ledger", {}).update(dict.fromkeys(claims, day))
            self._saving = room.hass.async_create_task(self._reserve(slot, previous), eager_start=False)

    async def _reserve(self, slot, claims):
        room = self.room
        try:
            await room.store.async_save(room.saved)
            # Core logs some disk errors instead of raising. A separate reader
            # cannot see a pending delay-save on the room's Store instance.
            reader = Store(room.hass, room.store.version, room.store.key, read_only=True)
            saved = await reader.async_load()
            if not saved or any(saved.get("wake_ledger", {}).get(k) != slot.day.isoformat() for k in claims):
                raise HomeAssistantError("Could not persist wake reservation")
            if self._dirty and self._started is not None and not room.closed:
                await self._fetch(self._window)
            if self._started is None or room.closed or not self._current(slot):
                # No call has been submitted. Release only these reservations,
                # keeping any previous date and any intervening manual takeover.
                for scope, previous in claims.items():
                    if previous is None:
                        room.saved["wake_ledger"].pop(scope)
                    else:
                        room.saved["wake_ledger"][scope] = previous
                if "wake" in claims and self._ramp == slot:
                    self._ramp = self._skip_light = None
                if "alarm" in claims:
                    self._completed = None
                await room.store.async_save(room.saved)
                return
        except (HomeAssistantError, OSError):
            for scope in claims:
                room.report(scope, "blocked", reason="wake_storage")
            if "wake" in claims:
                self.manual()
            return
        finally:
            self._saving = None
        now = room.now()
        if "wake" in claims and self._ramp:
            if self._due(self._ramp_start(slot), now):
                self._step(slot, now)
            else:
                self.manual()
        if "alarm" in claims and self._due(slot.timestamp, now) and room.active.get("alarm"):
            if room.submit("alarm", self._alarm(slot), "wake_time"):
                self._awoke(slot)

    def _awoke(self, slot):
        if self._dispatched != slot:
            self._dispatched = slot
            self.room.awareness.awoke(slot.day)

    def _alarm(self, slot):
        room = self.room
        variables = {"area_id": room.area, "wake_at": local_time(room.hass, slot.timestamp).isoformat()}
        return Action("script.turn_on", (room.cfg["alarm_script"],), {"variables": variables})

    def _light(self, slot, now, *, first):
        room = self.room
        if room.held("wake"):
            return None
        reason = safe_targets(room.hass, room.cfg, room.bulbs)
        if room.held(LIGHTING) or LIGHTING in room.jobs:
            reason = "lighting_busy"
        elif not all(room.hass.states.is_state(eid, "off" if first else "on") for eid in room.bulbs):
            reason = reason or ("already_on" if first else "light_off")
        if reason:
            room.report("wake", "blocked", reason=reason)
            return None
        duration = slot.timestamp - self._ramp_start(slot)
        progress = 1 - max(0, slot.timestamp - now) / duration if duration else 1
        brightness = 1 + int((room.cfg.get("wake_brightness", 50) - 1) * progress)
        data = light_data(room.hass, room.bulbs, brightness, room.cfg["night_kelvin"])
        return Action("light.turn_on", room.bulbs, data)

    def _step(self, slot, now):
        room = self.room
        if not room.active.get("wake"):
            self.manual()
            return
        if "wake" in room.jobs:
            return
        action = self._light(slot, now, first=self._level is None)
        if not action:
            self.manual()
            return
        if action.data["brightness_pct"] != self._level:
            if not room.submit("wake", action, "wake_ramp"):
                self.manual()
                return
            self._level = action.data["brightness_pct"]
            # Allow for feedback from the final turn-on before a vacant room
            # can turn the light back off.
            self._light_until = slot.timestamp + room.cfg["vacancy"]
            self._awoke(slot)
        if now >= slot.timestamp:
            self._ramp = None
