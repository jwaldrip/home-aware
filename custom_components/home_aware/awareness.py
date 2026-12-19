"""Combine room signals without issuing commands or scheduling timers."""

from datetime import date, datetime, time, timedelta

from .common import local_clock, local_time, valid

_DAY = timedelta(days=1)


def _pulse(eid, old, new, now):
    if not old or not valid(new) or old.attributes.get("restored") or new.attributes.get("restored"):
        return False
    if eid.startswith("binary_sensor."):
        return old.state == "off" and new.state == "on"
    if old.state == new.state or not new.attributes.get("event_type"):
        return False
    # A new event entity is unknown until its first press. Recovery can also
    # publish a timestamp, so accept that first press only if it just happened.
    if old.state == "unknown":
        try:
            stamp = datetime.fromisoformat(new.state)
        except ValueError:
            return False
        return stamp.tzinfo is not None and abs(now - stamp.timestamp()) < 5
    return valid(old)


class Awareness:
    def __init__(self, room):
        self.room = room
        cfg = room.cfg
        self._pulse_until = 0
        self._sustain_until = 0
        self._start = time.fromisoformat(cfg["bedtime"]) if cfg.get("bedtime") else None
        self._end = time.fromisoformat(cfg["night_end"]) if cfg.get("night_end") else None
        self.watched = set(cfg.get("pulse", ())) | set(cfg.get("sustain", ()))
        self.watched.update(cfg[k] for k in ("bedtime_when", "morning_when", "sleep_source") if cfg.get(k))
        self._sources = set(cfg.get("sleep", ()))
        if source := cfg.get("sleep_source"):
            self._sources.add(source)
        self.tick()

    def _local(self):
        return local_time(self.room.hass, self.room.now())

    def _activity(self):
        self._sustain_until = self.room.now() + self.room.cfg.get("activity_limit", 120) * 60

    def changed(self, eid, old, new):
        cfg = self.room.cfg
        if eid in cfg.get("pulse", ()) and _pulse(eid, old, new, self.room.now()):
            # Long enough to plan the entry. Room owns the vacancy delay.
            self._pulse_until = self.room.now() + 1
            self._activity()
        if eid in cfg.get("presence", ()) and ((old and old.state == "on") or (new and new.state == "on")):
            self._activity()
        if eid == cfg.get("bedtime_when"):
            self._remember_stay()
        if eid in self._sources or eid in (cfg.get("bedtime_when"), cfg.get("morning_when")):
            self._remember_sleep(eid, new)

    def tick(self):
        if self.room.cfg.get("sustain") and self.room.signal("presence") is True:
            self._activity()
        if self.room.cfg.get("bedtime_when"):
            self._remember_stay()
        self._remember_sleep()

    def presence(self) -> bool | None:
        physical = self.room.signal("presence")
        now = self.room.now()
        if physical is True or now < self._pulse_until:
            return True
        if (self.room.occupied is True and now < self._sustain_until
                and self.room.signal("sustain") is True):
            return True
        return physical

    def _gate(self, key):
        if not (eid := self.room.cfg.get(key)):
            return True
        state = self.room.hass.states.get(eid)
        if not valid(state) or state.state not in ("on", "off") or state.attributes.get("restored"):
            return None
        return state.state == "on"

    def _remember_stay(self):
        """Keep tonight's last observed decision separate from yesterday's."""
        now = self._local()
        if self._start and now.time() < self._start:
            return
        stays = self.room.saved.setdefault("night", {}).setdefault("stays", {})
        today = now.date().isoformat()
        gate = self._gate("bedtime_when")
        if today in stays and stays[today] is gate:
            return
        stays[today] = gate
        yesterday = (now.date() - _DAY).isoformat()
        for day in tuple(stays):
            if day not in (today, yesterday):
                del stays[day]
        self.room.save()

    def eligible(self, day: date) -> bool | None:
        """Today's wake uses last night's stay; tomorrow's preview uses tonight's."""
        cfg = self.room.cfg
        if not (cfg.get("bedtime_when") or cfg.get("morning_when")):
            return True
        today = self._local().date()
        if day == today + _DAY:
            return self._gate("bedtime_when") if cfg.get("bedtime_when") else None
        if day != today:
            return None
        return self._morning(day)

    def _morning(self, day):
        if self.room.cfg.get("morning_when"):
            return self._gate("morning_when")
        if not self.room.cfg.get("bedtime_when"):
            return True
        return self.room.saved.get("night", {}).get("stays", {}).get((day - _DAY).isoformat())

    def _stay(self, now):
        if self._start and self._start > self._end and now.time() < self._end:
            return self._morning(now.date())
        return self._gate("bedtime_when")

    def _night_end(self, now):
        """Date of the active window's end, including the evening before it."""
        if not self._start:
            return None
        clock = now.time()
        if self._start > self._end and clock >= self._start:
            return now.date() + _DAY
        if clock < self._end and (self._start > self._end or clock >= self._start):
            return now.date()
        return None

    def before_bedtime(self, minutes) -> bool:
        """Use the next local bedtime, including a lead that begins before midnight."""
        if not self._start or self._gate("bedtime_when") is not True:
            return False
        now = self._local()
        day = now.date() if now.time() < self._start else now.date() + _DAY
        start = local_clock(day, self.room.cfg["bedtime"], now.tzinfo)
        return start is not None and 0 < start.timestamp() - now.timestamp() <= minutes * 60

    def sleep_window(self):
        """Identify a scheduled night across midnight or an unscheduled sleep signal."""
        end = self._night_end(self._local())
        return end.isoformat() if end else "signal"

    def night(self) -> bool:
        if not self._start:
            return False
        now = self._local()
        end = self._night_end(now)
        return (end is not None and self.room.saved.get("night", {}).get("awoke") != end.isoformat()
                and self._stay(now) is True)

    def awoke(self, day: date):
        if self._night_end(self._local()) == day and self.room.saved.get("night", {}).get("awoke") != day.isoformat():
            self.room.saved.setdefault("night", {})["awoke"] = day.isoformat()
            self.room.save()

    def _sleep_signal(self, eid, state):
        cfg = self.room.cfg
        if not valid(state) or state.attributes.get("restored"):
            return None
        if eid != cfg.get("sleep_source"):
            return state.state == "on" if state.state in ("on", "off") else None
        if state.state in ("off", "idle", "paused", "standby"):
            return False
        favorite = state.attributes.get(cfg.get("sleep_attribute", "current_favorite_name"))
        if state.state not in ("playing", "on") or not isinstance(favorite, str) or not favorite.strip():
            return None
        return favorite.strip().casefold() == cfg.get("sleep_value", "Hush").strip().casefold()

    def _remember_sleep(self, changed=None, new=None):
        """Retain each confirmed source until it reports clear, even across restart."""
        cfg = self.room.cfg
        if not (self._sources and self._start and (cfg.get("bedtime_when") or cfg.get("morning_when"))):
            return
        now = self._local()
        admit = self._night_end(now) is not None and self._stay(now) is True
        prior = self.room.saved.get("night", {}).get("sleeping", ())
        if not admit and not prior:
            return
        active = []
        for eid in self._sources:
            # Use the event itself so an off/on pair in one loop breaks continuity.
            state = new if eid == changed else self.room.hass.states.get(eid)
            signal = self._sleep_signal(eid, state)
            if signal is not False and (eid in prior or (admit and signal is True)):
                active.append(eid)
        if len(active) != len(prior) or any(eid not in prior for eid in active):
            self.room.saved.setdefault("night", {})["sleeping"] = active
            self.room.save()

    def sleeping(self) -> bool | None:
        """The clock can end a dim profile, but cannot clear a sleeping person."""
        cfg = self.room.cfg
        if (cfg.get("bedtime_when") or cfg.get("morning_when")) and (stay := self._stay(self._local())) is not True:
            for eid in self.room.saved.get("night", {}).get("sleeping", ()):
                signal = self._sleep_signal(eid, self.room.hass.states.get(eid))
                if signal is True:
                    return True
                if signal is None:
                    stay = None
            return stay
        # Restored bed reports are no more current than restored sound reports.
        asleep = False
        for eid in self._sources:
            signal = self._sleep_signal(eid, self.room.hass.states.get(eid))
            if signal is True:
                return True
            if signal is None:
                asleep = None
        return asleep
