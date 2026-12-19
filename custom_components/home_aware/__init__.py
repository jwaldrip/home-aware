"""Room-aware Home Assistant control."""

from homeassistant.const import Platform
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.storage import Store

from .atlas import Atlas
from .const import DOMAIN, HVAC_ZONE
from .hvac_zone import HvacZone
from .room import Room
from .zone import Zones

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)
PLATFORMS = (Platform.BINARY_SENSOR, Platform.SENSOR, Platform.SWITCH, Platform.BUTTON)
ZONE_PLATFORMS = (Platform.SENSOR, Platform.SWITCH, Platform.BUTTON)


def platforms(entry):
    return ZONE_PLATFORMS if entry.data.get("kind") == HVAC_ZONE else PLATFORMS


async def async_setup(hass, config):
    zones = Zones(hass)
    await zones.load()
    hass.data[DOMAIN] = zones
    zones.atlas = Atlas(zones)
    await zones.atlas.setup()
    return True


async def async_setup_entry(hass, entry):
    manager = hass.data[DOMAIN]
    manager.sync_claims()
    controller = HvacZone(hass, entry) if entry.data.get("kind") == HVAC_ZONE else Room(hass, entry)
    entry.runtime_data = controller
    await controller.load()
    await hass.config_entries.async_forward_entry_setups(entry, platforms(entry))
    controller.start()
    manager.atlas.refresh()
    return True


async def async_unload_entry(hass, entry):
    if not await hass.config_entries.async_unload_platforms(entry, platforms(entry)):
        return False
    await entry.runtime_data.stop()
    hass.data[DOMAIN].atlas.refresh()
    return True


async def async_remove_entry(hass, entry):
    await Store(hass, 1, f"{DOMAIN}.{entry.entry_id}").async_remove()
    if not any(other.entry_id != entry.entry_id for other in hass.config_entries.async_entries(DOMAIN)):
        await hass.data[DOMAIN].atlas.remove()
