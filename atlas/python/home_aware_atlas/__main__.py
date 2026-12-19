"""Local Home Aware scan to Atlas converter."""

import argparse
import hashlib
import io
import json
import os
import struct
import zipfile
import zlib
from pathlib import Path

from PIL import Image

from . import model
from .fusion import reconstruct
from .scan import load_frame, open_scan
from .synthetic import synth


def build(source, output, *, metadata_only=False, max_splats=model.MAX_SPLATS):
    model.integer(max_splats, "max_splats", 1, model.MAX_SPLATS)
    model.require(not output.resolve().is_relative_to(source.resolve()), "output inside scan")
    with open_scan(source) as (scan, bounds, read):
        manifest = {k: scan[k] for k in ("synthetic", "created", "north_deg", "north_source", "layout", "light_hints")}
        manifest.update(format="home-aware-atlas", version=1, generator="Home Aware Atlas 1",
                        bounds=bounds, splat=None)
        frames = scan["frames"]
        if metadata_only:
            for frame in frames:
                load_frame(frame, read)
            scene = None
            stats = {"frames": len(frames), "splats": 0}
        else:
            scene, stats = reconstruct(frames, read, bounds, max_splats)
            manifest["splat"] = dict(file="scene.splat", count=stats["splats"], sha256=hashlib.sha256(scene).hexdigest())
    payload = json.dumps(manifest, allow_nan=False, ensure_ascii=False, separators=(",", ":")).encode()
    model.require(len(payload) <= model.MAX_JSON, "atlas.json size")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as archive:
        archive.writestr(zipfile.ZipInfo("atlas.json"), payload, compress_type=zipfile.ZIP_DEFLATED)
        if scene is not None:
            archive.writestr(zipfile.ZipInfo("scene.splat"), scene)
    data = buf.getvalue()
    model.unpack(data)
    with output.open("xb") as f:
        os.fchmod(f.fileno(), 0o600)
        f.write(data)
    return dict(stats, synthetic=manifest["synthetic"], bounds=bounds, bytes=len(data))


def validate(path):
    model.require(path.is_file() and path.stat().st_size <= model.MAX_ARCHIVE, "archive size")
    with path.open("rb") as f:
        manifest, scene = model.unpack(f.read(model.MAX_ARCHIVE+1))
    return dict(synthetic=manifest["synthetic"], rooms=len(manifest["layout"]["rooms"]),
                splats=0 if scene is None else manifest["splat"]["count"], bounds=manifest["bounds"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    generate = commands.add_parser("synth", help="write a synthetic walkthrough to a new folder")
    generate.add_argument("folder", type=Path)
    convert = commands.add_parser("build", help="convert a .hascan folder or ZIP into a new .haatlas")
    convert.add_argument("source", type=Path)
    convert.add_argument("output", type=Path)
    options = convert.add_mutually_exclusive_group()
    options.add_argument("--metadata-only", action="store_true", help="omit the photographic scene")
    options.add_argument("--max-splats", type=int, default=model.MAX_SPLATS, help="limit output to 1..400000 Gaussians")
    check = commands.add_parser("validate", help="check an Atlas using the integration's decoder")
    check.add_argument("path", type=Path)
    args = vars(parser.parse_args())
    command = args.pop("command")
    try:
        if command == "synth":
            stats = synth(args["folder"])
        elif command == "build":
            stats = build(**args)
        else:
            stats = validate(args["path"])
    except (OSError, ValueError, Image.DecompressionBombError, zipfile.BadZipFile,
            NotImplementedError, zlib.error, EOFError, struct.error) as exc:
        parser.error(str(exc))
    print(json.dumps(stats, sort_keys=True))


if __name__ == "__main__":
    main()
