"""Room-aware Home Assistant control."""

from homeassistant.const import Platform
from homeassistant.helpers.storage import Store

from .const import DOMAIN, HVAC_ZONE
from .hvac_zone import HvacZone
from .room import Room
from .zone import Zones

PLATFORMS = (Platform.BINARY_SENSOR, Platform.SENSOR, Platform.SWITCH, Platform.BUTTON)
ZONE_PLATFORMS = (Platform.SENSOR, Platform.SWITCH, Platform.BUTTON)


def platforms(entry):
    return ZONE_PLATFORMS if entry.data.get("kind") == HVAC_ZONE else PLATFORMS


async def async_setup(hass, config):
    zones = Zones(hass)
    await zones.load()
    hass.data[DOMAIN] = zones
    return True


async def async_setup_entry(hass, entry):
    manager = hass.data[DOMAIN]
    manager.sync_claims()
    controller = HvacZone(hass, entry) if entry.data.get("kind") == HVAC_ZONE else Room(hass, entry)
    entry.runtime_data = controller
    await controller.load()
    await hass.config_entries.async_forward_entry_setups(entry, platforms(entry))
    controller.start()
    return True


async def async_unload_entry(hass, entry):
    if not await hass.config_entries.async_unload_platforms(entry, platforms(entry)):
        return False
    await entry.runtime_data.stop()
    return True


async def async_remove_entry(hass, entry):
    await Store(hass, 1, f"{DOMAIN}.{entry.entry_id}").async_remove()
