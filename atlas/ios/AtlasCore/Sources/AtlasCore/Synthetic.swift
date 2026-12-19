import Foundation
import simd

/// A fully synthetic three-capture home used by the simulator example path,
/// tests and fixtures. It contains no household data: geometry, colours and
/// the light entity are invented. Frames are ray-cast from the same geometry,
/// so photos, depth and poses agree exactly.
public enum SyntheticHome {
    public static let wallHeight = 2.6
    public static let imageIntrinsics = CameraIntrinsics(
        width: 320, height: 240, fx: 260, fy: 260, cx: 159.5, cy: 119.5)
    public static let depthWidth = 160
    public static let depthHeight = 120
    public static let lightEntity = "light.synthetic_kitchen"
    public static let lightPosition = SIMD3<Double>(5.25, 2.58, 1.75)

    // MARK: Captures

    public static func captures(epoch: Int = 1) -> [CapturedRoomInput] {
        // Open-plan L: living area (x 0..3.5) and kitchen (x 3.5..7, z 0..3.5).
        let openPlanFloor: [SIMD2<Double>] = [
            [0, 0], [7, 0], [7, 3.5], [3.5, 3.5], [3.5, 6], [0, 6],
        ].map { SIMD2($0[0], $0[1]) }
        var openPlan = room(
            id: "4D0C5E9A-0000-4000-8000-000000000001", epoch: epoch, floor: openPlanFloor,
            name: "Living and kitchen")
        openPlan.surfaces += [
            door(at: SIMD2(1.5, 0), along: SIMD2(1, 0)),  // front door, seen from inside only
            door(at: SIMD2(7, 1.75), along: SIMD2(0, 1)),  // to hallway
            window(at: SIMD2(0, 3.0), along: SIMD2(0, 1)),
            window(at: SIMD2(5.5, 0), along: SIMD2(1, 0)),
        ]
        openPlan.objects = [
            object("sofa", at: SIMD3(1.0, 0.4, 4.2), size: SIMD3(2.0, 0.8, 0.9), yaw: 90),
            object("table", at: SIMD3(5.3, 0.45, 2.2), size: SIMD3(1.4, 0.9, 0.8), yaw: 0),
            object("refrigerator", at: SIMD3(6.6, 0.9, 3.1), size: SIMD3(0.8, 1.8, 0.7), yaw: 180),
        ]
        openPlan.sections = [
            CapturedSection(label: "livingRoom", center: SIMD3(1.75, 0, 1.75), story: 0),
            CapturedSection(label: "kitchen", center: SIMD3(5.25, 0, 1.75), story: 0),
        ]

        let hallFloor: [SIMD2<Double>] = [[7.12, 0], [9.12, 0], [9.12, 6], [7.12, 6]].map {
            SIMD2($0[0], $0[1])
        }
        var hall = room(
            id: "4D0C5E9A-0000-4000-8000-000000000002", epoch: epoch, floor: hallFloor,
            name: "Hallway")
        hall.surfaces += [
            door(at: SIMD2(7.12, 1.75), along: SIMD2(0, 1)),  // pairs with the kitchen side
            door(at: SIMD2(8.1, 6), along: SIMD2(1, 0)),  // to bedroom; bedroom capture misses it
        ]
        hall.sections = [CapturedSection(label: "hallway", center: SIMD3(8.12, 0, 3), story: 0)]

        // Bedroom with a chamfered corner (non-rectangular).
        let bedFloor: [SIMD2<Double>] = [
            [4, 6.12], [9.12, 6.12], [9.12, 9.2], [8.3, 10], [4, 10],
        ].map { SIMD2($0[0], $0[1]) }
        var bedroom = room(
            id: "4D0C5E9A-0000-4000-8000-000000000003", epoch: epoch, floor: bedFloor,
            name: "Bedroom")
        bedroom.surfaces.append(window(at: SIMD2(6, 10), along: SIMD2(1, 0)))
        bedroom.objects = [
            object("bed", at: SIMD3(6.5, 0.3, 8.2), size: SIMD3(1.6, 0.6, 2.0), yaw: 0)
        ]
        bedroom.sections = [CapturedSection(label: "bedroom", center: SIMD3(6.5, 0, 8), story: 0)]
        return [openPlan, hall, bedroom]
    }

