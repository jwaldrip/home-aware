"""A deterministic two-room calibration scene. All imagery comes from ray/box intersections."""

import json
import math

import numpy as np
from PIL import Image


def _layout():
    rooms, walls = [], []
    for key, name, x in (("living", "Living Room", -4), ("kitchen", "Kitchen", 0)):
        floor = [[x, -2], [x+4, -2], [x+4, 2], [x, 2]]
        rooms.append(dict(id=key, name=name, label=key, story=0, elevation=0, floor=floor,
                          height=2.6, area_m2=16, volume_m3=41.6))
        for i, a in enumerate(floor):
            walls.append(dict(id=f"wall_{key}_{i}", room=key, a=a, b=floor[(i+1)%4], height=2.6))
    openings = [dict(id="door", kind="door", rooms=["living", "kitchen"], center=[0, 1.05, 0],
                     normal=[1, 0, 0], width=1.2, height=2.1),
                dict(id="window", kind="window", rooms=["living", "outside"], center=[-2, 1.5, -2],
                     normal=[0, 0, -1], width=2, height=1.2)]
    objects = [dict(id="sofa", room="living", category="sofa", center=[-3.45, .36, 0],
                    size=[.9, .72, 2.25], yaw_deg=0),
               dict(id="counter", room="kitchen", category="cabinet", center=[2, .45, -1.6],
                    size=[3, .9, .8], yaw_deg=0)]
    return dict(rooms=rooms, walls=walls, openings=openings, objects=objects)


def _render(pose, w, h, focal, layout):
    v, u = np.indices((h, w), dtype=np.float32)
    rays = np.stack(((u+.5-w/2)/focal, (h/2-v-.5)/focal, -np.ones_like(u)), axis=-1)
    rays = rays @ pose[:3, :3].T
    origin = pose[:3, 3]
    depth = np.full((h, w), 20., dtype=np.float32)
    image = np.zeros((h, w, 3), dtype=np.uint8)
    inverse = 1 / np.where(rays == 0, 1e-9, rays)

    def box(lo, hi, color):
        a = (np.asarray(lo, dtype=np.float32) - origin) * inverse
        b = (np.asarray(hi, dtype=np.float32) - origin) * inverse
        near = np.minimum(a, b).max(axis=2)
        hit = (near > 0) & (near <= np.maximum(a, b).min(axis=2)) & (near < depth)
        depth[hit] = near[hit]
        image[hit] = color

    box([-4, -.1, -2], [4, 0, 2], [193, 147, 93])
    x = origin[0] + depth*rays[:, :, 0]
    z = origin[2] + depth*rays[:, :, 2]
    image[(depth < 20) & (x >= 0)] = [172, 194, 187]
    image[(depth < 20) & ((np.floor(x*2)+np.floor(z*2)) % 2 == 0)] -= 23
    box([-4.1, 0, -2], [-4, 2.6, 2], [229, 202, 155])
    box([4, 0, -2], [4.1, 2.6, 2], [91, 136, 119])
    box([-4, 0, -2.1], [4, 2.6, -2], [243, 232, 211])
    box([-4, 0, 2], [4, 2.6, 2.1], [205, 159, 125])
    box([-.03, 0, -2], [.03, 2.6, -.6], [162, 118, 79])
    box([-.03, 0, .6], [.03, 2.6, 2], [162, 118, 79])
    box([-.03, 2.1, -.6], [.03, 2.6, .6], [162, 118, 79])
    box([-3, .9, -2], [-1, 2.1, -1.99], [105, 183, 219])
    for obj, color in zip(layout["objects"], ([45, 86, 155], [167, 69, 45]), strict=True):
        center, half = np.asarray(obj["center"]), np.asarray(obj["size"]) / 2
        box(center-half, center+half, color)
    depth[depth == 20] = 0
    return np.rint(depth*1000).astype("<u2"), image


def synth(root):
    root.mkdir(mode=0o700)
    (root / "frames").mkdir()
    layout = _layout()
    frames = []
    for center in (-2, 2):
        for angle in range(0, 360, 45):
            yaw, pitch = math.radians(angle), math.radians(23)
            right = np.array([math.cos(yaw), 0, -math.sin(yaw)])
            forward = np.array([-math.sin(yaw)*math.cos(pitch), -math.sin(pitch), -math.cos(yaw)*math.cos(pitch)])
            pose = np.eye(4, dtype=np.float32)
            pose[:3, :3] = np.column_stack((right, np.cross(right, forward), -forward))
            pose[:3, 3] = [center, 1.48, 0] - forward*.6
            key = f"f{len(frames):03}"
            w, h, focal = 128, 96, 70
            depth, rgb = _render(pose, w, h, focal, layout)
            base = f"frames/{key}"
            Image.fromarray(rgb).save(root / f"{base}.jpg", quality=96, subsampling=0)
            (root / f"{base}.depth").write_bytes(depth.tobytes())
            (root / f"{base}.conf").write_bytes(np.where(depth, 2, 0).astype(np.uint8).tobytes())
            frames.append(dict(id=key, image=f"{base}.jpg", width=w, height=h, fx=focal, fy=focal,
                               cx=(w-1)/2, cy=(h-1)/2, camera_to_world=pose.T.flatten().tolist(),
                               depth=f"{base}.depth", depth_width=w, depth_height=h, confidence=f"{base}.conf"))
    scan = dict(format="home-aware-scan", version=1, synthetic=True, app="Home Aware synthetic",
                created="2026-01-01T00:00:00Z", north_deg=0, north_source="none",
                atlas_from_arkit=np.eye(4).flatten().tolist(), layout=layout, frames=frames,
                light_hints=[dict(entity_id="light.living_room", position=[-2, 2.4, 0])])
    (root / "scan.json").write_text(json.dumps(scan), encoding="utf-8")
    return {"synthetic": True, "frames": len(frames)}
