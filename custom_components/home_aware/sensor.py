"""Expose the last decision and its proposed service arguments."""

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity, SensorStateClass

from .entity import RoomEntity
from .measurements import METRICS, convert


async def async_setup_entry(hass, entry, async_add_entities):
    room = entry.runtime_data
    entities = [Decision(room, scope) for scope in room.scopes]
    entities.extend(Measurement(room, key) for key in room.metrics)
    if "co2" in room.metrics or "voc" in room.metrics:
        entities.append(Advisory(room, "ventilation", "Ventilation advisory"))
    async_add_entities(entities)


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


class Advisory(RoomEntity, SensorEntity):
    @property
    def native_value(self):
        if self.room.advice:
            return "ventilate"
        if any(self.room.metrics[k] is None for k in ("co2", "voc") if k in self.room.metrics):
            return None
        return "within_limits"

    @property
    def extra_state_attributes(self):
        return {"reasons": self.room.advice, "co2_ppm": self.room.metrics.get("co2"),
                "voc_ppb": self.room.metrics.get("voc")}


class Decision(RoomEntity, SensorEntity):
    def __init__(self, room, scope):
        super().__init__(room, scope + "_decision", scope.capitalize() + " decision")
        self.scope = scope

    @property
    def native_value(self):
        return self.room.decisions.get(self.scope, ("idle", {}))[0]

    @property
    def extra_state_attributes(self):
        return {"control_enabled": self.room.active.get(self.scope, False),
                **self.room.decisions.get(self.scope, ("idle", {}))[1]}