    static func room(id: String, epoch: Int, floor: [SIMD2<Double>], name: String)
        -> CapturedRoomInput
    {
        var surfaces: [CapturedSurface] = []
        for i in 0..<floor.count {
            let a = floor[i]
            let b = floor[(i + 1) % floor.count]
            surfaces.append(surface(.wall, from: a, to: b, bottom: 0, height: wallHeight))
        }
        return CapturedRoomInput(
            id: UUID(uuidString: id)!, epoch: epoch, story: 0,
            floor: floor.map { SIMD3($0.x, 0, $0.y) }, surfaces: surfaces, objects: [],
            sections: [], suggestedName: name)
    }

    static func surface(
        _ kind: SurfaceKind, from a: SIMD2<Double>, to b: SIMD2<Double>, bottom: Double,
        height: Double
    ) -> CapturedSurface {
        let d = simd_normalize(b - a)
        let mid = (a + b) / 2
        let t = simd_double4x4(
            SIMD4(d.x, 0, d.y, 0),
            SIMD4(0, 1, 0, 0),
            SIMD4(d.y, 0, -d.x, 0),
            SIMD4(mid.x, bottom + height / 2, mid.y, 1)
        )
        return CapturedSurface(
            kind: kind, transform: t, dimensions: SIMD3(simd_distance(a, b), height, 0))
    }

    static func door(at c: SIMD2<Double>, along d: SIMD2<Double>) -> CapturedSurface {
        surface(.door, from: c - d * 0.45, to: c + d * 0.45, bottom: 0, height: 2.05)
    }

    static func window(at c: SIMD2<Double>, along d: SIMD2<Double>) -> CapturedSurface {
        surface(.window, from: c - d * 0.6, to: c + d * 0.6, bottom: 0.8, height: 1.2)
    }

    static func object(_ category: String, at c: SIMD3<Double>, size: SIMD3<Double>, yaw: Double)
        -> CapturedObject
    {
        var t = Matrix.yawRotation(degrees: yaw)
        t.columns.3 = SIMD4(c.x, c.y, c.z, 1)
        return CapturedObject(category: category, transform: t, dimensions: size)
    }

    // MARK: Cameras

    /// Camera poses walking through every room, eye height 1.5 m.
    public static func cameraPoses() -> [simd_double4x4] {
        let views: [(SIMD3<Double>, SIMD3<Double>)] = [
            (SIMD3(1.0, 1.5, 5.4), SIMD3(2.5, 1.0, 0.5)),
            (SIMD3(2.8, 1.5, 4.8), SIMD3(6.0, 1.0, 1.5)),
            (SIMD3(1.0, 1.5, 0.8), SIMD3(3.0, 0.9, 5.5)),
            (SIMD3(6.2, 1.5, 3.0), SIMD3(4.5, 1.3, 0.2)),
            (SIMD3(4.2, 1.5, 0.8), SIMD3(7.0, 1.0, 2.5)),
            (SIMD3(8.1, 1.5, 0.6), SIMD3(8.1, 1.0, 6.0)),
            (SIMD3(8.1, 1.5, 5.2), SIMD3(7.1, 1.0, 1.0)),
            (SIMD3(8.5, 1.5, 6.8), SIMD3(5.0, 0.8, 9.5)),
            (SIMD3(4.8, 1.5, 9.4), SIMD3(8.5, 0.8, 7.0)),
            // Downward, overlapping and opposing views so floors are seen from
            // several cameras, as a slow real walkthrough would.
            (SIMD3(1.75, 1.6, 1.0), SIMD3(1.75, 0, 3.0)),
            (SIMD3(1.75, 1.6, 5.2), SIMD3(1.75, 0, 2.8)),
            (SIMD3(2.8, 1.6, 3.0), SIMD3(0.5, 0, 3.0)),
            (SIMD3(0.6, 1.6, 3.0), SIMD3(3.0, 0, 3.5)),
            (SIMD3(5.2, 1.6, 3.0), SIMD3(5.2, 0, 0.8)),
            (SIMD3(6.6, 1.6, 0.6), SIMD3(4.2, 0, 2.5)),
            (SIMD3(8.1, 1.6, 1.0), SIMD3(8.1, 0, 3.0)),
            (SIMD3(8.1, 1.6, 5.0), SIMD3(8.1, 0, 3.0)),
            (SIMD3(8.1, 1.6, 3.0), SIMD3(8.1, 0, 0.3)),
            (SIMD3(5.0, 1.6, 7.0), SIMD3(7.5, 0, 9.0)),
            (SIMD3(8.5, 1.6, 9.0), SIMD3(5.5, 0, 7.0)),
            (SIMD3(6.5, 1.6, 6.6), SIMD3(6.5, 0, 9.5)),
            (SIMD3(4.6, 1.6, 9.5), SIMD3(8.0, 0, 6.8)),
        ]
        return views.map { Matrix.lookAt(eye: $0.0, target: $0.1) }
    }

