"""Home Aware Atlas v1. Shared with the offline builder, no HA or imaging imports."""

import hashlib
import io
import json
import math
import re
import stat
import struct
import zipfile
import zlib
from datetime import datetime

MAX_ARCHIVE = 16 << 20
MAX_JSON = 2 << 20
MAX_SPLATS = 400_000
RECORD = struct.Struct("<6f8B")


def require(condition, field):
    if not condition:
        raise ValueError(f"Invalid {field}")


def _unique(pairs):
    obj = dict(pairs)
    require(len(obj) == len(pairs), "duplicate JSON key")
    return obj


def decode(data):
    try:
        return json.loads(data.decode("utf-8"), object_pairs_hook=_unique)
    except (RecursionError, UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError("Invalid JSON") from exc


def fields(obj, keys):
    require(type(obj) is dict and obj.keys() == set(keys.split()), f"fields: expected {keys}")


def items(seq, name, maximum, minimum=0):
    require(type(seq) is list and minimum <= len(seq) <= maximum, name)
    return seq


def number(n, name, low=-200, high=200):
    # Comparing to finite bounds also rejects NaN and infinity, without converting huge ints.
    require(type(n) in (float, int) and low <= n <= high, name)
    return n


def integer(n, name, low, high):
    require(type(n) is int and low <= n <= high, name)
    return n


def vector(seq, name, dimensions=3):
    for n in items(seq, name, dimensions, dimensions):
        number(n, name)
    return seq


def identifier(value):
    require(isinstance(value, str) and re.fullmatch(r"[a-z][a-z0-9_-]{0,31}", value)
            and value != "outside", "id")
    return value


def text(value, name):
    require(isinstance(value, str) and value.strip() and len(value) <= 80
            and value.isprintable()
            and not re.search(r"[<>]|://|www\.|(?:javascript|file|data|mailto):", value, re.I), name)


def _cross(a, b, c):
    return (b[0]-a[0]) * (c[1]-a[1]) - (b[1]-a[1]) * (c[0]-a[0])


def _intersects(a, b, c, d):
    for i in (0, 1):
        if min(a[i], b[i]) > max(c[i], d[i]) or min(c[i], d[i]) > max(a[i], b[i]):
            return False
    return (_cross(a, b, c) * _cross(a, b, d) <= 0
            and _cross(c, d, a) * _cross(c, d, b) <= 0)


def _area(floor):
    for p in items(floor, "floor", 256, 3):
        vector(p, "floor vertex", 2)
    require(len(set(map(tuple, floor))) == len(floor), "repeated floor vertex")
    area = 0
    for i, a in enumerate(floor):
        b, c = floor[i-1], floor[i-2]
        # Adjacent edges may share an endpoint, but must never double back.
        if _cross(a, b, c) == 0:
            require((a[0]-b[0])*(c[0]-b[0]) + (a[1]-b[1])*(c[1]-b[1]) < 0, "floor overlap")
        for j in range(1 if i == len(floor)-1 else 0, i-1):
            require(not _intersects(a, b, floor[j], floor[j-1]), "floor intersection")
        area += _cross(floor[0], b, a)
    require(abs(area) > 1e-6, "floor area")
    return abs(area) / 2


def _positive(n, name, high=400):
    require(number(n, name, 0, high) > 0, name)
    return n


def _layout(layout):
    fields(layout, "rooms walls openings objects")
    ids = set()
    rooms = {}

    def records(group, keys, limit):
        for obj in items(layout[group], group, limit, int(group == "rooms")):
            fields(obj, "id " + keys)
            key = identifier(obj["id"])
            require(key not in ids, "duplicate layout id")
            ids.add(key)
            if "room" in obj:
                require(identifier(obj["room"]) in rooms, "room reference")
            if "height" in obj:
                _positive(obj["height"], "height")
            yield obj

    for r in records("rooms", "name label story elevation floor height area_m2 volume_m3", 64):
        text(r["name"], "name")
        text(r["label"], "label")
        integer(r["story"], "story", -2**31, 2**31-1)
        rooms[r["id"]] = number(r["elevation"], "elevation")
        area = _area(r["floor"])
        for k, expected in (("area_m2", area), ("volume_m3", area * r["height"])):
            value = _positive(r[k], k, 400**3)
            require(math.isclose(value, expected, rel_tol=.02, abs_tol=.01), k)
        for x, z in r["floor"]:
            yield x, r["elevation"], z
            yield x, r["elevation"] + r["height"], z

    for wall in records("walls", "room a b height", 2000):
        require(wall["a"] != wall["b"], "wall length")
        y = rooms[wall["room"]]
        for k in ("a", "b"):
            x, z = vector(wall[k], "wall endpoint", 2)
            yield x, y, z
            yield x, y + wall["height"], z

    for link in records("openings", "kind rooms center normal width height", 512):
        require(link["kind"] in ("window", "opening", "stairs", "door"), "opening kind")
        a, b = items(link["rooms"], "opening rooms", 2, 2)
        require(identifier(a) in rooms and (b == "outside" or identifier(b) in rooms)
                and a != b, "opening endpoints")
        nx, ny, nz = vector(link["normal"], "normal")
        require(ny == 0 and abs(math.hypot(nx, nz)-1) < .001, "normal")
        x, y, z = vector(link["center"], "opening center")
        w = _positive(link["width"], "width") / 2
        for sign in (-1, 1):
            yield x + sign*w*nz, y + sign*link["height"]/2, z - sign*w*nx

    for obj in records("objects", "room category center size yaw_deg", 1024):
        text(obj["category"], "category")
        yaw = math.radians(number(obj["yaw_deg"], "yaw_deg", -360, 360))
        x, y, z = vector(obj["center"], "object center")
        w, h, d = (_positive(n, "size") for n in items(obj["size"], "size", 3, 3))
        dx = (w*abs(math.cos(yaw)) + d*abs(math.sin(yaw))) / 2
        dz = (w*abs(math.sin(yaw)) + d*abs(math.cos(yaw))) / 2
        yield x - dx, y - h/2, z - dz
        yield x + dx, y + h/2, z + dz


def geometry_bounds(model):
    """Validate the fields common to scan and atlas. Return layout and hint extents."""
    require(type(model["synthetic"]) is bool, "synthetic")
    created = model["created"]
    text(created, "created")
    require("T" in created and datetime.fromisoformat(created).tzinfo is not None, "created")
    require(model["north_source"] in ("none", "compass", "user"), "north_source")
    require(number(model["north_deg"], "north_deg", 0, 360) < 360, "north_deg")
    lo, hi = [200]*3, [-200]*3

    def include(point):
        for axis, n in enumerate(point):
            number(n, "geometry extent")
            lo[axis] = min(lo[axis], n)
            hi[axis] = max(hi[axis], n)

    for point in _layout(model["layout"]):
        include(point)
    seen = set()
    for hint in items(model["light_hints"], "light_hints", 256):
        fields(hint, "entity_id position")
        eid = hint["entity_id"]
        require(isinstance(eid, str) and len(eid) <= 255
                and re.fullmatch(r"light\.[a-z0-9]+(?:_[a-z0-9]+)*", eid) and eid not in seen,
                "light hint entity_id")
        seen.add(eid)
        include(vector(hint["position"], "hint position"))
    return {"min": lo, "max": hi}


def _validate(model):
    fields(model, "format version generator synthetic created north_deg north_source bounds layout light_hints splat")
    require(model["format"] == "home-aware-atlas", "format")
    integer(model["version"], "version", 1, 1)
    text(model["generator"], "generator")
    extent = geometry_bounds(model)
    bounds = model["bounds"]
    fields(bounds, "min max")
    lo = vector(bounds["min"], "bounds.min")
    hi = vector(bounds["max"], "bounds.max")
    for i in range(3):
        require(lo[i] < hi[i] and lo[i] <= extent["min"][i] + 1e-5
                and hi[i] >= extent["max"][i] - 1e-5, "bounds")
    desc = model["splat"]
    if desc is not None:
        fields(desc, "file count sha256")
        require(desc["file"] == "scene.splat", "splat file")
        integer(desc["count"], "splat count", 1, MAX_SPLATS)
        require(isinstance(desc["sha256"], str) and re.fullmatch("[a-f0-9]{64}", desc["sha256"]),
                "splat sha256")


def _check_scene(data, model):
    require(hashlib.sha256(data).hexdigest() == model["splat"]["sha256"], "splat checksum")
    lx, ly, lz = model["bounds"]["min"]
    hx, hy, hz = model["bounds"]["max"]
    for x, y, z, sx, sy, sz, _, _, _, alpha, w, qx, qy, qz in RECORD.iter_unpack(data):
        require(lx <= x <= hx and ly <= y <= hy and lz <= z <= hz, "splat position")
        require(0 < sx <= 1 and 0 < sy <= 1 and 0 < sz <= 1 and alpha, "splat size or opacity")
        norm2 = (w-128)**2 + (qx-128)**2 + (qy-128)**2 + (qz-128)**2
        require(126**2 <= norm2 <= 130**2, "splat quaternion")


def check_member(info):
    require(info.orig_filename == info.filename and not info.flag_bits & 1
            and info.compress_type in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)
            and stat.S_IFMT(info.external_attr >> 16) in (0, stat.S_IFREG)
            and not info.external_attr & 0x10, "ZIP member")


