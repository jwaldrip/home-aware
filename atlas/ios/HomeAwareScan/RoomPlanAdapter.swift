import ARKit
import AtlasCore
import RoomPlan
import simd

/// What this device can capture. The simulator and phones without LiDAR get
/// the synthetic example only.
struct DeviceSupport {
    let roomPlan: Bool
    let sceneDepth: Bool

    static var current: DeviceSupport {
        #if targetEnvironment(simulator)
            return DeviceSupport(roomPlan: false, sceneDepth: false)
        #else
            return DeviceSupport(
                roomPlan: RoomCaptureSession.isSupported,
                sceneDepth: ARWorldTrackingConfiguration.supportsFrameSemantics(.sceneDepth))
        #endif
    }

    var canScan: Bool { roomPlan && sceneDepth }

    var explanation: String {
        if canScan { return "LiDAR and RoomPlan are available on this device." }
        #if targetEnvironment(simulator)
            return
                "The simulator has no camera or LiDAR. Open the synthetic example to try review and export."
        #else
            return
                "This device has no LiDAR scanner, so it cannot measure rooms. Open the synthetic example to try review and export."
        #endif
    }
}

/// Converts RoomPlan output to the RoomPlan-independent capture model.
enum RoomPlanAdapter {
    static func double(_ m: simd_float4x4) -> simd_double4x4 {
        simd_double4x4(
            SIMD4(
                Double(m.columns.0.x), Double(m.columns.0.y), Double(m.columns.0.z),
                Double(m.columns.0.w)),
            SIMD4(
                Double(m.columns.1.x), Double(m.columns.1.y), Double(m.columns.1.z),
                Double(m.columns.1.w)),
            SIMD4(
                Double(m.columns.2.x), Double(m.columns.2.y), Double(m.columns.2.z),
                Double(m.columns.2.w)),
            SIMD4(
                Double(m.columns.3.x), Double(m.columns.3.y), Double(m.columns.3.z),
                Double(m.columns.3.w))
        )
    }

    static func double(_ v: simd_float3) -> SIMD3<Double> {
        SIMD3(Double(v.x), Double(v.y), Double(v.z))
    }

    static func surface(_ s: CapturedRoom.Surface, _ kind: SurfaceKind) -> CapturedSurface {
        CapturedSurface(
            kind: kind, transform: double(s.transform), dimensions: double(s.dimensions))
    }

    static func convert(_ room: CapturedRoom, epoch: Int, index: Int) -> CapturedRoomInput {
        var floor: [SIMD3<Double>] = []
        if let f = room.floors.first, f.polygonCorners.count >= 3 {
            let t = double(f.transform)
            floor = f.polygonCorners.map { Matrix.transform(t, double($0)) }
        }
        let surfaces =
            room.walls.map { surface($0, .wall) } + room.doors.map { surface($0, .door) }
            + room.windows.map { surface($0, .window) }
            + room.openings.map { surface($0, .opening) }
        let objects = room.objects.map {
            CapturedObject(
                category: String(describing: $0.category), transform: double($0.transform),
                dimensions: double($0.dimensions))
        }
        let sections = room.sections.map {
            CapturedSection(
                label: String(describing: $0.label), center: double($0.center), story: $0.story)
        }
        let named = sections.first { $0.label != "unidentified" }.map { Labels.humanize($0.label) }
        return CapturedRoomInput(
            epoch: epoch,
            story: room.story,
            floor: floor,
            surfaces: surfaces,
            objects: objects,
            sections: sections.filter { $0.label != "unidentified" || sections.count == 1 },
            suggestedName: named ?? "Room \(index)"
        )
    }
}
