"""Reject invalid imports at the same boundary used by Home Assistant."""

import copy
import hashlib
import io
import json
import stat
import struct
import unittest
import warnings
import zipfile

from home_aware_atlas import model
from home_aware_atlas.synthetic import _layout


def archive(*members):
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as z:
        for name, value in members:
            z.writestr(name, value)
    return output.getvalue()


class Archive(unittest.TestCase):
    def setUp(self):
        self.manifest = dict(format="home-aware-atlas", version=1, synthetic=True, generator="test",
                             created="2026-02-01T00:00:00Z", north_deg=0, north_source="none",
                             bounds={"min": [-4, 0, -2], "max": [4, 2.6, 2]}, layout=_layout(),
                             light_hints=[], splat=None)
        self.scene = struct.pack("<6f8B", 1, 1, 0, .03, .025, .01, 5, 90, 200, 190, 255, 128, 128, 128)

    def packet(self, scene):
        self.manifest["splat"] = dict(file="scene.splat", count=1, sha256=hashlib.sha256(scene).hexdigest())
        return archive(("atlas.json", json.dumps(self.manifest)), ("scene.splat", scene))

    def test_splat_records(self):
        self.assertEqual(model.unpack(self.packet(self.scene))[1], self.scene)
        for offset, data, reason in ((0, struct.pack("<f", float("nan")), "position"),
                                     (4, struct.pack("<f", 11), "position"),
                                     (16, struct.pack("<f", -1), "size"),
                                     (20, struct.pack("<f", float("inf")), "size"),
                                     (27, bytes(1), "opacity"), (28, bytes([128])*4, "quaternion")):
            with self.subTest(offset=offset), self.assertRaisesRegex(ValueError, reason):
                scene = bytearray(self.scene)
                scene[offset:offset+len(data)] = data
                model.unpack(self.packet(scene))
        with self.assertRaisesRegex(ValueError, "length"):
            model.unpack(self.packet(self.scene[:-1]))
        self.packet(self.scene)
        with self.assertRaisesRegex(ValueError, "checksum"):
            model.unpack(archive(("atlas.json", json.dumps(self.manifest)), ("scene.splat", bytes(32))))
        with self.assertRaisesRegex(ValueError, "declaration"):
            model.unpack(archive(("atlas.json", json.dumps(self.manifest))))
        self.manifest["splat"]["count"] = 400_001
        with self.assertRaisesRegex(ValueError, "count"):
            model.unpack(archive(("atlas.json", json.dumps(self.manifest)), ("scene.splat", self.scene)))

    def test_metadata(self):
        baseline = archive(("atlas.json", json.dumps(self.manifest)))
        self.assertEqual(model.unpack(baseline), (self.manifest, None))
        for path, value, reason in (
            ("version", True, "version"), ("synthetic", 0, "synthetic"), ("north_source", "GPS", "north_source"),
            ("bounds.min", [-3, 0, -2], "bounds"), ("north_deg", float("inf"), "north_deg"),
            ("layout.rooms", [], "rooms"), ("layout.rooms.0.area_m2", .1, "area_m2"),
            ("layout.rooms.0.floor", [[0, 0], [2, 2], [2, 0], [0, 2]], "intersection"),
            ("layout.rooms.0.floor", [[0, 0], [2, 0], [1, 0], [1, 1]], "overlap|intersection"),
            ("layout.rooms.0.floor", [[0, 0]]*257, "floor"), ("layout.rooms.0.id", "outside", "id"),
            ("layout.rooms.0.name", "<script>", "name"), ("layout.rooms.0.label", "https://invalid", "label"),
            ("layout.objects.0.id", "door", "duplicate"), ("layout.objects.0.size", [0, 1, 1], "size"),
            ("layout.objects.0.room", "bath", "reference"), ("layout.walls.0.a", [201, 2], "endpoint"),
            ("layout.openings.0.normal", [1, 1, 0], "normal"), ("layout.openings.0.kind", "gate", "kind"),
            ("layout.openings.0.rooms", ["living", "living"], "endpoints"),
            ("light_hints", [{"entity_id": "fan.ceiling", "position": [0, 0, 1]}], "entity_id"),
            ("frames", [], "fields"),
        ):
            changed = copy.deepcopy(self.manifest)
            obj = changed
            *parts, key = path.split(".")
            for part in parts:
                obj = obj[int(part) if isinstance(obj, list) else part]
            obj[key] = value
            with self.subTest(path=path), self.assertRaisesRegex(ValueError, reason):
                model.unpack(archive(("atlas.json", json.dumps(changed))))
        with self.assertRaisesRegex(ValueError, "duplicate JSON"):
            model.unpack(archive(("atlas.json", '{"version":1,' + json.dumps(self.manifest)[1:])))

    def test_container(self):
        doc = ("atlas.json", json.dumps(self.manifest))
        link = zipfile.ZipInfo("atlas.json")
        link.external_attr = (stat.S_IFLNK | 0o777) << 16
        valid = archive(doc)
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", UserWarning)
            duplicate = archive(doc, doc)
        malformed = bytearray(valid)
        malformed[30:40] = b"../bad.jpg"
        for name, data in (("extra", archive(doc, ("frames/f.jpg", b"photo"))),
                           ("absolute", archive(("/atlas.json", doc[1]))),
                           ("parent", archive(("../atlas.json", doc[1]))), ("symlink", archive((link, doc[1]))),
                           ("duplicate", duplicate), ("truncated", valid[:-1]), ("suffix", valid+b"junk"),
                           ("undeclared", archive(doc, ("scene.splat", self.scene))),
                           ("local mismatch", bytes(malformed)), ("oversize", archive(("atlas.json", b" "*(model.MAX_JSON+1)))),
                           ("CRC", valid[:48] + bytes([valid[48]^1]) + valid[49:])):
            with self.subTest(name=name), self.assertRaises(ValueError):
                model.unpack(data)
