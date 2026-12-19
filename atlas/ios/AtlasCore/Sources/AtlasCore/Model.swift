import Foundation
import simd

/// The `scan.json` document of a `.hascan` export, with the exact keys of the
/// Home Aware scan contract (format `home-aware-scan`, version 1).
///
/// Units are meters and degrees. The layout is in Atlas coordinates; frames and
/// light hints are in the raw ARKit world frame. `atlasFromARKit` maps the
/// second onto the first and is identity for this app.
public struct ScanBundle: Codable, Equatable, Sendable {
    public var format: String = "home-aware-scan"
    public var version: Int = 1
    public var synthetic: Bool
    public var app: String
    public var created: String
    public var northDeg: Double
    public var northSource: NorthSource
    public var atlasFromARKit: [Double]
    public var layout: ScanLayout
    public var frames: [ScanFrame]
    public var lightHints: [LightHint]

    enum CodingKeys: String, CodingKey {
        case format, version, synthetic, app, created
        case northDeg = "north_deg"
        case northSource = "north_source"
        case atlasFromARKit = "atlas_from_arkit"
        case layout, frames
        case lightHints = "light_hints"
    }

    public init(
        synthetic: Bool,
        app: String,
        created: Date,
        northDeg: Double = 0,
        northSource: NorthSource = .none,
        atlasFromARKit: simd_double4x4 = matrix_identity_double4x4,
        layout: ScanLayout,
        frames: [ScanFrame],
        lightHints: [LightHint]
    ) {
        self.synthetic = synthetic
        self.app = app
        self.created = ScanBundle.timestamp(created)
        self.northDeg = Rounding.angle(northDeg)
        self.northSource = northSource
        self.atlasFromARKit = Matrix.columnMajor(atlasFromARKit)
        self.layout = layout
        self.frames = frames
        self.lightHints = lightHints
    }

    /// ISO 8601 date and time in UTC with an explicit `Z` zone.
    public static func timestamp(_ date: Date) -> String {
        let formatter = ISO8601DateFormatter()
        formatter.formatOptions = [.withInternetDateTime]
        formatter.timeZone = TimeZone(identifier: "UTC")
        return formatter.string(from: date)
    }
}

/// Where `north_deg` came from. Only `user` (an explicit confirmation) allows
/// solar reasoning downstream.
public enum NorthSource: String, Codable, Sendable {
    case none, compass, user
}

public struct ScanLayout: Codable, Equatable, Sendable {
    public var rooms: [LayoutRoom]
    public var walls: [LayoutWall]
    public var openings: [LayoutOpening]
    public var objects: [LayoutObject]

    public init(
        rooms: [LayoutRoom] = [], walls: [LayoutWall] = [], openings: [LayoutOpening] = [],
        objects: [LayoutObject] = []
    ) {
        self.rooms = rooms
        self.walls = walls
        self.openings = openings
        self.objects = objects
    }
}

public struct LayoutRoom: Codable, Equatable, Sendable {
    public var id: String
    public var name: String
    public var label: String
    public var story: Int
    public var elevation: Double
    /// Simple polygon of `[x, z]` points, implicit closing segment, either winding.
    public var floor: [[Double]]
    public var height: Double
    public var areaM2: Double
    public var volumeM3: Double

    enum CodingKeys: String, CodingKey {
        case id, name, label, story, elevation, floor, height
        case areaM2 = "area_m2"
        case volumeM3 = "volume_m3"
    }

    public init(
        id: String, name: String, label: String, story: Int, elevation: Double,
        floor: [SIMD2<Double>], height: Double
    ) {
        self.id = id
        self.name = name
        self.label = label
        self.story = story
        self.elevation = Rounding.meters(elevation)
        self.floor = floor.map { [Rounding.meters($0.x), Rounding.meters($0.y)] }
        self.height = Rounding.meters(height)
        let area = Polygon.area(floor)
        self.areaM2 = Rounding.meters(area)
        self.volumeM3 = Rounding.meters(area * height)
    }

