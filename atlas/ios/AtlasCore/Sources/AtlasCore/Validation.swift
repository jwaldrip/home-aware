import Foundation

/// Contract checks applied before anything is written. Returns plain
/// descriptions of every problem found; an empty list means valid.
public enum Validation {
    public static let maxRooms = 64
    public static let maxWalls = 2000
    public static let maxOpenings = 512
    public static let maxObjects = 1024
    public static let maxFloorVertices = 256
    public static let maxCoordinate = 200.0
    public static let maxHints = 256
    /// Converter limit on frames per scan.
    public static let maxFrames = 500
    /// Converter limit per JPEG.
    public static let maxJPEGBytes = 32 * 1024 * 1024
    public static let maxImagePixels = 24_000_000
    public static let maxDepthSamples = 1_000_000

    public static func problems(layout: ScanLayout) -> [String] {
        var out: [String] = []
        if layout.rooms.isEmpty { out.append("layout has no rooms") }
        if layout.rooms.count > maxRooms { out.append("more than \(maxRooms) rooms") }
        if layout.walls.count > maxWalls { out.append("more than \(maxWalls) walls") }
        if layout.openings.count > maxOpenings { out.append("more than \(maxOpenings) openings") }
        if layout.objects.count > maxObjects { out.append("more than \(maxObjects) objects") }

        var seen = Set<String>()
        let allIDs =
            layout.rooms.map(\.id) + layout.walls.map(\.id) + layout.openings.map(\.id)
            + layout.objects.map(\.id)
        for id in allIDs {
            if !Identifiers.isValid(id) { out.append("invalid id \(id)") }
            if !seen.insert(id).inserted { out.append("duplicate id \(id)") }
        }
        let roomIDs = Set(layout.rooms.map(\.id))

        func coords(_ values: [Double], _ what: String) {
            if values.contains(where: { !$0.isFinite || abs($0) > maxCoordinate }) {
                out.append("\(what) has a coordinate beyond \(maxCoordinate) m")
            }
        }

        for r in layout.rooms {
            if !PlainText.isClean(r.name) { out.append("room \(r.id) name is not plain text") }
            if !PlainText.isClean(r.label) { out.append("room \(r.id) label is not plain text") }
            if r.floor.count < 3 || r.floor.count > maxFloorVertices {
                out.append("room \(r.id) floor has \(r.floor.count) vertices")
            }
            if r.floor.contains(where: { $0.count != 2 }) {
                out.append("room \(r.id) floor point is not [x, z]")
            }
            if !Polygon.isSimple(r.floorPoints) {
                out.append("room \(r.id) floor is not a simple polygon")
            }
            if !(r.height > 0) { out.append("room \(r.id) height must be positive") }
            coords(r.floor.flatMap { $0 } + [r.elevation], "room \(r.id)")
        }
        for w in layout.walls {
            if !roomIDs.contains(w.room) { out.append("wall \(w.id) references unknown room") }
            if w.a.count != 2 || w.b.count != 2 {
                out.append("wall \(w.id) endpoint is not [x, z]")
            }
            coords(w.a + w.b, "wall \(w.id)")
        }
        for o in layout.openings {
            let pairOK =
                o.rooms.count == 2 && roomIDs.contains(o.rooms[0]) && o.rooms[0] != o.rooms[1]
                && (roomIDs.contains(o.rooms[1]) || o.rooms[1] == LayoutOpening.outside)
            if !pairOK { out.append("opening \(o.id) rooms are invalid") }
            if o.normal.count != 3 || o.normal[1] != 0
                || abs(hypot(o.normal[0], o.normal[2]) - 1) > 1e-3
            {
                out.append("opening \(o.id) normal is not a horizontal unit vector")
            }
            if o.center.count != 3 { out.append("opening \(o.id) center is not [x, y, z]") }
            coords(o.center, "opening \(o.id)")
        }
        for o in layout.objects {
            if !roomIDs.contains(o.room) { out.append("object \(o.id) references unknown room") }
            if !PlainText.isClean(o.category) {
                out.append("object \(o.id) category is not plain text")
            }
            if o.center.count != 3 || o.size.count != 3 {
                out.append("object \(o.id) vectors are not 3D")
            }
            coords(o.center, "object \(o.id)")
        }
        return out
    }

    public static func problems(bundle: ScanBundle) -> [String] {
        var out = problems(layout: bundle.layout)
        if bundle.format != "home-aware-scan" || bundle.version != 1 {
            out.append("wrong format or version")
        }
        if bundle.atlasFromARKit.count != 16 { out.append("atlas_from_arkit is not a 4x4 matrix") }
        if bundle.frames.count > maxFrames { out.append("more than \(maxFrames) frames") }
        if bundle.lightHints.count > maxHints { out.append("more than \(maxHints) light hints") }
        if !bundle.northDeg.isFinite || bundle.northDeg < 0 || bundle.northDeg >= 360 {
            out.append("north_deg must be in [0, 360)")
        }
        var frameIDs = Set<String>()
        let layoutIDs = Set(
            bundle.layout.rooms.map(\.id) + bundle.layout.walls.map(\.id)
                + bundle.layout.openings.map(\.id) + bundle.layout.objects.map(\.id))
        for f in bundle.frames {
            if !Identifiers.isValid(f.id) || !frameIDs.insert(f.id).inserted
                || layoutIDs.contains(f.id)
            {
                out.append("frame id \(f.id) is invalid or not unique")
            }
            if f.image != "frames/\(f.id).jpg" || f.depth != "frames/\(f.id).depth"
                || f.confidence != "frames/\(f.id).conf"
            {
                out.append("frame \(f.id) paths do not follow frames/<id>")
            }
            if f.width <= 0 || f.height <= 0 || f.depthWidth <= 0 || f.depthHeight <= 0 {
                out.append("frame \(f.id) has an empty size")
            }
            if f.cameraToWorld.count != 16 { out.append("frame \(f.id) pose is not a 4x4 matrix") }
            if !(f.fx > 0 && f.fy > 0) { out.append("frame \(f.id) focal length must be positive") }
            if f.width * f.height > maxImagePixels || f.depthWidth * f.depthHeight > maxDepthSamples
                || f.depthWidth > f.width || f.depthHeight > f.height
                || min(f.width, f.height, f.depthWidth, f.depthHeight) < 3
                || max(f.width, f.height) > 8192
            {
                out.append("frame \(f.id) image or depth size is outside the converter limits")
            }
        }
        var hintIDs = Set<String>()
        for h in bundle.lightHints {
            if !LightEntity.isValid(h.entityID) {
                out.append("light hint \(h.entityID) is not a light entity id")
            }
            if !hintIDs.insert(h.entityID).inserted {
                out.append("duplicate light hint \(h.entityID)")
            }
            if h.position.count != 3
                || h.position.contains(where: { !$0.isFinite || abs($0) > maxCoordinate })
            {
                out.append("light hint \(h.entityID) position is invalid")
            }
        }
        return out
    }
}

/// Home Assistant light entity ids: `light.<object_id>`.
public enum LightEntity {
    public static func isValid(_ id: String) -> Bool {
        guard id.hasPrefix("light."), id.count <= 255 else { return false }
        let object = id.dropFirst("light.".count)
        guard let first = object.unicodeScalars.first,
            ("a"..."z").contains(first) || ("0"..."9").contains(first)
        else { return false }
        return object.unicodeScalars.allSatisfy {
            ("a"..."z").contains($0) || ("0"..."9").contains($0) || $0 == "_"
        } && !object.hasSuffix("_")
    }
}
