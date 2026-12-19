"""Load the packaged integration in Core, with disposable state and no real devices."""

import asyncio
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from homeassistant import bootstrap, loader
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import area_registry, entity_registry


class CoreCase(unittest.IsolatedAsyncioTestCase):
    http_port = None

    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(__file__).resolve().parents[1]
        (Path(tmp.name) / "custom_components").symlink_to(root / "custom_components", target_is_directory=True)
        hass = self.hass = HomeAssistant(tmp.name)
        loader.async_setup(hass)
        hass.config.skip_pip = True
        cfg = {"homeassistant": {"latitude": 0, "longitude": 0, "elevation": 0,
                                 "time_zone": "UTC", "unit_system": "us_customary"}}
        if self.http_port:
            cfg["http"] = {"server_host": "127.0.0.1", "server_port": self.http_port}
        self.addAsyncCleanup(hass.async_stop, force=True)
        # The package is already in custom_components. Do not fetch the public
        # Marketplace catalog on every synthetic home's startup.
        with patch.object(bootstrap, "DEFAULT_INTEGRATIONS", bootstrap.DEFAULT_INTEGRATIONS - {"marketplace"}):
            self.assertIs(await bootstrap.async_from_config_dict(cfg, hass), hass)
        await hass.async_start()
        self.calls = []
        self.set = hass.states.async_set

    def record(self, domain, services, handler=None):
        @callback
        def receive(call):
            self.calls.append(call)
            if handler:
                handler(call)
        for service in services:
            self.hass.services.async_register(domain, service, receive)

    async def settle(self):
        # Room and zone callbacks coalesce with call_soon, outside Core's task set.
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        await self.hass.async_block_till_done()

    async def start_flow(self, step):
        flow = self.hass.config_entries.flow
        result = await flow.async_init("home_aware", context={"source": "user"})
        self.assertEqual(result.get("step_id"), "user", result)
        self.assertIn(step, result["menu_options"])
        return await flow.async_configure(result["flow_id"], {"next_step_id": step})

    async def add_room(self, name, options, error=None):
        area = area_registry.async_get(self.hass).async_create(name)
        result = await self.start_flow("area")
        self.assertEqual(result.get("step_id"), "area", result)
        result = await self.hass.config_entries.flow.async_configure(result["flow_id"], {"area_id": area.id})
        self.assertEqual(result.get("step_id"), "room", result)
        return await self._submit(result, options, error)

    async def add_zone(self, name, thermostat, rooms, priority, *, error=None, **options):
        result = await self.start_flow("hvac_zone")
        self.assertEqual(result.get("step_id"), "hvac_zone", result)
        return await self._submit(result, {
            "name": name, "thermostat": thermostat,
            "rooms": [room.entry.entry_id for room in rooms], "priority": priority.entry.entry_id,
            **options,
        }, error)

    async def _submit(self, form, options, error):
        flow = self.hass.config_entries.flow
        result = await flow.async_configure(form["flow_id"], options)
        if error:
            self.assertEqual(result.get("errors"), {"base": error}, result)
            flow.async_abort(result["flow_id"])
            return None
        self.assertEqual(result["type"], "create_entry", result)
        await self.settle()
        entry = result["result"]
        self.assertEqual(entry.state.value, "loaded")
        self.addAsyncCleanup(self._unload_if_present, entry.entry_id)
        return entry.runtime_data

    async def _unload_if_present(self, entry_id):
        if self.hass.config_entries.async_get_entry(entry_id):
            await self.hass.config_entries.async_unload(entry_id)

    def entity(self, room, domain, key):
        unique = f"{room.entry.entry_id}_{key}"
        eid = entity_registry.async_get(self.hass).async_get_entity_id(domain, "home_aware", unique)
        self.assertIsNotNone(eid, unique)
        return eid

    async def enable(self, room, scope):
        eid = self.entity(room, "switch", scope + "_control")
        self.assertTrue(self.hass.states.is_state(eid, "off"), self.hass.states.async_entity_ids("switch"))
        await self.hass.services.async_call("switch", "turn_on", {"entity_id": eid}, blocking=True)
        await self.settle()
        self.assertTrue(self.hass.states.is_state(eid, "on"))
