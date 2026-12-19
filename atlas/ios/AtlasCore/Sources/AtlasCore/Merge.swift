import Foundation
import simd

// MARK: - Capture input (RoomPlan-independent)

public enum SurfaceKind: String, Sendable, Codable {
    case wall, door, window, opening
}

/// A planar RoomPlan surface in world coordinates: local +X along its width,
/// +Y up its height, +Z along its normal; `transform` is local-to-world.
public struct CapturedSurface: Sendable, Codable, Equatable {
    public var kind: SurfaceKind
    public var transform: simd_double4x4
    public var dimensions: SIMD3<Double>

    public init(kind: SurfaceKind, transform: simd_double4x4, dimensions: SIMD3<Double>) {
        self.kind = kind
        self.transform = transform
        self.dimensions = dimensions
    }

    public var center: SIMD3<Double> { Matrix.translation(transform) }

    /// Horizontal unit normal (plan), or nil for a horizontal surface.
    public var planNormal: SIMD2<Double>? {
        let z = transform.columns.2
        let n = SIMD2(z.x, z.z)
        return simd_length(n) > 1e-6 ? simd_normalize(n) : nil
    }

    /// Plan endpoints of the surface's bottom edge.
    public var planEnds: (SIMD2<Double>, SIMD2<Double>) {
        let x = transform.columns.0
        var dir = SIMD2(x.x, x.z)
        dir = simd_length(dir) > 1e-9 ? simd_normalize(dir) : SIMD2(1, 0)
        let c = center.plan
        return (c - dir * dimensions.x / 2, c + dir * dimensions.x / 2)
    }
}

extension simd_double4x4: @retroactive Codable {
    public init(from decoder: Decoder) throws {
        var c = try decoder.unkeyedContainer()
        var v: [Double] = []
        while !c.isAtEnd { v.append(try c.decode(Double.self)) }
        guard v.count == 16 else {
            throw DecodingError.dataCorrupted(
                .init(codingPath: decoder.codingPath, debugDescription: "matrix needs 16 values"))
        }
        self = Matrix.fromColumnMajor(v)
    }

    public func encode(to encoder: Encoder) throws {
        var c = encoder.unkeyedContainer()
        try c.encode(contentsOf: Matrix.columnMajor(self))
    }
}

public struct CapturedObject: Sendable, Codable, Equatable {
    public var category: String
    public var transform: simd_double4x4
    public var dimensions: SIMD3<Double>

    public init(category: String, transform: simd_double4x4, dimensions: SIMD3<Double>) {
        self.category = category
        self.transform = transform
        self.dimensions = dimensions
    }
}

public struct CapturedSection: Sendable, Codable, Equatable {
    public var label: String
    public var center: SIMD3<Double>
    public var story: Int

    public init(label: String, center: SIMD3<Double>, story: Int) {
        self.label = label
        self.center = center
        self.story = story
    }
}

/// One RoomPlan room capture. `epoch` identifies the ARSession run: rooms
/// share coordinates only within one epoch.
public struct CapturedRoomInput: Sendable, Codable, Equatable, Identifiable {
    public var id: UUID
    public var epoch: Int
    public var story: Int
    /// World-space floor outline, in order; empty when RoomPlan gave none.
    public var floor: [SIMD3<Double>]
    public var surfaces: [CapturedSurface]
    public var objects: [CapturedObject]
    public var sections: [CapturedSection]
    public var suggestedName: String

    public init(
        id: UUID = UUID(), epoch: Int, story: Int, floor: [SIMD3<Double>],
        surfaces: [CapturedSurface], objects: [CapturedObject], sections: [CapturedSection],
        suggestedName: String
    ) {
        self.id = id
        self.epoch = epoch
        self.story = story
        self.floor = floor
        self.surfaces = surfaces
        self.objects = objects
        self.sections = sections
        self.suggestedName = suggestedName
    }
}

// MARK: - Draft (reviewable) layout

public struct DraftRoom: Sendable, Equatable, Identifiable {
    public var id: String
    public var captureID: UUID
    public var name: String
    public var label: String
    public var story: Int
    public var elevation: Double
    public var floor: [SIMD2<Double>]
    public var height: Double
    public var isSection: Bool
}

