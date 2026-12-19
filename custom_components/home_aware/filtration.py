"""Plan one room's purifier. Ownership starts with device feedback, never a proposal."""

from .air import cap_purifier, exception_active, plan_purifier, purifier_level, stop_purifier
from .air_corrections import AirCorrections
from .common import value
from .const import AIR_DEFAULTS


class Filtration:
    def __init__(self, room):
        self.room = room
        self.corrections = AirCorrections(room)
        self.speed = room.cfg.get("sleep_speed", AIR_DEFAULTS["sleep_speed"])
        self.exception = room.cfg.get("sleep_exception", 0)
        self.lead = room.cfg.get("preclean_minutes", 0)
        self.target = room.cfg["pm_target"]
        self._sent_air = None

    def release(self):
        if self.room.saved.pop("purifier_run", None) is not None:
            self.room.save()

    def sent(self, detail):
        self._sent_regime = detail["regime"]
        self._sent_air = self.room.air
        self.corrections.automatic(self._sent_regime, detail["pm25"], self.target, self.exception)

    def matches(self, state, pending):
        if not pending or state.attributes.get("restored") or purifier_level(state) is None:
            return False
        ctx = state.context
        # Accept anonymous device echoes briefly. An attributed outside write
        # cannot transfer ownership just because it happened to choose our speed.
        return ctx.id == pending[0] or (
            ctx.user_id is None and ctx.parent_id is None
            and self.room.now() - self.room.last["purifier"] <= 15)

    def manual(self, old, new):
        if not self._sent_air or new.attributes.get("restored"):
            self.corrections.invalidate()
            return
        # State changes can land before the queued environment evaluation.
        self.room.read_metrics()
        regime = self._regime(old, self.room.comfort_sleep(), self._sent_regime == "sleep_exception")
        if self.room.air != self._sent_air or regime != self._sent_regime:
            self.corrections.invalidate()
            return
        self.corrections.manual(old, new)

    def confirmed(self, state, action):
        if state.state == "off":
            self.release()
        elif purifier_level(state) is not None:
            run = self.room.saved.get("purifier_run", {})
            self.room.saved["purifier_run"] = {
                "started": action.service == "fan.turn_on" or run.get("started", False),
                "percentage": action.data.get("percentage"),
                "regime": self._sent_regime,
                "borrowed": self._sent_air.borrowed,
                "lift": self.room.awareness.sleep_window() if self._sent_regime == "sleep_exception" else None,
            }
            self.room.save()
        self.corrections.confirmed(state)

    def _owned(self, state):
        """Also notice a change made while Core was offline, before considering cleanup."""
        run = self.room.saved.get("purifier_run")
        if not run:
            return None
        pct = run["percentage"]
        seen = value(state.attributes.get("percentage"))
        if (state.state != "on" or purifier_level(state) is None
                or (pct is not None and (seen is None or abs(seen - pct) > 1))):
            self.room.pause("purifier", "purifier_changed")
            return None
        return run

    def _regime(self, state, sleeping, lifted):
        if sleeping is None:
            return None
        reading = self.room.air
        if sleeping:
            pm = reading.pm25
            if (pm is not None and (lifted or pm >= self.exception)
                    and exception_active(state, pm, self.target, self.exception, self.speed)):
                return "sleep_exception"
            return "sleep"
        if reading.cooking:
            return "cooking"
        if self.lead and self.room.awareness.before_bedtime(self.lead):
            return "preclean"
        return "awake"

    def evaluate(self, state, sleeping, dwell):
        room = self.room
        if pending := room.expected.get(state.entity_id):
            if room.now() > pending[1]:
                self.corrections.invalidate()
                room.pause("purifier", "purifier_unconfirmed")
            return
        reading = room.air
        pm = reading.pm25
        run = self._owned(state)
        if room.held("purifier"):
            return
        # An awake high-speed run cannot enter through the exception's release
        # band. Persist a real crossing even if it required no speed change.
        window = room.awareness.sleep_window() if sleeping else None
        regime = self._regime(state, sleeping, run and run.get("lift") == window)
        preclean = regime == "preclean"
        cooking = regime == "cooking"
        exception = regime == "sleep_exception"
        if run and run.get("lift") != (window if exception else None):
            run["lift"] = window if exception else None
            room.save()
        quiet = regime == "sleep" or (sleeping is None and room.awareness.night())
        attrs = {"pm25": pm, "source": reading.source, "basis": reading.basis, "doors": reading.doors,
                 "airspace": room.cfg.get("airspace"), "regime": regime}

        # A timed or borrowed reading can disappear with the door closed. Without
        # PM data, end only a run we started, never take over a person's running unit.
        if pm is None and not preclean and run and run["started"] and (run["borrowed"] or run["regime"] == "preclean"):
            reason, plan = stop_purifier(state, "preclean_complete" if run["regime"] == "preclean" else "air_source_lost")
            dwell = 0
        elif pm is None and state.state == "on" and not run:
            reason, plan = "missing_pm25_or_target", None
        else:
            reason, plan = plan_purifier(state, pm, self.target, sleeping, sleep_speed=self.speed,
                                          exception=self.exception if exception else 0,
                                          preclean=preclean, cooking=cooking)
            if quiet and run and plan is None:
                reason, plan = cap_purifier(state, self.speed)
            if run and plan is None and pm is not None and regime is not None:
                # A local reading can sustain the same speed after separation,
                # or a shared reading can take over after a local monitor drops.
                if run["borrowed"] != reading.borrowed or run["regime"] != regime:
                    run.update(borrowed=reading.borrowed, regime=regime)
                    room.save()
            if plan:
                increasing = plan.service == "fan.turn_on" or (
                    plan.service == "fan.set_percentage"
                    and plan.data["percentage"] > (value(state.attributes.get("percentage")) or 0))
                if increasing and (reading.basis == "airspace" or cooking or exception):
                    dwell = 60
                elif not increasing and run and quiet and run["regime"] != "sleep":
                    # Quiet an awake run at bedtime, but keep the normal delay
                    # for ordinary changes once the room is already quiet.
                    dwell = 0
        if plan is None:
            room.report("purifier", "idle", reason=reason, **attrs)
        else:
            room.submit("purifier", plan, reason, dwell, attrs)
