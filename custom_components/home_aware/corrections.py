"""Advisory lighting corrections. Never change room options or command a light."""

from collections import defaultdict
from datetime import timedelta
from statistics import median

from .common import local_time, valid, value
from .lighting import sun_fraction

# Minimum median correction, selector bounds and displayed unit.
_FIELDS = {"brightness": (10, 1, 100, "%"), "kelvin": (200, 1500, 9000, "K")}
_WINDOW = 600
_SETTLE = 120
_FEEDBACK = 15


def _levels(attrs):
    levels = {}
    if attrs.get("effect") not in (None, "off", "no_effect"):
        return levels
    if (level := value(attrs.get("brightness"))) is not None and 0 < level <= 255:
        levels["brightness"] = max(1, round(level * 100 / 255))
    kelvin = value(attrs.get("color_temp_kelvin"))
    if attrs.get("color_mode") in (None, "color_temp") and kelvin is not None and 1500 <= kelvin <= 9000:
        levels["kelvin"] = round(kelvin)
    return levels


def _human(context):
    return context.user_id is not None and context.parent_id is None


class Corrections:
    def __init__(self, room):
        self.room = room
        self._reset()
        self._refresh()

    def _reset(self):
        self._plan = None
        self._confirmed = {}
        self._requests = {}
        self._pending = {}
        self._button_until = 0

    def _date(self, now):
        return local_time(self.room.hass, now).date()

    def automatic(self, plan, night: bool):
        self._reset()
        if plan.service != "light.turn_on":
            return
        self._fraction = None if night else sun_fraction(self.room.hass)
        if not night and self._fraction is None:
            return
        self._profile = "bedtime" if night else ("day" if self._fraction >= 0.5 else "night")
        self._plan = plan
        self._sent = self.room.now()

    def confirmed(self, state):
        """Power alone confirms neither brightness nor temperature."""
        eid = state.entity_id
        now = self.room.now()
        if (not self._plan or eid not in self._plan.targets or state.state != "on"
                or now - self._sent > _FEEDBACK or eid in self._pending):
            return
        levels = _levels(state.attributes)
        for key, attr, tolerance in (("brightness", "brightness_pct", 5), ("kelvin", "color_temp_kelvin", 100)):
            expected = self._plan.data.get(attr)
            if key in levels and (expected is None or abs(expected - levels[key]) > tolerance):
                del levels[key]
        if levels:
            self._confirmed[eid] = (now, state.context.id, levels)

    def _forget(self, eid):
        self._confirmed.pop(eid, None)
        self._pending.pop(eid, None)
        self._requests.pop(eid, None)

    def button(self):
        if self._confirmed:
            self._button_until = self.room.now() + _FEEDBACK

    def called(self, ids: set[str], data: dict, context):
        """A service can identify the user, but only device feedback counts."""
        if not self._confirmed:
            return
        target = data["service_data"]
        mapped_scene = data["domain"] == "scene" and ids.intersection(self.room.cfg.get("scenes", ()))
        group = any(eid in ids and eid not in self.room.bulbs for eid in self.room.cfg.get("lights", ()))
        affected = set(self._confirmed) if group or mapped_scene else ids.intersection(self._confirmed)
        for eid in affected:
            if data["domain"] != "light" or data["service"] != "turn_on" or not _human(context):
                self._forget(eid)
                continue
            requested = _levels(target)
            if (pct := value(target.get("brightness_pct"))) is not None:
                requested["brightness"] = round(pct)
            self._requests[eid] = (self.room.now() + _FEEDBACK, context.id, requested)

    def manual(self, eid, old, new):
        if eid not in self._confirmed:
            return
        now = self.room.now()
        at, own, before = self._confirmed[eid]
        if (not valid(old) or not valid(new) or old.state != "on" or new.state != "on"
                or not 0 <= now - at <= _WINDOW or new.context.parent_id is not None):
            self._forget(eid)
            return
        if new.context.id == own:
            return
        after = _levels(new.attributes)
        human = _human(new.context) or now < self._button_until
        if not human and (request := self._requests.get(eid)):
            until, cid, wanted = request
            # Some devices drop the call context. Require the requested levels
            # on that same bulb rather than crediting any anonymous change.
            if now < until and not wanted.keys() <= after.keys():
                return  # Wait for the missing attributes of this request.
            human = now < until and (cid == new.context.id or bool(wanted) and wanted.items() <= after.items())
        if not human:
            self._forget(eid)
            return
        previous = _levels(old.attributes)
        prior = self._pending.get(eid, (None, {}))[1]
        revised = {k: v for k, v in after.items() if k in before and before[k] != v
                   and (k in prior or previous.get(k) != v)}
        if revised:
            self._pending[eid] = (now, revised)
        else:
            self._pending.pop(eid, None)

    def _record(self, at, before, after):
        """One vote per local date and setting, regardless of sliders or bulb count."""
        profile = self._profile
        day = self._date(at).isoformat()
        for field, chosen in after.items():
            setting = f"{profile}_{field}"
            endpoint = chosen
            if profile != "bedtime":
                # Solve the same linear curve for its nearer endpoint.
                weight = max(self._fraction, 1 - self._fraction)
                other = "night" if profile == "day" else "day"
                endpoint = (chosen - (1 - weight) * self.room.cfg[f"{other}_{field}"]) / weight
            _, low, high, _ = _FIELDS[field]
            row = {"day": day, "setting": setting, "at": at, "fraction": self._fraction,
                   "automatic": before[field], "chosen": chosen, "target": min(high, max(low, round(endpoint)))}
            rows = self.room.saved.setdefault("corrections", [])
            rows[:] = [r for r in rows if r["day"] != day or r["setting"] != setting]
            rows.append(row)

    def _refresh(self):
        self._today = self._date(self.room.now())
        first = (self._today - timedelta(days=13)).isoformat()
        today = self._today.isoformat()
        rows = self.room.saved.get("corrections", [])
        current = [r for r in rows if first <= r["day"] <= today]
        if len(current) != len(rows):
            self.room.saved["corrections"] = current
            self.room.save()
        groups = defaultdict(list)
        for row in current:
            groups[row["setting"]].append(row)
        self._suggestions = []
        for setting, votes in sorted(groups.items()):
            if len(votes) < 3:
                continue
            minimum, _, _, unit = _FIELDS[setting.split("_")[1]]
            deltas = [r["chosen"] - r["automatic"] for r in votes]
            if min(deltas) < 0 < max(deltas) or abs(median(deltas)) < minimum:
                continue
            target = round(median(r["target"] for r in votes))
            initial = self.room.cfg[setting]
            if (target - initial) * deltas[0] > 0:
                self._suggestions.append({"setting": setting, "current": initial, "target": target,
                                          "unit": unit, "observations": len(votes)})

    def tick(self):
        now = self.room.now()
        changed = False
        for eid, (at, revised) in tuple(self._pending.items()):
            if now - at < _SETTLE:
                continue
            state = self.room.hass.states.get(eid)
            if valid(state) and state.state == "on" and revised.items() <= _levels(state.attributes).items():
                self._record(at, self._confirmed[eid][2], revised)
                changed = True
            self._forget(eid)
        if changed:
            self.room.save()
        if changed or self._date(now) != self._today:
            self._refresh()
            self.room.update()

    @property
    def suggestions(self):
        return self._suggestions

    def clear(self):
        self._reset()
        self.room.saved.pop("corrections", None)
        self.room.save()
        self._refresh()
        self.room.update()
