"""Suggest purifier settings from settled user overrides. Never apply them."""

from collections import defaultdict
from datetime import timedelta
from math import ceil, floor
from statistics import median

from homeassistant.components.fan import FanEntityFeature

from .air import plan_purifier, purifier_level
from .common import local_time, value
from .const import AIR_DEFAULTS, SLEEP_SPEEDS

_FEEDBACK = 15
_WINDOW = 600
_SETTLE = 120
_MINIMUM = {"pm_target": 2, "sleep_speed": 1, "sleep_exception": 5}


class AirCorrections:
    def __init__(self, room):
        self.room = room
        self.invalidate()
        self._refresh()

    def invalidate(self):
        """Forget the current command and any unsettled feedback, not past votes."""
        self._command = self._confirmed = self._request = self._pending = None

    def _date(self, at):
        return local_time(self.room.hass, at).date()

    def _level(self, state):
        if (state is None or state.entity_id != self.room.cfg["purifier"]
                or state.attributes.get("preset_mode") is not None):
            return None
        return purifier_level(state)

    def automatic(self, regime, reading, target, exception):
        self.invalidate()
        reading = value(reading)
        if regime in ("awake", "sleep", "sleep_exception") and reading is not None and reading >= 0:
            self._command = (self.room.now(), regime, reading, target, exception)

    def confirmed(self, state):
        if not self._command or self._confirmed:
            return
        now = self.room.now()
        level = self._level(state)
        if level is not None and 0 <= now - self._command[0] <= _FEEDBACK:
            self._confirmed = (now, state, level)

    def called(self, data, context):
        """Room has resolved the target. A call alone never counts as a vote."""
        domain, service, params = data["domain"], data["service"], data["service_data"]
        power = domain in ("fan", "homeassistant") and service in ("turn_off", "turn_on", "toggle")
        speed = domain == "fan" and service in ("set_percentage", "increase_speed", "decrease_speed")
        if (not self._confirmed or not context.user_id or context.parent_id is not None
                or not (power or speed) or params.get("preset_mode") is not None):
            self.invalidate()
            return
        self._request = (self.room.now(), context.id, service, value(params.get("percentage")))

    def _attributed(self, new, before, after, now):
        context = new.context
        if context.parent_id is not None or context.id == self._confirmed[1].context.id:
            return False
        if not self._request:
            return bool(context.user_id)
        at, cid, service, percentage = self._request
        if not 0 <= now - at <= _FEEDBACK:
            return False
        # Some integrations drop the context. Match the requested percentage or
        # power edge; a relative speed change needs the user's context as well.
        if service == "turn_off" or percentage == 0:
            return after == 0
        if percentage is not None:
            actual = value(new.attributes.get("percentage"))
            return after > 0 and actual is not None and abs(actual - percentage) <= 1
        if service == "turn_on":
            return before == 0 and after > 0
        if service == "toggle":
            return (before == 0) != (after == 0)
        return (context.id == cid or bool(context.user_id)) and (
            (service == "increase_speed" and after > before) or (service == "decrease_speed" and after < before))

    def manual(self, old, new):
        if not self._confirmed:
            self.invalidate()
            return
        now = self.room.now()
        at, _, automatic = self._confirmed
        previous = self._pending[1] if self._pending else automatic
        chosen = self._level(new)
        if (chosen is None or self._level(old) != previous or not 0 <= now - at <= _WINDOW
                or not self._attributed(new, previous, chosen, now)):
            self.invalidate()
            return
        self._request = None
        self._pending = (now, chosen) if chosen != automatic else None

    def _vote(self, chosen):
        """Invert the requested band, then check the change on this unit's grid."""
        _, regime, reading, target, exception = self._command
        _, state, before = self._confirmed
        speed = self.room.cfg.get("sleep_speed", AIR_DEFAULTS["sleep_speed"])
        if regime == "awake":
            setting = "pm_target"
            # Release at 80% of target, aim inside low and medium, enter high
            # at twice the target. Binary units start at the first threshold.
            if chosen == 0:
                proposed = ceil(reading / 0.8)
            elif chosen == 3:
                variable = state.attributes["supported_features"] & FanEntityFeature.SET_SPEED
                proposed = floor(reading / 2) if variable else floor(reading)
            else:
                proposed = round(reading / (1.2 if chosen == 1 else 1.75))
            upper = min(100, ceil(exception) - 1) if exception else 100
            proposed = max(1, min(upper, proposed))
            if (proposed - target) * (chosen - before) >= 0:
                return None
            target = proposed
        elif regime == "sleep":
            setting = "sleep_speed"
            proposed = min(chosen, len(SLEEP_SPEEDS) - 1)
            if (proposed - SLEEP_SPEEDS.index(speed)) * (chosen - before) <= 0:
                return None
            speed = SLEEP_SPEEDS[proposed]
        else:
            setting = "sleep_exception"
            proposed = min(500, ceil(reading * 1.25))
            if chosen >= before or before <= SLEEP_SPEEDS.index(speed) or not target < exception < proposed:
                return None
            exception = proposed
        _, action = plan_purifier(state, reading, target, regime != "awake", sleep_speed=speed, exception=exception)
        return (setting, proposed) if action else None

    def _current(self, setting):
        if setting == "sleep_speed":
            return SLEEP_SPEEDS.index(self.room.cfg.get(setting, AIR_DEFAULTS[setting]))
        return self.room.cfg[setting]

    def _record(self, at, setting, proposed):
        day = self._date(at).isoformat()
        rows = self.room.saved.setdefault("air_corrections", [])
        for row in rows:
            if row["day"] == day and row["setting"] == setting:
                # Opposing corrections on one date veto advice just as they do
                # across dates. Keep no identities, timestamps or raw readings.
                current = self._current(setting)
                prior = row["target"]
                row["target"] = proposed if prior is not None and (prior - current) * (proposed - current) > 0 else None
                return
        rows.append({"day": day, "setting": setting, "target": proposed})

    def _refresh(self):
        self._today = self._date(self.room.now())
        first = (self._today - timedelta(days=13)).isoformat()
        today = self._today.isoformat()
        rows = self.room.saved.get("air_corrections", [])
        current = [row for row in rows if first <= row["day"] <= today]
        if len(current) != len(rows):
            self.room.saved["air_corrections"] = current
            self.room.save()
        groups = defaultdict(list)
        for row in current:
            groups[row["setting"]].append(row["target"])
        self._suggestions = []
        for setting, votes in sorted(groups.items()):
            initial = self._current(setting)
            if len(votes) < 3 or None in votes or min(votes) <= initial <= max(votes):
                continue
            target = round(median(votes))
            if abs(target - initial) < _MINIMUM[setting]:
                continue
            unit = "µg/m³"
            if setting == "sleep_speed":
                initial, target, unit = SLEEP_SPEEDS[initial], SLEEP_SPEEDS[target], ""
            self._suggestions.append({"setting": setting, "current": initial, "target": target,
                                      "unit": unit, "observations": len(votes)})

    def tick(self):
        now = self.room.now()
        changed = False
        if self._request:
            if now - self._request[0] > _FEEDBACK:
                self.invalidate()
        elif self._pending:
            at, chosen = self._pending
            if now - at >= _SETTLE:
                state = self.room.hass.states.get(self.room.cfg["purifier"])
                if self._level(state) == chosen and (vote := self._vote(chosen)):
                    self._record(at, *vote)
                    self.room.save()
                    changed = True
                self.invalidate()
        elif self._confirmed:
            if now - self._confirmed[0] > _WINDOW:
                self.invalidate()
        elif self._command and now - self._command[0] > _FEEDBACK:
            self.invalidate()
        if changed or self._date(now) != self._today:
            self._refresh()
            self.room.update()

    @property
    def suggestions(self):
        return self._suggestions

    def clear(self):
        self.invalidate()
        self.room.saved.pop("air_corrections", None)
        self.room.save()
        self._refresh()
        self.room.update()