    public var floorPoints: [SIMD2<Double>] { floor.map { SIMD2($0[0], $0[1]) } }
}

public struct LayoutWall: Codable, Equatable, Sendable {
    public var id: String
    public var room: String
    public var a: [Double]
    public var b: [Double]
    public var height: Double

    public init(id: String, room: String, a: SIMD2<Double>, b: SIMD2<Double>, height: Double) {
        self.id = id
        self.room = room
        self.a = [Rounding.meters(a.x), Rounding.meters(a.y)]
        self.b = [Rounding.meters(b.x), Rounding.meters(b.y)]
        self.height = Rounding.meters(height)
    }
}

public enum OpeningKind: String, Codable, Sendable, CaseIterable {
    case door, opening, window, stairs
}

public struct LayoutOpening: Codable, Equatable, Sendable {
    public static let outside = "outside"

    public var id: String
    public var kind: OpeningKind
    /// `[roomID, roomID]` or `[roomID, "outside"]`.
    public var rooms: [String]
    public var center: [Double]
    /// Horizontal unit vector pointing out of `rooms[0]`.
    public var normal: [Double]
    public var width: Double
    public var height: Double

    public init(
        id: String, kind: OpeningKind, rooms: [String], center: SIMD3<Double>,
        normal: SIMD2<Double>, width: Double, height: Double
    ) {
        self.id = id
        self.kind = kind
        self.rooms = rooms
        self.center = Rounding.point(center)
        let n = simd_length(normal) > 0 ? simd_normalize(normal) : SIMD2(0, -1)
        self.normal = [Rounding.unit(n.x), 0, Rounding.unit(n.y)]
        self.width = Rounding.meters(width)
        self.height = Rounding.meters(height)
    }
}

public struct LayoutObject: Codable, Equatable, Sendable {
    public var id: String
    public var room: String
    public var category: String
    public var center: [Double]
    /// `[w, h, d]`: extent along the object's local X, Y and Z.
    public var size: [Double]
    /// Right-handed rotation about +Y; local +X maps to `(cos, 0, -sin)`.
    public var yawDeg: Double

    enum CodingKeys: String, CodingKey {
        case id, room, category, center, size
        case yawDeg = "yaw_deg"
    }

    public init(
        id: String, room: String, category: String, center: SIMD3<Double>, size: SIMD3<Double>,
        yawDeg: Double
    ) {
        self.id = id
        self.room = room
        self.category = category
        self.center = Rounding.point(center)
        self.size = Rounding.point(size)
        self.yawDeg = Rounding.angle(yawDeg)
    }
}

public struct ScanFrame: Codable, Equatable, Sendable {
    public var id: String
    public var image: String
    public var width: Int
    public var height: Int
    public var fx: Double
    public var fy: Double
    public var cx: Double
    public var cy: Double
    /// Column-major 4x4, camera looks down -Z with +Y up.
    public var cameraToWorld: [Double]
    public var depth: String
    public var depthWidth: Int
    public var depthHeight: Int
    public var confidence: String

    enum CodingKeys: String, CodingKey {
        case id, image, width, height, fx, fy, cx, cy
        case cameraToWorld = "camera_to_world"
        case depth
        case depthWidth = "depth_width"
        case depthHeight = "depth_height"
        case confidence
    }

    public init(
        id: String, intrinsics: CameraIntrinsics, cameraToWorld: simd_double4x4, depthWidth: Int,
        depthHeight: Int
    ) {
        self.id = id
        self.image = "frames/\(id).jpg"
        self.width = intrinsics.width
        self.height = intrinsics.height
        self.fx = Rounding.pixels(intrinsics.fx)
        self.fy = Rounding.pixels(intrinsics.fy)
        self.cx = Rounding.pixels(intrinsics.cx)
        self.cy = Rounding.pixels(intrinsics.cy)
        self.cameraToWorld = Matrix.columnMajor(cameraToWorld).map(Rounding.matrix)
        self.depth = "frames/\(id).depth"
        self.depthWidth = depthWidth
        self.depthHeight = depthHeight
        self.confidence = "frames/\(id).conf"
    }

