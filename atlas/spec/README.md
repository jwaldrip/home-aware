# From a local scan to Home Aware Atlas

Keep the `.hascan` folder or its ZIP on a private machine. It contains camera images. Import only the resulting `.haatlas` into Home Aware. Even without the original photos, a reconstructed scene can reveal possessions and readable text. The floor plan and light IDs are sensitive too.

## Build locally

Use a source checkout of Home Aware. The converter loads the same Python decoder as the integration, by path. It needs NumPy and Pillow on the computer doing the reconstruction. Home Assistant needs neither for this import.

From the repository root, create a Python 3.14 environment outside the checkout and install the pinned packages. Package installation needs access to the packages or a local cache. Conversion runs offline.

```sh
cd atlas/python
python3.14 -m venv "$HOME/.venvs/home-aware-atlas"
. "$HOME/.venvs/home-aware-atlas/bin/activate"
python -m pip install -r requirements.txt
python -m home_aware_atlas build /private/walk.hascan /private/walk.haatlas
python -m home_aware_atlas validate /private/walk.haatlas
```

Substitute your own paths. A ZIP can replace the input folder. Choose a new output filename outside the input. The converter refuses to replace an existing file. Use `--max-splats 100000` to reduce the record budget, or `--metadata-only` to omit the photo view. A scan without usable depth needs the latter option. If frames are listed, their files must be intact even for a plan-only conversion.

For a reproducible example without a device, from `atlas/python` with the same environment active:

```sh
work=$(mktemp -d)
python -m home_aware_atlas synth "$work/sample.hascan"
python -m home_aware_atlas build "$work/sample.hascan" "$work/sample.haatlas"
python -m home_aware_atlas validate "$work/sample.haatlas"
python -m unittest discover -s tests -v
```

The example has two rooms, a common door, a window, a sofa, a counter and a proposed light. The CLI prints JSON. Check `rooms`, `splats` and `bounds` before importing. A validation error exits nonzero. The embedded SHA-256 detects a mismatch between the manifest and scene. It does not establish authorship.

## What the builder measures

The layout comes from the scanner. The builder applies the supplied poses to calibrated depth samples, estimates tangent planes with neighboring measurements, and fuses weighted observations in spatial cells. It drops missing and low-confidence samples, depths outside 0.15 to 8 m, steep grazing angles and stencils across depth jumps. The initial cell width is 0.025 m. It grows under the record budget. A second pass projects the candidates into each camera. Nearer surfaces hide a candidate. Repeated observations of free space count against it. Matching views contribute color by confidence, angle and depth agreement. Support affects opacity. The two tangent footprints and a thinner normal give each Gaussian its shape.

`surface_fraction` is the fraction of input depth pixels that contributed surface samples before merging. `multi_view_splats` counts exported centers supported by at least two frames. Neither measures the percentage of the home captured. Missing sides, moving objects, reflections, bad calibration and drift can cause holes or doubled edges. This method relies on registered RGB-D views and estimates no camera poses. It does not train a neural scene or fill unseen surfaces. For gaps, capture overlapping views from different positions and rebuild. Check dimensions against the space before relying on them.

## Coordinates and layout, version 1

Use UTF-8 JSON with exact fields and unique keys, finite numbers, meters and degrees. The right-handed frame has +Y up. Plan points are `[x,z]`. Positions and sizes are triples. Matrices have 16 column-major numbers and describe rigid transforms. Absolute coordinates and extents cannot exceed 200 m per axis. `north_deg` in `[0,360)` gives the compass bearing of local -Z. `north_source` is `none`, `compass` or `user`. For an outward window normal `[nx,0,nz]`, add `atan2(nx,-nz)` in degrees to the bearing and wrap to 360. A north reading still needs user confirmation before solar decisions.

IDs match `^[a-z][a-z0-9_-]{0,31}$`; reserve `outside`. Layout IDs are unique across all four lists. Use nonempty printable plain text up to 80 characters for names, labels, categories, app and generator. Omit markup and URLs. `created` is an ISO 8601 date and time with `T` and a time zone. `synthetic` is a boolean. `light_hints` contains at most 256 records with `entity_id` (a unique `light.*` entity) and `position` (a triple). A hint proposes a mapping. Import grants no control permission.

Both JSON files have a `layout` object with these required arrays. Empty arrays are allowed except for `rooms`.

