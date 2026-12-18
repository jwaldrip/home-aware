"""Room-aware Home Assistant control."""

from homeassistant.const import Platform
from homeassistant.helpers.storage import Store

from .const import DOMAIN
from .room import Room
from .zone import Zones

PLATFORMS = (Platform.BINARY_SENSOR, Platform.SENSOR, Platform.SWITCH, Platform.BUTTON)


async def async_setup(hass, config):
    zones = Zones(hass)
    await zones.load()
    hass.data[DOMAIN] = zones
    return True


async def async_setup_entry(hass, entry):
    room = Room(hass, entry)
    entry.runtime_data = room
    await room.load()
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    room.start()
    return True


async def async_unload_entry(hass, entry):
    if not await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        return False
    await entry.runtime_data.stop()
    return True


async def async_remove_entry(hass, entry):
    await Store(hass, 1, f"{DOMAIN}.{entry.entry_id}").async_remove()
