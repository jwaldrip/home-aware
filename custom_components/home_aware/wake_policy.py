"""Reduce calendar responses to local appointments, without retaining event text."""

from datetime import date, datetime, time, timedelta

from homeassistant.const import WEEKDAYS

from .common import valid, value


def _clock(day, wall, zone):
    """Use the first occurrence of a repeated clock time. Skip a nonexistent one."""
    local = datetime.combine(day, time.fromisoformat(wall), zone)
    if datetime.fromtimestamp(local.timestamp(), zone) != local:
        return None
    return local


def calendar_starts(response, eid, rows, today, zone):
    """Return the earliest matching start per profile and date, or its absence."""
    events = response[eid]["events"]
    if not isinstance(events, list):
        raise ValueError("invalid events")
    result = {}
    days = (today, today + timedelta(days=1))
    for event in events:
        summary = event["summary"].casefold()
        start, end = event["start"], event["end"]
        if len(start) == 10:
            first, until = date.fromisoformat(start), date.fromisoformat(end)
            if first >= until:
                raise ValueError("invalid all-day range")
            dates = [day for day in days if first <= day < until]
            timed = None
        else:
            when, finish = datetime.fromisoformat(start), datetime.fromisoformat(end)
            if when.tzinfo is None or finish.tzinfo is None or finish < when:
                raise ValueError("invalid timed event")
            timed = when.astimezone(zone)
            dates = (timed.date(),) if timed.date() in days else ()
        for i, row in rows.items():
            if row.get("match", "").casefold() not in summary:
                continue
            for day in dates:
                key = (i, day)
                at = timed
                if at is None:
                    if not (wall := row.get("all_day_start")):
                        result.setdefault(key, ("untimed", None))
                        continue
                    if (at := _clock(day, wall, zone)) is None:
                        result.setdefault(key, ("clock_gap", None))
                        continue
                if at.time() < time.fromisoformat(row.get("earliest", "04:00:00")):
                    # Clamping to the lower bound would wake after the appointment.
                    result.setdefault(key, ("too_early", None))
                    continue
                current = result.get(key)
                if not current or current[1] is None or at.timestamp() < current[1].timestamp():
                    result[key] = ("event" if timed else "all_day", at)
    return result


def wake_time(hass, row, day, zone, stay, source):
    """A fallback is a literal wake time. Only real starts incur prep and travel."""
    if WEEKDAYS[day.weekday()] not in row.get("days", WEEKDAYS):
        return "off_day", None
    if stay is not True:
        return ("absent" if stay is False else "presence_unknown"), None
    if eid := row.get("present"):
        state = hass.states.get(eid)
        if not valid(state) or state.attributes.get("restored"):
            return "presence_unknown", None
        if state.state != ("home" if eid.startswith("person.") else "on"):
            return "absent", None
    status, at = source
    if at is None:
        if status in ("too_early", "clock_gap") or not (fallback := row.get("fallback")):
            return status, None
        if (wake := _clock(day, fallback, zone)) is None:
            return "clock_gap", None
        return status, wake
    travel = row.get("travel_minutes", 0)
    if eid := row.get("travel_sensor"):
        sensor = hass.states.get(eid)
        travel = value(sensor.state) if valid(sensor) and not sensor.attributes.get("restored") else None
        if (travel is None or travel < 0
                or sensor.attributes.get("unit_of_measurement") not in (None, "min", "minute", "minutes")):
            return "travel_unavailable", None
    # Durations elapse on the timeline, including across a DST transition.
    seconds = (row.get("ready_minutes", 0) + travel) * 60
    lower = _clock(day, row.get("earliest", "04:00:00"), zone)
    upper = _clock(day, row.get("latest", "11:00:00"), zone)
    if lower is None or upper is None:
        return "clock_gap", None
    wake = min(upper.timestamp(), max(lower.timestamp(), at.timestamp() - seconds))
    return status, datetime.fromtimestamp(wake, zone)
