"""Private Atlas API exercised through real Home Assistant HTTP on loopback."""

import asyncio
from hashlib import sha256
import io
import json
from pathlib import Path
import socket
import struct
from unittest.mock import patch
import zipfile

from aiohttp import ClientSession
from homeassistant.auth.const import GROUP_ID_ADMIN, GROUP_ID_READ_ONLY
from homeassistant.core import Context
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er

from custom_components.home_aware.atlas import Atlas, URL
from harness import CoreCase
from test_entry import LIGHT, MODES, MOTION

SPLAT = struct.pack("<6f8B", 1, 1, 1, 0.03, 0.03, 0.004, 188, 107, 29, 210, 255, 128, 128, 128)
DOOR = "binary_sensor.door"


def package(photo=True, other=None):
    layout = {"rooms": [], "walls": [], "objects": [], "openings": [
        {"id": "door", "kind": "door", "rooms": ["study", "lounge"], "normal": [1, 0, 0],
         "width": 1, "height": 2, "center": [3, 1, 1.5]}]}
    for name, x in (("Study", 0), ("Lounge", 3)):
        poly = [[x, 0], [x + 3, 0], [x + 3, 3], [x, 3]]
        layout["rooms"].append({"id": name.lower(), "name": name, "label": name, "story": 0,
                                "floor": poly, "height": 3, "elevation": 0, "area_m2": 9, "volume_m3": 27})
        for i, a in enumerate(poly):
            layout["walls"].append({"id": name.lower() + str(i), "room": name.lower(), "a": a,
                                    "b": poly[(i + 1) % len(poly)], "height": 3})
    layout["objects"].append({"id": "tv", "room": "lounge", "category": "television", "center": [4, 1, 2],
                              "size": [1, 0.7, 0.1], "yaw_deg": 90})
    scene = {"file": "scene.splat", "sha256": sha256(SPLAT).hexdigest(), "count": 1} if photo else None
    model = {"format": "home-aware-atlas", "version": 1, "synthetic": True, "generator": "test",
             "created": "2026-01-01T00:00:00Z", "north_source": "none", "north_deg": 0,
             "bounds": {"min": [0, 0, 0], "max": [6, 3, 3]}, "layout": layout, "splat": scene,
             "light_hints": [{"entity_id": LIGHT, "position": [1, 2, 1]}]}
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as z:
        z.writestr("atlas.json", json.dumps(model))
        if photo:
            z.writestr("scene.splat", SPLAT)
        if other:
            z.writestr(other, b"unexpected")
    return buffer.getvalue()


def review(payload, **changes):
    body = {k: payload[k] for k in ("revision", "membership", "placements", "links", "north_deg", "north_confirmed", "active")}
    return {**body, **changes}


