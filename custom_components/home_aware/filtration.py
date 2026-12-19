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
        self._exception_active = False

    def release(self):
        self._exception_active = False
        if self.room.saved.pop("purifier_run", None) is not None:
            self.room.save()

    def sent(self, detail):
        self._sent_regime = detail["regime"]
        self.corrections.automatic(self._sent_regime, detail["pm25"], self.target, self.exception)

    def confirmed(self, state, action):
        if state.state == "off":
            self.release()
        elif purifier_level(state) is not None:
            run = self.room.saved.get("purifier_run", {})
            self.room.saved["purifier_run"] = {
                "started": action.service == "fan.turn_on" or run.get("started", False),
                "percentage": action.data.get("percentage"),
                "regime": self._sent_regime,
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
        preclean = sleeping is False and self.lead > 0 and room.awareness.before_bedtime(self.lead)
        cooking = reading.cooking and sleeping is False
        # Enter the exception at its threshold. An awake high-speed run must not
        # enter through the hysteresis band when the room first goes to sleep.
        exception = (sleeping is True and pm is not None and (self._exception_active or pm >= self.exception)
                     and exception_active(state, pm, self.target, self.exception, self.speed))
        self._exception_active = exception
        if sleeping is True:
            regime = "sleep_exception" if exception else "sleep"
        elif sleeping is None:
            regime = None
        else:
            regime = "cooking" if cooking else "preclean" if preclean else "awake"
        attrs = {"pm25": pm, "source": reading.source, "basis": reading.basis, "doors": reading.doors,
                 "airspace": room.cfg.get("airspace"), "regime": regime}

        # A timed or borrowed reading can disappear with the door closed. Without
        # PM data, end only a run we started, never take over a person's running unit.
        if pm is None and not preclean and run and run["started"] and (room.air_key or run["regime"] == "preclean"):
            reason, plan = stop_purifier(state, "preclean_complete" if run["regime"] == "preclean" else "air_source_lost")
            dwell = 0
        elif pm is None and state.state == "on" and not run:
            reason, plan = "missing_pm25_or_target", None
        else:
            reason, plan = plan_purifier(state, pm, self.target, sleeping, sleep_speed=self.speed,
                                          exception=self.exception if exception else 0,
                                          preclean=preclean, cooking=cooking)
            if sleeping and not exception and run and plan is None:
                reason, plan = cap_purifier(state, self.speed)
            if plan:
                increasing = plan.service == "fan.turn_on" or (
                    plan.service == "fan.set_percentage"
                    and plan.data["percentage"] > (value(state.attributes.get("percentage")) or 0))
                if increasing and (room.air_key or cooking or exception):
                    dwell = 60
                elif not increasing and run and regime == "sleep" and run["regime"] != "sleep":
                    # Quiet an awake run at bedtime, but keep the normal delay
                    # for ordinary changes once the room is already quiet.
                    dwell = 0
        if plan is None:
            room.report("purifier", "idle", reason=reason, **attrs)
        else:
            room.submit("purifier", plan, reason, dwell, attrs)
