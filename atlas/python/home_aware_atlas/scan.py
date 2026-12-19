"""Read one calibrated frame at a time, directly from disk or ZIP."""

import io
import re
import stat
import struct
import zipfile
from contextlib import contextmanager
from pathlib import Path

import numpy as np
from PIL import Image

from . import model

require = model.require
MAX_FRAMES = 500
MAX_SCAN = 2 << 30
MAX_JPEG = 32 << 20


def _folder(root):
    names = set()
    total = 0
    for path in root.iterdir():
        if path.name == "frames" and not path.is_symlink() and path.is_dir():
            for member in path.iterdir():
                info = member.lstat()
                require(stat.S_ISREG(info.st_mode), "frame file")
                total += info.st_size
                names.add("frames/" + member.name)
                require(len(names) <= 3*MAX_FRAMES+1, "file count")
        else:
            info = path.lstat()
            require(path.name == "scan.json" and stat.S_ISREG(info.st_mode), "scan file")
            total += info.st_size
            names.add(path.name)
    require(total <= MAX_SCAN, "scan size")

    def read(name, limit):
        with (root / name).open("rb") as f:
            require(0 < (root / name).stat().st_size <= limit, "file size")
            data = f.read(limit + 1)
            require(len(data) <= limit, "file size")
            return data

    return names, read


def _archive(archive):
    names = set()
    members = archive.infolist()
    manifests = [m.filename for m in members if re.fullmatch(r"(?:[^/\\:]+\.hascan/)?scan\.json", m.filename)]
    require(len(manifests) == 1, "scan root")
    prefix = manifests[0].removesuffix("scan.json")
    require(len({m.filename for m in members}) == len(members), "duplicate ZIP name")
    require(sum(m.file_size for m in members) <= MAX_SCAN, "expanded scan size")
    for info in members:
        require(info.filename.startswith(prefix) and info.filename == info.orig_filename, "ZIP path")
        name = info.filename[len(prefix):]
        if info.is_dir():
            require(name in ("", "frames/") and info.file_size == 0
                    and stat.S_IFMT(info.external_attr >> 16) in (0, stat.S_IFDIR), "ZIP directory")
        else:
            model.check_member(info)
            names.add(name)

    def read(name, limit):
        info = archive.getinfo(prefix + name)
        require(0 < info.file_size <= limit, "file size")
        with archive.open(info) as stream:
            payload = stream.read(info.file_size)
        require(len(payload) == info.file_size, "truncated ZIP asset")
        return payload

    return names, read


@contextmanager
def _source(root):
    require(not root.is_symlink(), "scan symlink")
    if root.is_dir():
        yield _folder(root)
        return
    require(root.is_file() and 22 <= root.stat().st_size <= MAX_SCAN, "scan ZIP size")
    with root.open("rb") as f:
        f.seek(-22, 2)
        sig, disk, start, entries, count, size, offset, comment = struct.unpack("<4s4H2IH", f.read(22))
        require(sig == b"PK\x05\x06" and disk == start == comment == 0
                and 1 <= entries == count <= 3*MAX_FRAMES+3 and size <= 1 << 20
                and offset + size == f.tell()-22, "scan ZIP directory")
        with zipfile.ZipFile(f) as archive:
            require(len(archive.infolist()) == count, "ZIP count")
            yield _archive(archive)


def _pose(values):
    model.vector(values, "matrix", 16)
    matrix = np.array(values, dtype=np.float64).reshape((4, 4), order="F")
    rotation = matrix[:3, :3]
    require(np.allclose(matrix[3], [0, 0, 0, 1], atol=1e-6)
            and np.allclose(rotation.T @ rotation, np.eye(3), atol=.001)
            and np.linalg.det(rotation) > 0, "rigid pose")
    return matrix


def _frame(frame, transform, expected):
    model.fields(frame, "id image width height fx fy cx cy camera_to_world depth depth_width depth_height confidence")
    key = model.identifier(frame["id"])
    for field, ext in (("image", "jpg"), ("depth", "depth"), ("confidence", "conf")):
        filename = f"frames/{key}.{ext}"
        require(frame[field] == filename and filename not in expected, "frame path or duplicate id")
        expected.add(filename)
    w, h, dw, dh = (model.integer(frame[k], k, 3, 8192)
                    for k in ("width", "height", "depth_width", "depth_height"))
    require(w*h <= 24_000_000 and dw*dh <= 1_000_000 and dw <= w and dh <= h, "frame dimensions")
    for length, focal, center in ((w, "fx", "cx"), (h, "fy", "cy")):
        model.number(frame[focal], focal, 1, 100_000)
        model.number(frame[center], center, 0, length)
    frame["pose"] = (transform @ _pose(frame["camera_to_world"]))[:3].astype(np.float32)


@contextmanager
def open_scan(root: Path):
    with _source(root) as (names, read):
        require("scan.json" in names, "missing scan.json")
        scan = model.decode(read("scan.json", 4 << 20))
        model.fields(scan, "format version synthetic app created north_deg north_source atlas_from_arkit layout frames light_hints")
        require(scan["format"] == "home-aware-scan", "format")
        model.integer(scan["version"], "version", 1, 1)
        model.text(scan["app"], "app")
        transform = _pose(scan["atlas_from_arkit"])
        bounds = model.geometry_bounds(scan)
        if scan["light_hints"]:
            for hint in scan["light_hints"]:
                hint["position"] = (transform[:3] @ [*hint["position"], 1]).tolist()
            bounds = model.geometry_bounds(scan)
        expected = {"scan.json"}
        for frame in model.items(scan["frames"], "frames", MAX_FRAMES):
            _frame(frame, transform, expected)
        require(names == expected, "missing or unexpected scan members")
        yield scan, bounds, read


def load_frame(frame, read, *, color=True):
    shape = frame["depth_height"], frame["depth_width"]
    pixels = shape[0] * shape[1]
    depth = read(frame["depth"], pixels*2)
    confidence = read(frame["confidence"], pixels)
    require(len(depth) == pixels*2 and len(confidence) == pixels, "depth or confidence length")
    depth = np.frombuffer(depth, dtype="<u2").reshape(shape).astype(np.float32) * .001
    confidence = np.frombuffer(confidence, dtype=np.uint8).reshape(shape)
    require(confidence.max() <= 2, "confidence code")
    if not color:
        return depth, confidence, None
    data = read(frame["image"], MAX_JPEG)
    require(data.endswith(b"\xff\xd9"), "JPEG end marker")
    with Image.open(io.BytesIO(data), formats=["JPEG"]) as image:
        require(image.size == (frame["width"], frame["height"]) and image.mode == "RGB", "JPEG geometry or mode")
        rgb = np.asarray(image)
    return depth, confidence, rgb