class TestAtlas(CoreCase):
    async def asyncSetUp(self):
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            self.http_port = sock.getsockname()[1]
        await super().asyncSetUp()
        self.set(MOTION, "off")
        self.set(DOOR, "on", {"device_class": "door"})
        self.set(LIGHT, "off", MODES)
        self.set("binary_sensor.lounge", "off")
        self.study = await self.add_room("Study", {"presence": [MOTION], "lights": [LIGHT]})
        self.lounge = await self.add_room("Lounge", {"presence": ["binary_sensor.lounge"]})
        self.atlas = self.study.manager.atlas
        self.base = f"http://127.0.0.1:{self.http_port}{URL}"
        self.client = ClientSession()
        self.addAsyncCleanup(self.client.close)
        self.admin = await self.auth(GROUP_ID_ADMIN)
        self.guest = await self.auth(GROUP_ID_READ_ONLY)
        self.record("light", ["turn_on", "turn_off"], self._feedback)

    async def auth(self, role):
        user = await self.hass.auth.async_create_user(role, group_ids=[role])
        token = await self.hass.auth.async_create_refresh_token(user, client_id="http://localhost/")
        return {"Authorization": "Bearer " + self.hass.auth.async_create_access_token(token)}

    def _feedback(self, call):
        self.set(LIGHT, "on" if call.service == "turn_on" else "off", MODES, context=call.context)

    async def request(self, method="GET", endpoint="", *, status=200, who="admin", **kwargs):
        async with self.client.request(method, self.base + endpoint,
                                       headers=getattr(self, who, {}), **kwargs) as response:
            self.assertEqual(response.status, status, await response.text(errors="replace") if response.status != status else None)
            if status != 401:
                self.assertIn("no-store", response.headers.get("Cache-Control", ""))
            if response.content_type == "application/json":
                return await response.json()
            return await response.read()

    async def test_authenticated_round_trip_and_delete(self):
        await self.request(status=401, who="anonymous")
        await self.request(status=403, who="guest")
        await self.request("POST", "?rev=0", who="guest", status=403, data=package())
        self.assertIsNone((await self.request())["model"])
        payload = await self.request("POST", "?rev=0", data=package())
        self.assertFalse(payload["active"])
        self.assertEqual(payload["membership"], {"study": self.study.area, "lounge": self.lounge.area})
        self.assertEqual(payload["rooms"][self.study.area]["controls"]["lighting"],
                         self.entity(self.study, "switch", "lighting_control"))
        self.assertIn({"entity_id": LIGHT, "room": "study", "position": [1, 2, 1], "status": "proposed",
                       "anchor": None, "source": "camera"}, payload["placements"])
        scene = payload["splat_url"].removeprefix(URL)
        await self.request(endpoint=scene, status=401, who="anonymous")
        await self.request(endpoint=scene, status=403, who="guest")
        self.assertEqual(await self.request(endpoint=scene), SPLAT)
        self.assertFalse(list(Path(self.hass.config.path("www")).rglob("*.splat")))
        body = review(payload, active=True, north_deg=45, north_confirmed=True)
        body["links"][0]["contact"] = DOOR
        for place in body["placements"]:
            if place["entity_id"] == LIGHT:
                place.update(position=[2, 2, 2], status="confirmed", source="user")
        await self.request("PUT", who="guest", status=403, json=body)
        saved = await self.request("PUT", json=body)
        self.assertTrue(saved["active"])
        self.assertEqual(saved["placements"], body["placements"])
        self.assertEqual(saved["revision"], 2)
        self.assertEqual((await self.atlas.store.async_load())["links"], body["links"])
        self.assertFalse(self.study.active.get("lighting"))
        await self.request("PUT", status=409, json=body)
        await self.request(endpoint=scene, status=409)
        await self.request("DELETE", "?rev=2", status=403, who="guest")
        self.assertIsNotNone((await self.request())["model"])
        await self.request("DELETE", "?rev=2")
        self.assertFalse(list(self.atlas.folder.glob("*.splat")))
        self.assertIsNone((await self.request())["model"])
        self.assertFalse(self.calls)
        print("atlas_import=1 anonymous=401 guest=403 scene=match calls=0")

    async def test_private_assets_reconcile_against_the_committed_layout(self):
        with patch.object(type(self.atlas.store), "async_save", return_value=None):
            await self.request("POST", "?rev=0", data=package(), status=503)
        self.assertFalse(list(self.atlas.folder.iterdir()))
        payload = await self.request("POST", "?rev=0", data=package())
        live = self.atlas.folder / (sha256(SPLAT).hexdigest() + ".splat")
        stale = self.atlas.folder / ("0" * 64 + ".splat")
        pending = self.atlas.folder / "incoming"
        other = self.atlas.folder / "unrelated.txt"
        for path in (stale, pending, other):
            path.write_bytes(b"old")
        recovered = Atlas(self.study.manager)
        with patch("custom_components.home_aware.atlas_api.register"):
            await recovered.setup()
        self.addCleanup(recovered._stop, None)
        self.assertEqual(recovered.settings["revision"], payload["revision"])
        self.assertEqual(set(self.atlas.folder.iterdir()), {live, other})
        stale.write_bytes(b"old")
        await self.request("DELETE", "?rev=1")
        self.assertEqual(set(self.atlas.folder.iterdir()), {other})

    async def test_invalid_changes_are_not_saved(self):
        for raw in (b"not a zip", package(other="../outside"), package(other="frames/photo.jpg")):
            await self.request("POST", "?rev=0", status=400, data=raw)
        data = await self.request("POST", "?rev=0", data=package(False))
        for mutation in (dict(active="false"), dict(revision=True), dict(north_deg=1000),
                         dict(membership={"lounge": self.study.area, "study": self.study.area}),
                         dict(placements=[dict(data["placements"][0], position=[1, 2])]), dict(links=[]),
                         dict(links=[dict(data["links"][0], contact=LIGHT)])):
            await self.request("PUT", status=409 if "revision" in mutation else 400, json=review(data, **mutation))
        current = await self.request()
        self.assertEqual(current["revision"], 1)
        self.assertFalse(current["active"])
        self.assertIsNone(current["splat_url"])
        await self.request(endpoint="/scene.splat?rev=1", status=404)
        self.assertFalse(self.calls)

    async def test_recognized_object_proposal_and_inferred_movement(self):
        payload = await self.request("POST", "?rev=0", data=package(False))
        registry = er.async_get(self.hass)
        tv = registry.async_get_or_create("media_player", "test", "screen").entity_id
        registry.async_update_entity(tv, area_id=self.lounge.area)
        req = {"revision": 1, "membership": payload["membership"]}
        await self.request("POST", "/propose", who="guest", status=403, json=req)
        places = (await self.request("POST", "/propose", json=req))["placements"]
        self.assertIn({"room": "lounge", "entity_id": tv, "status": "proposed", "source": "rule",
                       "position": [4, 1, 2], "anchor": "tv"}, places)
        self.assertEqual((await self.request())["placements"], payload["placements"])
        payload["links"][0]["contact"] = DOOR
        await self.request("PUT", json=review(payload, active=True, placements=places))
        await self.settle()
        self.set(MOTION, "on")
        await self.settle()
        self.assertFalse(self.lounge.occupied)
        self.set("binary_sensor.lounge", "on")
        await self.settle()
        last, = (await self.request())["recent"]
        self.assertEqual((last["from"], last["to"]), (self.study.area, self.lounge.area))
        self.assertEqual(self.calls, [])

    async def test_identification_requires_permission_and_restores_only_its_light(self):
        target = {"entity_id": LIGHT}
        await self.request("POST", "/identify", json=target, who="guest", status=403)
        self.set("light.unmapped", "off", MODES)
        await self.request("POST", "/identify", json={"entity_id": "light.unmapped"}, status=409)
        self.set(LIGHT, "on", MODES)
        await self.request("POST", "/identify", json=target, status=409)
        self.set(LIGHT, "off", MODES)
        await self.settle()
        self.assertFalse(self.calls)
        self.study.resume()
        with patch("custom_components.home_aware.atlas_api._IDENTIFY_SECONDS", 0.01):
            await self.request("POST", "/identify", json=target, status=202)
        self.assertTrue(self.hass.states.is_state(LIGHT, "off"))
        self.assertEqual([call.service for call in self.calls], ["turn_on", "turn_off"])
        self.assertTrue(self.study.held("lighting"))

    async def test_failed_intervention_does_not_abandon_the_pulse(self):
        started = asyncio.Event()

        def feedback(call):
            if call.context.user_id == "other":
                raise HomeAssistantError("Request refused")
            self._feedback(call)
            started.set()

        self.record("light", ["turn_on"], feedback)
        self.enterContext(patch("custom_components.home_aware.atlas_api._IDENTIFY_SECONDS", 0.2))
        async with asyncio.timeout(5):
            task = asyncio.create_task(self.request("POST", "/identify", json={"entity_id": LIGHT}, status=202))
            await started.wait()
            with self.assertRaises(HomeAssistantError):
                await self.hass.services.async_call("light", "turn_on", {"entity_id": LIGHT},
                                                    context=Context(user_id="other"), blocking=True)
            await task
        self.assertTrue(self.hass.states.is_state(LIGHT, "off"))
        self.assertEqual([c.service for c in self.calls], ["turn_on", "turn_on", "turn_off"])

    async def test_same_state_user_feedback_takes_ownership(self):
        started = asyncio.Event()

        def feedback(call):
            self._feedback(call)
            started.set()

        self.record("light", ["turn_on"], feedback)
        async with asyncio.timeout(5):
            task = asyncio.create_task(self.request("POST", "/identify", json={"entity_id": LIGHT}, status=409))
            await started.wait()
            await self.hass.services.async_call("light", "turn_on", {"entity_id": LIGHT},
                                                context=Context(user_id="other"), blocking=True)
            await task
        self.assertTrue(self.hass.states.is_state(LIGHT, "on"))
        self.assertEqual([c.service for c in self.calls], ["turn_on", "turn_on"])

    async def test_delayed_on_is_restored_without_claiming_success(self):
        def delayed(call):
            self.hass.loop.call_later(0.05, self._feedback, call)

        self.record("light", ["turn_on"], delayed)
        with patch("custom_components.home_aware.atlas_api._TURN_ON_TIMEOUT", 0):
            await self.request("POST", "/identify", json={"entity_id": LIGHT}, status=409)
        self.assertTrue(self.hass.states.is_state(LIGHT, "off"))
        self.assertEqual([c.service for c in self.calls], ["turn_on", "turn_off"])
        self.assertFalse(self.atlas.identifying)

    async def test_manual_change_preempts_identification(self):
        started = asyncio.Event()

        def manual(call):
            self._feedback(call)
            started.set()

        self.record("light", ["turn_on"], manual)
        async with asyncio.timeout(5):
            task = asyncio.create_task(self.request("POST", "/identify", status=409, json={"entity_id": LIGHT}))
            await started.wait()
            self.set(LIGHT, "on", {**MODES, "brightness": 45}, context=Context(user_id="human"))
            await task
        self.assertEqual([c.service for c in self.calls], ["turn_on"])
        self.assertEqual(self.hass.states.get(LIGHT).attributes["brightness"], 45)