    /// Pose for light identification: under the kitchen, looking up at the fixture.
    public static let identificationPose = Matrix.lookAt(
        eye: SIMD3(4.3, 1.4, 3.0), target: lightPosition)

    // MARK: Rendering

    struct Hit {
        var t: Double
        var color: SIMD3<Double>
        var normal: SIMD3<Double>
        var point: SIMD3<Double>
    }

    struct Scene {
        var floors: [(poly: [SIMD2<Double>], y: Double)] = []
        var quads:
            [(
                origin: SIMD3<Double>, u: SIMD3<Double>, v: SIMD3<Double>, color: SIMD3<Double>,
                kind: SurfaceKind
            )] = []
        var boxes:
            [(
                inverse: simd_double4x4, transform: simd_double4x4, half: SIMD3<Double>,
                color: SIMD3<Double>
            )] = []
    }

    static let scene: Scene = {
        var s = Scene()
        for capture in captures() {
            let poly = capture.floor.map(\.plan)
            s.floors.append((poly, 0))
            for surface in capture.surfaces {
                let (a, b) = surface.planEnds
                let bottom = surface.center.y - surface.dimensions.y / 2
                let color: SIMD3<Double>
                switch surface.kind {
                case .wall: color = SIMD3(0.82, 0.80, 0.76)
                case .door: color = SIMD3(0.45, 0.30, 0.18)
                case .window: color = SIMD3(0.55, 0.72, 0.90)
                case .opening: color = SIMD3(0.3, 0.3, 0.3)
                }
                // Doors and windows sit 1 cm proud of the wall so they win the depth test.
                let n = surface.planNormal ?? .zero
                let offset = surface.kind == .wall ? SIMD2<Double>.zero : n * 0.01
                let towardsInside = Polygon.contains(poly, (a + b) / 2 + n * 0.2) ? offset : -offset
                s.quads.append(
                    (
                        SIMD3(a.x + towardsInside.x, bottom, a.y + towardsInside.y),
                        SIMD3(b.x - a.x, 0, b.y - a.y), SIMD3(0, surface.dimensions.y, 0), color,
                        surface.kind
                    ))
            }
            for object in capture.objects {
                let palette: [String: SIMD3<Double>] = [
                    "sofa": SIMD3(0.25, 0.42, 0.55), "table": SIMD3(0.55, 0.38, 0.22),
                    "refrigerator": SIMD3(0.9, 0.9, 0.92), "bed": SIMD3(0.70, 0.55, 0.62),
                ]
                s.boxes.append(
                    (
                        object.transform.inverse, object.transform, object.dimensions / 2,
                        palette[object.category] ?? SIMD3(0.5, 0.5, 0.5)
                    ))
            }
        }
        return s
    }()