def _asset(data, info):
    """Read the exact advertised stream. Reject hidden bytes and under-declared sizes."""
    pos = info.header_offset
    sig, _, flags, method, _, _, crc, size, length, n, extra = struct.unpack_from("<4s5H3I2H", data, pos)
    pos += 30
    require(sig == b"PK\x03\x04" and flags == info.flag_bits and not flags & ~0x806
            and method == info.compress_type and crc == info.CRC and size == info.compress_size
            and length == info.file_size and extra == 0 and data[pos:pos+n] == info.filename.encode(),
            "ZIP local header")
    pos += n
    if method == zipfile.ZIP_STORED:
        require(size == length, "stored ZIP size")
        payload = data[pos:pos+size]
    else:
        stream = zlib.decompressobj(-15)
        payload = stream.decompress(memoryview(data)[pos:pos+size], length+1)
        require(stream.eof and not stream.unused_data, "deflate stream")
    require(len(payload) == length and zlib.crc32(payload) == crc, "ZIP length or CRC")
    return payload


def unpack(data: bytes) -> tuple[dict, bytes | None]:
    """Validate a complete upload before returning either asset. Never extract a path."""
    require(isinstance(data, bytes) and 22 <= len(data) <= MAX_ARCHIVE, "archive size")
    # Bound the central directory *before* ZipFile constructs one object per member.
    sig, disk, start, entries, count, size, offset, comment = struct.unpack_from("<4s4H2IH", data, -22)
    require(sig == b"PK\x05\x06" and disk == start == comment == 0 and 1 <= entries == count <= 2
            and size <= 256 and offset + size == len(data) - 22, "ZIP directory")
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            names = archive.namelist()
            require(len(names) == count and len(set(names)) == count
                    and set(names) in ({"atlas.json"}, {"atlas.json", "scene.splat"}), "archive members")
            pos = 0
            for info in sorted(archive.infolist(), key=lambda i: i.header_offset):
                check_member(info)
                require(info.header_offset == pos and not info.extra and not info.comment
                        and not info.flag_bits & 8, "ZIP member header")
                pos += 30 + len(info.filename) + info.compress_size
            require(pos == offset, "ZIP payload length")
            require(0 < archive.getinfo("atlas.json").file_size <= MAX_JSON, "atlas.json size")
            model = decode(_asset(data, archive.getinfo("atlas.json")))
            _validate(model)
            desc = model["splat"]
            require((desc is not None) == ("scene.splat" in names), "splat declaration")
            if desc is None:
                return model, None
            require(archive.getinfo("scene.splat").file_size == desc["count"] * RECORD.size,
                    "splat length")
            scene = _asset(data, archive.getinfo("scene.splat"))
            _check_scene(scene, model)
            return model, scene
    except (zipfile.BadZipFile, NotImplementedError, zlib.error, EOFError, struct.error) as exc:
        raise ValueError("Invalid Atlas ZIP") from exc