    public var intrinsics: CameraIntrinsics {
        CameraIntrinsics(width: width, height: height, fx: fx, fy: fy, cx: cx, cy: cy)
    }

    public var pose: simd_double4x4 { Matrix.fromColumnMajor(cameraToWorld) }
}

public struct LightHint: Codable, Equatable, Sendable {
    public var entityID: String
    public var position: [Double]

    enum CodingKeys: String, CodingKey {
        case entityID = "entity_id"
        case position
    }

    public init(entityID: String, position: SIMD3<Double>) {
        self.entityID = entityID
        self.position = Rounding.point(position)
    }
}

/// Fixed precision so exports are stable and free of float noise.
public enum Rounding {
    static func round(_ value: Double, _ scale: Double) -> Double {
        guard value.isFinite else { return 0 }
        let r = (value * scale).rounded() / scale
        return r == 0 ? 0 : r
    }
    public static func meters(_ v: Double) -> Double { round(v, 10_000) }
    public static func unit(_ v: Double) -> Double { round(v, 1_000_000) }
    public static func pixels(_ v: Double) -> Double { round(v, 1_000) }
    public static func angle(_ v: Double) -> Double { round(v, 1_000) }
    public static func matrix(_ v: Double) -> Double { round(v, 1_000_000) }
    public static func point(_ p: SIMD3<Double>) -> [Double] {
        [meters(p.x), meters(p.y), meters(p.z)]
    }
}

public enum Matrix {
    public static func columnMajor(_ m: simd_double4x4) -> [Double] {
        [m.columns.0, m.columns.1, m.columns.2, m.columns.3].flatMap { [$0.x, $0.y, $0.z, $0.w] }
    }

    public static func fromColumnMajor(_ v: [Double]) -> simd_double4x4 {
        precondition(v.count == 16)
        return simd_double4x4(
            SIMD4(v[0], v[1], v[2], v[3]),
            SIMD4(v[4], v[5], v[6], v[7]),
            SIMD4(v[8], v[9], v[10], v[11]),
            SIMD4(v[12], v[13], v[14], v[15])
        )
    }

    public static func transform(_ m: simd_double4x4, _ p: SIMD3<Double>) -> SIMD3<Double> {
        let r = m * SIMD4(p.x, p.y, p.z, 1)
        return SIMD3(r.x, r.y, r.z)
    }

    public static func translation(_ m: simd_double4x4) -> SIMD3<Double> {
        SIMD3(m.columns.3.x, m.columns.3.y, m.columns.3.z)
    }

    /// Right-handed yaw about +Y in degrees: local +X maps to `(cos, 0, -sin)`.
    public static func yawDegrees(_ m: simd_double4x4) -> Double {
        let x = m.columns.0
        return atan2(-x.z, x.x) * 180 / .pi
    }

    public static func yawRotation(degrees: Double) -> simd_double4x4 {
        let r = degrees * .pi / 180
        let c = cos(r)
        let s = sin(r)
        return simd_double4x4(
            SIMD4(c, 0, -s, 0),
            SIMD4(0, 1, 0, 0),
            SIMD4(s, 0, c, 0),
            SIMD4(0, 0, 0, 1)
        )
    }

    /// Camera pose looking from `eye` toward `target` with world +Y up, in the
    /// ARKit camera convention (-Z forward, +Y up, +X right).
    public static func lookAt(eye: SIMD3<Double>, target: SIMD3<Double>) -> simd_double4x4 {
        let forward = simd_normalize(target - eye)
        var right = simd_cross(forward, SIMD3(0, 1, 0))
        if simd_length(right) < 1e-9 { right = SIMD3(1, 0, 0) }
        right = simd_normalize(right)
        let up = simd_cross(right, forward)
        let back = -forward
        return simd_double4x4(
            SIMD4(right.x, right.y, right.z, 0),
            SIMD4(up.x, up.y, up.z, 0),
            SIMD4(back.x, back.y, back.z, 0),
            SIMD4(eye.x, eye.y, eye.z, 1)
        )
    }
}