public struct DraftWall: Sendable, Equatable {
    public var room: String
    public var a: SIMD2<Double>
    public var b: SIMD2<Double>
    public var height: Double
}

public struct DraftOpening: Sendable, Equatable, Identifiable {
    public var id: String
    public var kind: OpeningKind
    /// Draft room keys; a nil second room means the far side is unknown.
    public var rooms: [String]
    public var other: String?
    public var center: SIMD3<Double>
    public var normal: SIMD2<Double>
    public var width: Double
    public var height: Double
    /// True for links the app proposed between open-plan sections.
    public var proposed: Bool

    /// Seen from one room only, so the far side needs the user's choice.
    public var needsDecision: Bool { other == nil && kind != .window }
}

public struct DraftObject: Sendable, Equatable {
    public var room: String
    public var category: String
    public var center: SIMD3<Double>
    public var size: SIMD3<Double>
    public var yawDeg: Double
}

public enum ReviewIssue: Sendable, Equatable {
    case floorEstimated(room: String)
    case heightAssumed(room: String)
    case sectionsKeptWhole(room: String)
    case otherSession(rooms: Int)
    case unpaired(opening: String)
    case noFloor(capture: UUID)

    public var message: String {
        switch self {
        case .floorEstimated(let r): return "\(r): the floor outline was estimated from its walls."
        case .heightAssumed(let r):
            return "\(r): no walls were measured, so a 2.4 m ceiling is assumed."
        case .sectionsKeptWhole(let r):
            return "\(r): its open areas could not be split cleanly, so it stays one room."
        case .otherSession(let n):
            return
                "\(n) room\(n == 1 ? " was" : "s were") scanned in a separate session and cannot be aligned with these rooms. Export them separately or rescan."
        case .unpaired:
            return
                "A doorway was seen from one room only. Choose whether it leads outside or to an unscanned room."
        case .noFloor: return "A capture had no floor or walls and was skipped."
        }
    }
}

public struct DraftLayout: Sendable, Equatable {
    public var rooms: [DraftRoom]
    public var walls: [DraftWall]
    public var openings: [DraftOpening]
    public var objects: [DraftObject]
    public var issues: [ReviewIssue]
    public var epoch: Int?
    public var excludedCaptures: [UUID]
    /// Captures whose open areas were split into separate rooms.
    public var splitCaptures: Set<UUID>
    /// Captures with more than one open area that could be split.
    public var splittableCaptures: Set<UUID>
}

/// What to do with a doorway seen from one room only.
public enum UnpairedChoice: String, Sendable, CaseIterable {
    /// Leads outdoors.
    case outside
    /// Leads to a room that was not scanned; left out of the export.
    case omit
}

public enum LayoutError: Error, Equatable {
    case noRooms
    case invalid(String)
}

// MARK: - Builder

public enum LayoutBuilder {
    public static let defaultHeight = 2.4
    static let pairDistance = 0.45
    static let minimumOpenLink = 0.6

