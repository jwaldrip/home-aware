"""Fuse surface geometry, then revisit each camera to refine color and visibility."""

import numpy as np

from . import model
from .scan import load_frame

# Unnormalized weighted sums: center, normal, two tangent footprints and weight.
BATCH = 65_536
CELL = .025


def _norm(points):
    return np.sqrt(np.einsum("ij,ij->i", points, points))


def _unit(points):
    return points / np.maximum(_norm(points)[:, None], 1e-8)


def _basis(normal):
    """Choose a consistent vertical tangent on walls and a stable axis on floors."""
    x = np.cross([0., 1., 0.], normal).astype(np.float32)
    horizontal = np.abs(normal[:, 1]) > .9
    x[horizontal] = np.cross([0., 0., 1.], normal[horizontal])
    x = _unit(x)
    return x, np.cross(normal, x)


def _intrinsics(frame):
    sx = frame["width"] / frame["depth_width"]
    sy = frame["height"] / frame["depth_height"]
    return (frame["fx"]/sx, frame["fy"]/sy,
            (frame["cx"]+.5)/sx-.5, (frame["cy"]+.5)/sy-.5)


def _surfaces(frame, depth, confidence):
    fx, fy, cx, cy = _intrinsics(frame)
    pose = frame["pose"]
    # Reject holes, low confidence and stencils that bridge a foreground edge.
    good = (depth >= .15) & (depth <= 8) & (confidence > 0)
    v, u = np.nonzero(good[1:-1, 1:-1])
    v, u = v+1, u+1
    d = depth[v, u]
    keep = np.ones(len(d), dtype=bool)
    for dv, du in ((0, -1), (0, 1), (-1, 0), (1, 0)):
        keep &= good[v+dv, u+du] & (np.abs(depth[v+dv, u+du]-d) <= .025 + .04*d)
    v, u, d = v[keep], u[keep], d[keep]
    rays = np.empty((len(d), 3), dtype=np.float32)
    rays[:, 0] = (u-cx)/fx
    rays[:, 1] = (cy-v)/fy
    rays[:, 2] = -1
    rotation = pose[:, :3]
    xyz = (rays * d[:, None]) @ rotation.T + pose[:, 3]
    # Differentiate the full pinhole unprojection, not just the depth image.
    left, right = depth[v, u-1], depth[v, u+1]
    top, bottom = depth[v-1, u], depth[v+1, u]
    dx = rays * ((right-left)*.5)[:, None]
    dx[:, 0] += (right+left)*(.5/fx)
    dy = rays * ((top-bottom)*.5)[:, None]
    dy[:, 1] += (top+bottom)*(.5/fy)
    dx, dy = dx @ rotation.T, dy @ rotation.T
    n = _unit(np.cross(dx, dy))
    view = _unit(pose[:, 3] - xyz)
    cosine = np.einsum("ij,ij->i", view, n)
    keep = (cosine > .12) & (np.max(np.abs(xyz), axis=1) <= 200)
    weight = confidence[v, u] * cosine / (1 + d*d*.1)
    sums = np.empty((len(d), 9), dtype=np.float32)
    sums[:, :3], sums[:, 3:6] = xyz, n
    for j, tangent in enumerate(_basis(n)):
        sums[:, 6+j] = np.hypot(np.einsum("ij,ij->i", tangent, dx), np.einsum("ij,ij->i", tangent, dy))
    sums[:, :8] *= weight[:, None]
    sums[:, 8] = weight
    return sums[keep]


def _merge(rows, cell):
    # Separate opposing surfaces even when a thin wall falls in one cell.
    coord = np.floor(rows[:, :3] / (rows[:, 8:9]*cell)).astype(np.int64)
    axis = np.argmax(np.abs(rows[:, 3:6]), axis=1)
    sign = rows[np.arange(len(rows)), 3+axis] < 0
    key = (((coord[:, 0]*32768 + coord[:, 1])*32768 + coord[:, 2])*6 + axis*2 + sign)
    order = np.argsort(key, kind="stable")
    sorted_keys = key[order]
    starts = np.r_[0, np.flatnonzero(np.diff(sorted_keys)) + 1]
    return np.add.reduceat(rows[order], starts, axis=0)


def _geometry(frames, read, stats, limit):
    pending = []
    cell, count = CELL, 0
    merged = np.empty((0, 9), dtype=np.float32)
    for index, frame in enumerate(frames):
        depth, conf, _ = load_frame(frame, read, color=False)
        rows = _surfaces(frame, depth, conf)
        stats["depth_pixels"] += depth.size
        stats["surface_samples"] += len(rows)
        if len(rows):
            pending.append(rows)
            count += len(rows)
        if count and (count >= model.MAX_SPLATS or index == len(frames)-1):
            merged = _merge(np.concatenate([merged, *pending]), cell)
            pending.clear()
            count = 0
            while len(merged) > limit and cell < .2:
                cell *= 1.5
                merged = _merge(merged, cell)
            if len(merged) > model.MAX_SPLATS:
                best = np.argpartition(-merged[:, 8], model.MAX_SPLATS)[:model.MAX_SPLATS]
                merged = merged[best]
    model.require(len(merged), "depth coverage: no usable surfaces; rescan or use --metadata-only")
    stats["voxel_m"] = round(cell, 5)
    merged[:, :3] /= merged[:, 8:9]
    merged[:, 3:6] = _unit(merged[:, 3:6])
    merged[:, 6:8] /= merged[:, 8:9]
    return merged, cell