| Array | Limit | Fields per record |
| --- | ---: | --- |
| `rooms` | 64 | `id`, `name`, `label`, `story` (signed 32-bit integer), `elevation` (base Y), `floor`, `height`, `area_m2`, `volume_m3` |
| `walls` | 2000 | `id`, `room` (room ID), `a`, `b` (distinct plan points), `height` |
| `openings` | 512 | `id`, `kind` (`door`, `opening`, `window` or `stairs`), `rooms` (two distinct endpoints, first a room ID, second a room ID or `outside`), `center`, `normal` (horizontal unit vector out of the first room), `width`, `height` |
| `objects` | 1024 | `id`, `room`, `category`, `center`, `size` (width, height, depth), `yaw_deg` (right-handed about +Y, -360 to 360) |

`floor` is a simple polygon of 3 to 256 plan points in either winding. The closing edge is implicit. Area comes from the polygon. Volume is area times room height. Allow for rounding within 2% or 0.01 in the respective units. All dimensions, areas and volumes are positive.

## `.hascan` input

Supply a directory, a ZIP with files at its root or a ZIP with a single `<name>.hascan/` directory. Use regular files, stored or deflated. Do not add unrelated files, links, archive comments or encryption. Keep both compressed and expanded sizes at or below 2 GiB. The root contains `scan.json` (up to 4 MiB) and the referenced files under `frames/`.

`scan.json` keys: `format` (`home-aware-scan`), `version` (integer `1`), `synthetic`, `app`, `created`, `north_deg`, `north_source`, `atlas_from_arkit`, `layout`, `frames`, `light_hints`. The layout already uses Atlas coordinates. Poses and hints use the shared ARKit frame. Apply `atlas_from_arkit` once to move them into Atlas. Do not join independent scans by assuming their origins coincide.

`frames` holds up to 500 records. Each has a unique `id` and these fields:

| Fields | Meaning |
| --- | --- |
| `image`, `width`, `height` | `frames/<id>.jpg`, RGB JPEG in unrotated sensor orientation. At most 24 million pixels and 32 MiB. |
| `fx`, `fy`, `cx`, `cy` | Focal lengths and principal point in image pixels, origin at the upper left. |
| `camera_to_world` | Camera pose in ARKit coordinates. The camera looks along -Z with +Y up. |
| `depth`, `depth_width`, `depth_height` | `frames/<id>.depth`, row-major little-endian uint16 axial depth in millimeters. Zero means invalid. At most one million samples. |
| `confidence` | `frames/<id>.conf`, row-major uint8 per depth sample: 0 low, 1 medium, 2 high. |

Depth and color share a field of view. Each dimension is 3 to 8192 pixels, with depth no larger than color. Depth column `j`, row `i` map to `u=(j+.5)*width/depth_width-.5` and `v=(i+.5)*height/depth_height-.5`. With depth `d` in meters the camera point is `[(u-cx)*d/fx, (cy-v)*d/fy, -d]`.

## `.haatlas` output

A ZIP up to 16 MiB contains exactly `atlas.json` (up to 2 MiB) and, when declared, `scene.splat`. Use stored or deflated regular files with known lengths in local headers, no data descriptors, extra fields, comments, padding, duplicate names or other members. No raw images, depth files or camera poses travel in the archive.

`atlas.json` keys: `format` (`home-aware-atlas`), `version` (integer `1`), `synthetic`, `generator`, `created`, `north_deg`, `north_source`, `bounds`, `layout`, `light_hints`, `splat`. All positions now use Atlas coordinates. `bounds` has `min` and `max` triples enclosing the layout, hints and splat centers. `splat` is `null` for a plan alone. Otherwise it contains `file` (`scene.splat`), `count` (1 to 400000) and `sha256` (64 lowercase hex digits of the uncompressed file).

`scene.splat` consists of `count` little-endian 32-byte records, ordered by decreasing opacity times tangent area. Python struct format: `<6f8B`.

| Offset | Type | Value |
| ---: | --- | --- |
| 0 | 3 float32 | Center x, y, z |
| 12 | 3 float32 | Local standard deviations sx, sy, sz in meters, each positive and at most 1. Local z is the thin axis pointing toward the observer. |
| 24 | 4 uint8 | Unpremultiplied red, green, blue, alpha. Alpha is nonzero. |
| 28 | 4 uint8 | Unit quaternion w, x, y, z rotating local axes into world axes. Encode each component as `clamp(round(128 + 128*q), 0, 255)`. Subtract 128 and normalize before use. |