    /// Merges captures from a single ARSession run into one draft. Captures
    /// from other runs are excluded and reported, never forced into place.
    public static func draft(
        _ captures: [CapturedRoomInput], split: Set<UUID>? = nil, epoch: Int? = nil
    ) -> DraftLayout {
        var issues: [ReviewIssue] = []
        let byEpoch = Dictionary(grouping: captures, by: \.epoch)
        let chosen =
            epoch
            ?? byEpoch.max { a, b in
                a.value.count == b.value.count ? a.key < b.key : a.value.count < b.value.count
            }?.key
        let used = captures.filter { $0.epoch == chosen }
        let excluded = captures.filter { $0.epoch != chosen }
        if !excluded.isEmpty { issues.append(.otherSession(rooms: excluded.count)) }

        var rooms: [DraftRoom] = []
        var walls: [DraftWall] = []
        var objects: [DraftObject] = []
        var openings: [DraftOpening] = []
        var splitDone: Set<UUID> = []
        var splittable: Set<UUID> = []
        var roomsByCapture: [UUID: [Int]] = [:]
        var pendingSurfaces: [(capture: UUID, surface: CapturedSurface)] = []

        for (index, capture) in used.enumerated() {
            let wallSurfaces = capture.surfaces.filter { $0.kind == .wall }
            let measuredHeight = wallSurfaces.map(\.dimensions.y).max()
            let height = measuredHeight ?? defaultHeight
            let baseName = PlainText.clean(capture.suggestedName, fallback: "Room \(index + 1)")

            var floor = Polygon.simplify(capture.floor.map(\.plan))
            var elevation = capture.floor.map(\.y).min() ?? 0
            if !Polygon.isSimple(floor) {
                floor = outline(from: wallSurfaces)
                guard Polygon.isSimple(floor) else {
                    issues.append(.noFloor(capture: capture.id))
                    continue
                }
                issues.append(.floorEstimated(room: baseName))
                elevation = wallSurfaces.map { $0.center.y - $0.dimensions.y / 2 }.min() ?? 0
            }
            if measuredHeight == nil { issues.append(.heightAssumed(room: baseName)) }

            let sections = capture.sections.filter { $0.story == capture.story }
            var cells: [(floor: [SIMD2<Double>], name: String, label: String)] = []
            if sections.count >= 2 {
                if let parts = Polygon.partition(floor, centers: sections.map(\.center.plan)) {
                    splittable.insert(capture.id)
                    if split?.contains(capture.id) ?? true {
                        cells = zip(parts, sections).map {
                            ($0, Labels.humanize($1.label), Labels.slug($1.label))
                        }
                        splitDone.insert(capture.id)
                    }
                } else {
                    issues.append(.sectionsKeptWhole(room: baseName))
                }
            }
            let label = Labels.slug(sections.first?.label ?? capture.suggestedName)
            if cells.isEmpty { cells = [(floor, baseName, label)] }

            var indices: [Int] = []
            for (k, cell) in cells.enumerated() {
                indices.append(rooms.count)
                rooms.append(
                    DraftRoom(
                        id: "\(capture.id.uuidString)-\(k)",
                        captureID: capture.id,
                        name: PlainText.clean(cell.name, fallback: baseName),
                        label: cell.label,
                        story: capture.story,
                        elevation: elevation,
                        floor: cell.floor,
                        height: height,
                        isSection: cells.count > 1
                    ))
            }
            roomsByCapture[capture.id] = indices
            let local = indices.map { rooms[$0] }

            for wall in wallSurfaces {
                let (a, b) = wall.planEnds
                let mid = (a + b) / 2
                walls.append(
                    DraftWall(
                        room: nearest(local, to: mid).id, a: a, b: b, height: wall.dimensions.y))
            }
            for object in capture.objects {
                let c = Matrix.translation(object.transform)
                let room =
                    local.first { Polygon.contains($0.floor, c.plan) } ?? nearest(local, to: c.plan)
                objects.append(
                    DraftObject(
                        room: room.id,
                        category: PlainText.clean(
                            Labels.humanize(object.category), fallback: "Object"), center: c,
                        size: object.dimensions, yawDeg: Matrix.yawDegrees(object.transform)))
            }
            // Open links between adjacent sections of one open-plan room.
            if local.count > 1 {
                for i in 0..<local.count {
                    for j in (i + 1)..<local.count {
                        guard let (p, q) = Polygon.sharedEdge(local[i].floor, local[j].floor),
                            simd_distance(p, q) >= minimumOpenLink
                        else { continue }
                        let mid = (p + q) / 2
                        let d = simd_normalize(q - p)
                        var n = SIMD2(d.y, -d.x)
                        if Polygon.contains(local[i].floor, mid + n * 0.05) { n = -n }
                        openings.append(
                            DraftOpening(
                                id: "link-\(local[i].id)-\(local[j].id)", kind: .opening,
                                rooms: [local[i].id, local[j].id], other: local[j].id,
                                center: SIMD3(mid.x, elevation + height / 2, mid.y), normal: n,
                                width: simd_distance(p, q), height: height, proposed: true))
                    }
                }
            }
            for surface in capture.surfaces where surface.kind != .wall {
                pendingSurfaces.append((capture.id, surface))
            }
        }

        // Pair doors and openings seen from both sides; windows lead outside.
        var consumed = Set<Int>()
        for (i, entry) in pendingSurfaces.enumerated() where !consumed.contains(i) {
            consumed.insert(i)
            let s = entry.surface
            guard let ownIndices = roomsByCapture[entry.capture] else { continue }
            let own = nearest(ownIndices.map { rooms[$0] }, to: s.center.plan)
            let kind: OpeningKind =
                s.kind == .window ? .window : (s.kind == .door ? .door : .opening)
            var other: String?
            if kind != .window {
                if let j = pendingSurfaces.indices.first(where: { j in
                    guard !consumed.contains(j), pendingSurfaces[j].capture != entry.capture else {
                        return false
                    }
                    let t = pendingSurfaces[j].surface
                    return t.kind != .window
                        && simd_distance(t.center.plan, s.center.plan) <= pairDistance
                        && abs(t.center.y - s.center.y) <= 0.35
                        && abs(t.dimensions.x - s.dimensions.x) <= 0.4
                        && abs(simd_dot(t.planNormal ?? .zero, s.planNormal ?? .zero)) >= 0.8
                }) {
                    consumed.insert(j)
                    let otherIndices = roomsByCapture[pendingSurfaces[j].capture] ?? []
                    other = nearest(otherIndices.map { rooms[$0] }, to: s.center.plan).id
                } else if let n = s.planNormal {
                    // The far room was scanned but RoomPlan missed this doorway from that side.
                    let probes = [s.center.plan + n * 0.3, s.center.plan - n * 0.3]
                    other =
                        rooms.first { r in
                            r.id != own.id && r.captureID != own.captureID && r.story == own.story
                                && probes.contains { Polygon.contains(r.floor, $0) }
                        }?.id
                }
            }
            let normal = outward(s.planNormal ?? SIMD2(0, -1), at: s.center.plan, from: own)
            openings.append(
                DraftOpening(
                    id: "surface-\(i)", kind: kind, rooms: [own.id] + (other.map { [$0] } ?? []),
                    other: other,
                    center: s.center, normal: normal, width: s.dimensions.x, height: s.dimensions.y,
                    proposed: false))
            if other == nil && kind != .window { issues.append(.unpaired(opening: "surface-\(i)")) }
        }

        // Stairs objects link to a room on the adjacent story above or below them.
        for object in objects where Labels.slug(object.category) == "stairs" {
            guard let from = rooms.first(where: { $0.id == object.room }) else { continue }
            if let to = rooms.first(where: {
                abs($0.story - from.story) == 1 && Polygon.contains($0.floor, object.center.plan)
            }) {
                openings.append(
                    DraftOpening(
                        id: "stairs-\(from.id)-\(to.id)", kind: .stairs, rooms: [from.id, to.id],
                        other: to.id,
                        center: object.center, normal: SIMD2(0, -1), width: object.size.x,
                        height: object.size.y, proposed: true))
            }
        }

        return DraftLayout(
            rooms: rooms, walls: walls, openings: openings, objects: objects, issues: issues,
            epoch: chosen, excludedCaptures: excluded.map(\.id), splitCaptures: splitDone,
            splittableCaptures: splittable)
    }