    static func trace(origin o: SIMD3<Double>, direction d: SIMD3<Double>) -> Hit? {
        var best: Hit?
        func consider(_ h: Hit) { if h.t > 1e-4 && h.t < (best?.t ?? .infinity) { best = h } }
        for floor in scene.floors {
            for (y, isCeiling) in [(floor.y, false), (floor.y + wallHeight, true)]
            where abs(d.y) > 1e-9 {
                let t = (y - o.y) / d.y
                let p = o + d * t
                guard t > 0, Polygon.contains(floor.poly, p.plan) else { continue }
                let checker = (Int(floor2(p.x * 2)) + Int(floor2(p.z * 2))) & 1 == 0
                let color =
                    isCeiling
                    ? SIMD3(0.93, 0.93, 0.92)
                    : (checker ? SIMD3(0.62, 0.50, 0.36) : SIMD3(0.55, 0.44, 0.31))
                consider(Hit(t: t, color: color, normal: SIMD3(0, isCeiling ? -1 : 1, 0), point: p))
            }
        }
        for q in scene.quads {
            let n = simd_normalize(simd_cross(q.u, q.v))
            let denom = simd_dot(n, d)
            guard abs(denom) > 1e-9 else { continue }
            let t = simd_dot(q.origin - o, n) / denom
            let p = o + d * t
            let rel = p - q.origin
            let a = simd_dot(rel, q.u) / simd_length_squared(q.u)
            let b = simd_dot(rel, q.v) / simd_length_squared(q.v)
            guard t > 0, (0...1).contains(a), (0...1).contains(b) else { continue }
            var color = q.color
            if q.kind == .wall { color *= 0.92 + 0.08 * sin(p.y * 9) }
            consider(Hit(t: t, color: color, normal: denom < 0 ? n : -n, point: p))
        }
        for box in scene.boxes {
            let lo4 = box.inverse * SIMD4(o.x, o.y, o.z, 1)
            let ld4 = box.inverse * SIMD4(d.x, d.y, d.z, 0)
            let lo = SIMD3(lo4.x, lo4.y, lo4.z)
            let ld = SIMD3(ld4.x, ld4.y, ld4.z)
            var tmin = -Double.infinity
            var tmax = Double.infinity
            var axis = 0
            for i in 0..<3 {
                if abs(ld[i]) < 1e-12 {
                    if abs(lo[i]) > box.half[i] { tmin = .infinity }
                    continue
                }
                var t0 = (-box.half[i] - lo[i]) / ld[i]
                var t1 = (box.half[i] - lo[i]) / ld[i]
                if t0 > t1 { swap(&t0, &t1) }
                if t0 > tmin {
                    tmin = t0
                    axis = i
                }
                tmax = min(tmax, t1)
            }
            guard tmin <= tmax, tmin > 0, tmin.isFinite else { continue }
            var ln = SIMD3<Double>.zero
            ln[axis] = ld[axis] > 0 ? -1 : 1
            let wn4 = box.transform * SIMD4(ln.x, ln.y, ln.z, 0)
            consider(
                Hit(
                    t: tmin, color: box.color, normal: SIMD3(wn4.x, wn4.y, wn4.z),
                    point: o + d * tmin))
        }
        return best
    }

    static func floor2(_ v: Double) -> Double { v.rounded(.down) }

    static func shade(_ hit: Hit, lightOn: Bool) -> SIMD3<Double> {
        let sun = simd_normalize(SIMD3<Double>(0.3, 0.9, 0.4))
        var c = hit.color * (0.55 + 0.35 * max(0, simd_dot(hit.normal, sun)))
        if lightOn {
            let toLight = lightPosition - hit.point
            let dist = simd_length(toLight)
            if dist < 0.16 && hit.normal.y < -0.5 {
                return SIMD3(1, 0.98, 0.9)  // emissive fixture disk on the ceiling
            }
            let lambert = max(0, simd_dot(hit.normal, toLight / dist))
            c += hit.color * SIMD3(1.0, 0.92, 0.75) * (0.9 * lambert / (1 + dist * dist))
        }
        return simd_clamp(c, SIMD3(repeating: 0), SIMD3(repeating: 1))
    }

    public struct RenderedFrame {
        public var rgb: [UInt8]
        public var luminance: [UInt8]
        public var depth: DepthMap
    }

    public static func render(
        pose: simd_double4x4, intrinsics: CameraIntrinsics = imageIntrinsics,
        depthWidth dw: Int = depthWidth, depthHeight dh: Int = depthHeight, lightOn: Bool = false
    ) -> RenderedFrame {
        let projection = Projection(intrinsics: intrinsics, cameraToWorld: pose)
        let eye = Matrix.translation(pose)
        let forward = -SIMD3(pose.columns.2.x, pose.columns.2.y, pose.columns.2.z)
        var rgb = [UInt8](repeating: 0, count: intrinsics.width * intrinsics.height * 3)
        var luminance = [UInt8](repeating: 0, count: intrinsics.width * intrinsics.height)
        for v in 0..<intrinsics.height {
            for u in 0..<intrinsics.width {
                let ray = projection.ray(u: Double(u), v: Double(v))
                let color =
                    trace(origin: eye, direction: ray).map { shade($0, lightOn: lightOn) }
                    ?? SIMD3(0, 0, 0)
                let k = v * intrinsics.width + u
                rgb[k * 3] = UInt8((color.x * 255).rounded())
                rgb[k * 3 + 1] = UInt8((color.y * 255).rounded())
                rgb[k * 3 + 2] = UInt8((color.z * 255).rounded())
                luminance[k] = UInt8(
                    min(255, (0.299 * color.x + 0.587 * color.y + 0.114 * color.z) * 255).rounded())
            }
        }
        var meters = [Float](repeating: 0, count: dw * dh)
        var confidence = [UInt8](repeating: 0, count: dw * dh)
        let placeholder = DepthMap(
            width: dw, height: dh, millimeters: .init(repeating: 0, count: dw * dh),
            confidence: .init(repeating: 0, count: dw * dh))
        for i in 0..<dh {
            for j in 0..<dw {
                let (u, v) = placeholder.imagePixel(
                    column: j, row: i, imageWidth: intrinsics.width, imageHeight: intrinsics.height)
                let ray = projection.ray(u: u, v: v)
                guard let hit = trace(origin: eye, direction: ray) else { continue }
                let k = i * dw + j
                meters[k] = Float(hit.t * simd_dot(ray, forward))
                confidence[k] = abs(simd_dot(hit.normal, ray)) < 0.25 ? 1 : 2
            }
        }
        return RenderedFrame(
            rgb: rgb, luminance: luminance,
            depth: DepthMap(width: dw, height: dh, meters: meters, confidence: confidence))
    }

