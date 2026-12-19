"""Expose the last decision and its proposed service arguments."""

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity, SensorStateClass

from .const import HVAC_ZONE
from .entity import RoomEntity
from .measurements import METRICS, convert


async def async_setup_entry(hass, entry, async_add_entities):
    room = entry.runtime_data
    entities = [Decision(room, scope) for scope in room.scopes]
    if HVAC_ZONE in room.scopes:
        async_add_entities(entities)
        return
    entities.extend(Measurement(room, key) for key in room.metrics)
    if room.air_key:
        entities.append(Airspace(room, "airspace_pm25", "Airspace PM2.5"))
    if room.filtration:
        entities.append(AirSuggestions(room, "air_suggestion", "Air suggestions"))
    if room.wake:
        entities.append(NextWake(room, "next_wake", "Next wake"))
    if room.bulbs:
        entities.append(Suggestions(room, "lighting_suggestion", "Lighting suggestions"))
    if "co2" in room.metrics or "voc" in room.metrics:
        entities.append(Advisory(room, "ventilation", "Ventilation advisory"))
    async_add_entities(entities)


class NextWake(RoomEntity, SensorEntity):
    _attr_device_class = SensorDeviceClass.TIMESTAMP

    @property
    def native_value(self):
        return self.room.wake.next_wake

    @property
    def extra_state_attributes(self):
        # Entity readers may not have permission to read every source calendar.
        # Expose the room alarm and availability, not individual plan times or names.
        attrs = self.room.wake.attributes
        statuses = {row["status"] for row in attrs.get("plans", [])}
        if statuses.intersection(("unavailable", "malformed")):
            status = "calendar_unavailable"
        elif "travel_unavailable" in statuses:
            status = "travel_unavailable"
        elif "no_events" in statuses and not statuses.intersection(("event", "all_day")):
            status = "no_events"
        else:
            status = "scheduled" if self.native_value else "no_alarm"
        return {"schedule_status": status, "ramp_start": attrs.get("ramp_start")}


class Suggestions(RoomEntity, SensorEntity):
    @property
    def native_value(self):
        return len(self.room.corrections.suggestions)

    @property
    def extra_state_attributes(self):
        return {"suggestions": self.room.corrections.suggestions}


class Measurement(RoomEntity, SensorEntity):
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, room, metric):
        name = {"pm25": "PM2.5", "co2": "Carbon dioxide", "voc": "VOC"}.get(metric, metric.capitalize())
        super().__init__(room, metric, name)
        self.metric = metric
        cls, unit, *_ = METRICS[metric]
        self._attr_device_class = SensorDeviceClass(cls)
        self._attr_native_unit_of_measurement = unit or "°C"

    @property
    def native_value(self):
        reading = self.room.metrics[self.metric]
        if self.metric == "temperature":
            return convert(reading, self.room.metric_unit, "°C")
        return reading


class Airspace(RoomEntity, SensorEntity):
    _attr_device_class = SensorDeviceClass.PM25
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = METRICS["pm25"][1]

    @property
    def native_value(self):
        return self.room.air.pm25

    @property
    def extra_state_attributes(self):
        air = self.room.air
        return {"basis": air.basis, "source": air.source, "doors": air.doors,
                "airspace": self.room.cfg["airspace"], "cooking": air.cooking}


class AirSuggestions(RoomEntity, SensorEntity):
    @property
    def native_value(self):
        return len(self.room.filtration.corrections.suggestions)

    @property
    def extra_state_attributes(self):
        return {"suggestions": self.room.filtration.corrections.suggestions}


class Advisory(RoomEntity, SensorEntity):
    @property
    def native_value(self):
        return self.room.ventilation[0]

    @property
    def extra_state_attributes(self):
        return self.room.ventilation[1]


class Decision(RoomEntity, SensorEntity):
    def __init__(self, room, scope):
        label = "HVAC zone" if scope == HVAC_ZONE else scope.capitalize()
        super().__init__(room, scope + "_decision", label + " decision")
        self.scope = scope

    @property
    def native_value(self):
        return self.room.decisions.get(self.scope, ("idle", {}))[0]

    @property
    def extra_state_attributes(self):
        return {"control_enabled": self.room.active.get(self.scope, False),
                **self.room.decisions.get(self.scope, ("idle", {}))[1]}