    /// Assigns contract identifiers from the reviewed names and produces the
    /// exported layout.
    /// `reserved` holds identifiers already taken elsewhere in the bundle (frame ids).
    public static func finalize(
        _ draft: DraftLayout, names: [String: String] = [:],
        unpaired: [String: UnpairedChoice] = [:], reserved: Set<String> = []
    ) throws -> ScanLayout {
        guard !draft.rooms.isEmpty else { throw LayoutError.noRooms }
        var pool = IdentifierPool(reserved: reserved)
        var ids: [String: String] = [:]
        var rooms: [LayoutRoom] = []
        for room in draft.rooms {
            let name = PlainText.clean(names[room.id] ?? room.name, fallback: room.name)
            let id = pool.make(name)
            ids[room.id] = id
            rooms.append(
                LayoutRoom(
                    id: id, name: name, label: PlainText.clean(room.label, fallback: "room"),
                    story: room.story, elevation: room.elevation, floor: room.floor,
                    height: room.height))
        }
        let walls = draft.walls.compactMap { w -> LayoutWall? in
            guard let room = ids[w.room] else { return nil }
            return LayoutWall(
                id: pool.make("\(room)_wall"), room: room, a: w.a, b: w.b, height: w.height)
        }
        var openings: [LayoutOpening] = []
        for o in draft.openings {
            let mapped = o.rooms.compactMap { ids[$0] }
            guard mapped.count == o.rooms.count, let first = mapped.first else { continue }
            let pair: [String]
            if mapped.count == 2 {
                pair = mapped
            } else if o.kind == .window || (unpaired[o.id] ?? .outside) == .outside {
                pair = [first, LayoutOpening.outside]
            } else {
                continue
            }
            openings.append(
                LayoutOpening(
                    id: pool.make(o.kind.rawValue), kind: o.kind, rooms: pair, center: o.center,
                    normal: o.normal, width: o.width, height: o.height))
        }
        let objects = draft.objects.compactMap { o -> LayoutObject? in
            guard let room = ids[o.room] else { return nil }
            return LayoutObject(
                id: pool.make(o.category), room: room, category: o.category, center: o.center,
                size: o.size, yawDeg: o.yawDeg)
        }
        let layout = ScanLayout(rooms: rooms, walls: walls, openings: openings, objects: objects)
        if let problem = Validation.problems(layout: layout).first {
            throw LayoutError.invalid(problem)
        }
        return layout
    }