    // MARK: Staging

    /// Walkthrough frames, rendered once per process (thread-safe lazy static).
    static let walkthrough: [RenderedFrame] = cameraPoses().map { render(pose: $0) }
    static let identificationOff = render(pose: identificationPose, lightOn: false)
    static let identificationOn = render(pose: identificationPose, lightOn: true)

    /// Renders every camera pose into `staging/frames/` and returns the frame records.
    public static func stageFrames(into staging: URL) throws -> [ScanFrame] {
        let frames = staging.appendingPathComponent("frames", isDirectory: true)
        try FileManager.default.createDirectory(at: frames, withIntermediateDirectories: true)
        var out: [ScanFrame] = []
        for (index, pose) in cameraPoses().enumerated() {
            let id = BundleWriter.frameID(index + 1)
            let rendered = walkthrough[index]
            #if canImport(ImageIO)
                guard
                    let jpeg = JPEG.encode(
                        rgb: rendered.rgb, width: imageIntrinsics.width,
                        height: imageIntrinsics.height)
                else {
                    throw ExportError.io("JPEG encoding failed")
                }
            #else
                let jpeg = Data()
            #endif
            try jpeg.write(to: frames.appendingPathComponent("\(id).jpg"))
            try rendered.depth.littleEndianData.write(
                to: frames.appendingPathComponent("\(id).depth"))
            try rendered.depth.confidenceData.write(to: frames.appendingPathComponent("\(id).conf"))
            out.append(
                ScanFrame(
                    id: id, intrinsics: imageIntrinsics, cameraToWorld: pose,
                    depthWidth: depthWidth, depthHeight: depthHeight))
        }
        return out
    }

    /// Off baseline and frames during a simulated on pulse for the fixture.
    /// `jitter` shifts the camera between frames (meters) to exercise rejection.
    public static func identificationFrames(
        baseline: Int = 3, during: Int = 6, onFrames: Range<Int> = 1..<5, jitter: Double = 0
    ) -> (baseline: [LuminanceFrame], during: [LuminanceFrame]) {
        let small = imageIntrinsics
        func frame(_ index: Int, lightOn: Bool) -> LuminanceFrame {
            var pose = identificationPose
            if jitter > 0 { pose.columns.3.x += jitter * Double(index % 3) }
            // Jitter only moves the reported pose: motion is rejected before pixels are compared.
            let r = lightOn ? identificationOn : identificationOff
            return LuminanceFrame(
                intrinsics: small, cameraToWorld: pose, pixels: r.luminance, depth: r.depth)
        }
        let b = (0..<baseline).map { frame($0, lightOn: false) }
        let d = (0..<during).map { frame(baseline + $0, lightOn: onFrames.contains($0)) }
        return (b, d)
    }

    /// A complete synthetic bundle staged under `staging` (frames written there).
    public static func bundle(
        staging: URL, created: Date = Date(timeIntervalSince1970: 1_797_000_000),
        lightHint: Bool = true
    ) throws -> ScanBundle {
        let frames = try stageFrames(into: staging)
        let draft = LayoutBuilder.draft(captures())
        let layout = try LayoutBuilder.finalize(draft, reserved: Set(frames.map(\.id)))
        return ScanBundle(
            synthetic: true, app: "Home Aware Scan (synthetic example)", created: created,
            layout: layout, frames: frames,
            lightHints: lightHint ? [LightHint(entityID: lightEntity, position: lightPosition)] : []
        )
    }
}
