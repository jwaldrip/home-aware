"""End-to-end tests use generated observations only, never a camera or a household."""

import json
import tempfile
import unittest
import zipfile
from pathlib import Path

import numpy as np
from PIL import Image

from home_aware_atlas import model
from home_aware_atlas.__main__ import build, validate
from home_aware_atlas.synthetic import synth


class Pipeline(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.source = self.root / "test.hascan"
        self.output = self.root / "test.haatlas"
        synth(self.source)
        self.manifest = self.source / "scan.json"
        self.scan = json.loads(self.manifest.read_bytes())

    def save(self):
        self.manifest.write_text(json.dumps(self.scan), encoding="utf-8")

    def bundle(self):
        with zipfile.ZipFile(self.root / "scan.zip", "w", zipfile.ZIP_DEFLATED) as z:
            for path in self.source.rglob("*"):
                z.write(path, path.relative_to(self.root))
        return self.root / "scan.zip"

    def result(self):
        manifest, scene = model.unpack(self.output.read_bytes())
        records = np.frombuffer(scene, dtype=np.uint8).reshape(-1, 32)
        return manifest, records.view("<f4")[:, :6].T, records[:, 24:]

    def test_walkthrough(self):
        stats = build(self.source, self.output)
        self.assertGreater(stats["surface_fraction"], .5)
        self.assertGreater(stats["multi_view_splats"], stats["splats"] / 2)
        self.assertEqual(validate(self.output)["rooms"], 2)
        manifest, (x, y, z, sx, sy, sz), channels = self.result()
        self.assertTrue(manifest["synthetic"])
        self.assertEqual(manifest["layout"], self.scan["layout"])
        self.assertEqual(manifest["light_hints"], self.scan["light_hints"])
        self.assertTrue(np.all(sz < .5*np.minimum(sx, sy)))
        self.assertGreater(np.ptp(channels[:, 3]), 0)
        w, a, b, c = (channels[:, 4:].astype(float)-128).T / 128
        normals = np.stack((2*(a*c+w*b), 2*(b*c-w*a), 1-2*(a*a+b*b)), axis=1)
        floor = np.abs(y) < .003
        self.assertGreater(np.count_nonzero(floor), 1000)
        self.assertGreater(np.median(normals[floor, 1]), .96)
        # The sofa front, counter top and window have different orientations and colors.
        for mask, axis, color in (
            ((abs(x+3)<.005) & (abs(z)<1) & (y>.1) & (y<.65), 0, [45, 86, 155]),
            ((abs(y-.9)<.005) & (abs(x-2)<1.4) & (abs(z+1.6)<.3), 1, [167, 69, 45]),
            ((abs(z+1.99)<.004) & (abs(x+2)<.9) & (abs(y-1.5)<.5), 2, [105, 183, 219]),
        ):
            self.assertGreater(np.count_nonzero(mask), 100)
            self.assertGreater(np.median(normals[mask, axis]), .96)
            np.testing.assert_allclose(np.median(channels[mask, :3], axis=0), color, atol=5)

    def planes(self):
        # A moving green foreground in one frame must neither tint the distant plane
        # nor survive two views of free space. Other views contribute red and blue.
        for frame in self.scan["frames"][3:]:
            for name in ("image", "depth", "confidence"):
                (self.source / frame[name]).unlink()
        self.scan["frames"] = self.scan["frames"][:3]
        transform = np.eye(4)
        transform[:3, 3] = [1, 1, .5]
        self.scan["atlas_from_arkit"] = transform.T.flatten().tolist()
        for frame, mm, color in zip(self.scan["frames"], (2000, 2000, 1000), ("red", "blue", "lime"), strict=True):
            frame.update(width=40, height=32, fx=40, fy=40, cx=19.5, cy=15.5,
                         camera_to_world=np.eye(4).flatten().tolist(), depth_width=20, depth_height=16)
            Image.new("RGB", (40, 32), color).save(self.source / frame["image"], quality=98)
            (self.source / frame["depth"]).write_bytes(np.full((16, 20), mm, dtype="<u2").tobytes())
            (self.source / frame["confidence"]).write_bytes(bytes([2])*320)
        self.save()

    def test_zip_color_visibility_and_coordinates(self):
        self.planes()
        stats = build(self.bundle(), self.output)
        manifest, (x, y, z, *_), channels = self.result()
        self.assertEqual(stats["splats"], stats["multi_view_splats"])
        np.testing.assert_allclose([x.min(), x.max(), y.min(), y.max()], [.15, 1.85, .35, 1.65], atol=1e-5)
        np.testing.assert_allclose(z, -1.5, atol=1e-5)
        np.testing.assert_allclose(channels[:, :3].astype(float) - [127, 0, 127], 0, atol=2)
        self.assertEqual(manifest["light_hints"][0]["position"], [-1, 3.4, .5])
        self.assertEqual(manifest["layout"], self.scan["layout"])
        other = self.root / "other.haatlas"
        build(self.source, other)
        self.assertEqual(other.read_bytes(), self.output.read_bytes())
        self.assertLessEqual(build(self.source, self.root / "small.haatlas", max_splats=10)["splats"], 10)
        with self.assertRaises(FileExistsError):
            build(self.source, self.output)

    def test_no_unrequested_metadata_fallback(self):
        for member in (self.source / "frames").iterdir():
            member.unlink()
        self.scan["frames"] = []
        self.save()
        with self.assertRaisesRegex(ValueError, "depth coverage"):
            build(self.source, self.output)
        self.assertFalse(self.output.exists())
        build(self.source, self.output, metadata_only=True)
        manifest, scene = model.unpack(self.output.read_bytes())
        self.assertIsNone(scene)
        self.assertIsNone(manifest["splat"])
        self.assertEqual(manifest["bounds"], {"min": [-4, 0, -2], "max": [4, 2.6, 2]})

    def test_unsafe_paths_and_corrupt_frames(self):
        self.planes()
        frame = self.scan["frames"][0]
        for key, value in (("image", "../p.jpg"), ("cx", float("nan")), ("fx", 0),
                           ("depth_width", 7000), ("camera_to_world", [0]*16), ("width", 41)):
            with self.subTest(key=key), self.assertRaises(ValueError):
                old, frame[key] = frame[key], value
                self.save()
                frame[key] = old
                build(self.source, self.output)
        self.save()
        for key, data in (("image", b"not jpeg"), ("confidence", bytes([3])*320), ("depth", b"\0")):
            path = self.source / frame[key]
            old = path.read_bytes()
            path.write_bytes(data)
            with self.subTest(key=key), self.assertRaises(ValueError):
                build(self.source, self.output)
            path.write_bytes(old)
        archive = self.bundle()
        with zipfile.ZipFile(archive, "a") as z:
            z.writestr("test.hascan/frames/../extra", b"bad")
        with self.assertRaisesRegex(ValueError, "unexpected"):
            build(archive, self.output)
        path = self.source / frame["image"]
        path.unlink()
        path.symlink_to(self.manifest)
        with self.assertRaisesRegex(ValueError, "frame file"):
            build(self.source, self.output)
        self.assertFalse(self.output.exists())