    static func nearest(_ rooms: [DraftRoom], to p: SIMD2<Double>) -> DraftRoom {
        rooms.min { a, b in
            let da = Polygon.contains(a.floor, p) ? 0 : Polygon.boundaryDistance(a.floor, p)
            let db = Polygon.contains(b.floor, p) ? 0 : Polygon.boundaryDistance(b.floor, p)
            return da < db
        }!
    }

    /// Orients a plan normal to point out of `room`.
    static func outward(_ n: SIMD2<Double>, at p: SIMD2<Double>, from room: DraftRoom) -> SIMD2<
        Double
    > {
        let ahead = Polygon.contains(room.floor, p + n * 0.25)
        let behind = Polygon.contains(room.floor, p - n * 0.25)
        if ahead && !behind { return -n }
        if behind && !ahead { return n }
        return simd_dot(n, p - Polygon.centroid(room.floor)) >= 0 ? n : -n
    }

    /// Floor outline from wall bottom edges, ordered around their centroid.
    /// Used only when RoomPlan reported no floor polygon.
    static func outline(from walls: [CapturedSurface]) -> [SIMD2<Double>] {
        let points = walls.flatMap { w -> [SIMD2<Double>] in
            let (a, b) = w.planEnds
            return [a, b]
        }
        guard points.count >= 6 else { return [] }
        var merged: [SIMD2<Double>] = []
        for p in points where !merged.contains(where: { simd_distance($0, p) < 0.15 }) {
            merged.append(p)
        }
        let c = merged.reduce(.zero, +) / Double(merged.count)
        return Polygon.simplify(
            merged.sorted { atan2($0.y - c.y, $0.x - c.x) < atan2($1.y - c.y, $1.x - c.x) })
    }
}

/// RoomPlan category names (`livingRoom`, `diningRoom`) as plain text.
public enum Labels {
    public static func humanize(_ raw: String) -> String {
        var words: [String] = []
        var current = ""
        for ch in raw {
            if ch == "_" || ch == "-" || ch == " " {
                if !current.isEmpty {
                    words.append(current)
                    current = ""
                }
            } else if ch.isUppercase && !current.isEmpty {
                words.append(current)
                current = String(ch)
            } else {
                current.append(ch)
            }
        }
        if !current.isEmpty { words.append(current) }
        let joined = words.map { $0.lowercased() }.joined(separator: " ")
        return joined.prefix(1).uppercased() + joined.dropFirst()
    }

    public static func slug(_ raw: String) -> String {
        humanize(raw).lowercased().replacingOccurrences(of: " ", with: "_")
    }
}