def _observe(frame, depth, conf, rgb, rows, votes, cell):
    """Depth-test candidate centers, rejecting both occluders and grazing views."""
    fx, fy, cx, cy = _intrinsics(frame)
    pose = frame["pose"]
    relative = rows[:, :3] - pose[:, 3]
    camera = relative @ pose[:, :3]
    d = -camera[:, 2]
    index = np.flatnonzero(d >= .15)
    u = camera[index, 0] * fx/d[index] + cx
    v = cy - camera[index, 1] * fy/d[index]
    keep = (u >= 0) & (u <= depth.shape[1]-1) & (v >= 0) & (v <= depth.shape[0]-1)
    u, v, index = u[keep], v[keep], index[keep]
    j, i = np.rint(u).astype(int), np.rint(v).astype(int)
    observed, confidence = depth[i, j], conf[i, j]
    residual = observed - d[index]
    tolerance = .018 + .01*observed + cell*.5
    valid = (confidence > 0) & (observed >= .15) & (observed <= 8)
    # A farther measurement contradicts this surface. A nearer one simply hides it.
    votes[index[valid & (residual > tolerance)], 5] += 1
    cosine = -np.einsum("ij,ij->i", _unit(relative[index]), rows[index, 3:6])
    match = valid & (np.abs(residual) <= tolerance) & (cosine > .12)
    ids = index[match]
    w = confidence[match] * cosine[match]**2 / (1 + (residual[match]/tolerance[match])**2)
    x = ((u[match]+.5) * (frame["width"]/frame["depth_width"])).astype(int)
    y = ((v[match]+.5) * (frame["height"]/frame["depth_height"])).astype(int)
    votes[ids, :3] += w[:, None] * rgb[y, x]
    votes[ids, 3] += w
    votes[ids, 4] += 1


def _quaternions(normal):
    """Convert orthonormal tangent bases to wxyz, using the largest component as pivot."""
    (a, d, g), (b, e, h) = (axis.T for axis in _basis(normal))
    c, f, i = normal.T
    diagonal = np.column_stack((1+a+e+i, 1+a-e-i, 1-a+e-i, 1-a-e+i))
    pivot = diagonal.argmax(axis=1)
    q = np.empty_like(diagonal)
    for j, row in enumerate(((diagonal[:, 0], h-f, c-g, d-b), (h-f, diagonal[:, 1], b+d, c+g),
                             (c-g, b+d, diagonal[:, 2], f+h), (d-b, c+g, f+h, diagonal[:, 3]))):
        mask = pivot == j
        q[mask] = np.column_stack([column[mask] for column in row])
    return np.clip(np.rint(128 + 128*_unit(q)), 0, 255).astype(np.uint8)


def reconstruct(frames, read, bounds, limit):
    stats = {"frames": len(frames), "depth_pixels": 0, "surface_samples": 0}
    rows, cell = _geometry(frames, read, stats, limit)
    votes = np.zeros((len(rows), 6), dtype=np.float32)
    for frame in frames:
        depth, conf, rgb = load_frame(frame, read)
        for start in range(0, len(rows), BATCH):
            part = slice(start, start+BATCH)
            _observe(frame, depth, conf, rgb, rows[part], votes[part], cell)
    keep = (votes[:, 3] > 0) & (votes[:, 4] >= votes[:, 5])
    model.require(keep.any(), "multiview visibility: no supported surfaces")
    rows, votes = rows[keep], votes[keep]
    scale = .73 * np.clip(rows[:, 6:8], cell, .35)
    alpha = np.clip((.56 + .12*votes[:, 4]) * votes[:, 4]/(votes[:, 4]+votes[:, 5]), .12, .96)
    priority = alpha * scale[:, 0] * scale[:, 1]
    order = np.argsort(-priority, kind="stable")[:limit]
    stats["multi_view_splats"] = int((votes[order, 4] >= 2).sum())
    stats["splats"] = len(order)
    stats["surface_fraction"] = round(stats["surface_samples"]/stats["depth_pixels"], 5)
    # Lay floats and quantized channels into the same 32-byte records.
    records = np.empty((len(order), 32), dtype=np.uint8)
    geometry = records.view("<f4")
    geometry[:, :3] = rows[order, :3]
    geometry[:, 3:5] = scale[order]
    geometry[:, 5] = np.minimum(.012, .16 * scale[order].min(axis=1))
    records[:, 24:27] = np.clip(np.rint(votes[order, :3]/votes[order, 3:4]), 0, 255)
    records[:, 27] = np.rint(255*alpha[order])
    records[:, 28:32] = _quaternions(rows[order, 3:6])
    bounds["min"] = np.minimum(bounds["min"], geometry[:, :3].min(axis=0)).tolist()
    bounds["max"] = np.maximum(bounds["max"], geometry[:, :3].max(axis=0)).tolist()
    return records.tobytes(), stats
