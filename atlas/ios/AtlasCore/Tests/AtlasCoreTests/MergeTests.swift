import XCTest
import simd

@testable import AtlasCore

final class MergeTests: XCTestCase {
    func testSyntheticHomeMergesIntoOneContinuousLayout() throws {
        let draft = LayoutBuilder.draft(SyntheticHome.captures())
        XCTAssertEqual(draft.rooms.map(\.name), ["Living room", "Kitchen", "Hallway", "Bedroom"])
        XCTAssertEqual(draft.splitCaptures.count, 1)

        let layout = try LayoutBuilder.finalize(draft)
        let ids = layout.rooms.map(\.id)
        XCTAssertEqual(ids, ["living_room", "kitchen", "hallway", "bedroom"])
        XCTAssertEqual(layout.rooms.map(\.label), ["living_room", "kitchen", "hallway", "bedroom"])

        // Measured, non-rectangular bedroom: 5.12 x 3.88 minus a 0.82 x 0.8 chamfer triangle.
        let bedroom = try XCTUnwrap(layout.rooms.first { $0.id == "bedroom" })
        XCTAssertEqual(bedroom.floor.count, 5)
        XCTAssertEqual(bedroom.areaM2, 5.12 * 3.88 - 0.82 * 0.8 / 2, accuracy: 1e-3)
        XCTAssertEqual(bedroom.volumeM3, bedroom.areaM2 * 2.6, accuracy: 1e-3)

        func link(_ a: String, _ b: String) -> LayoutOpening? {
            layout.openings.first { Set($0.rooms) == [a, b] }
        }
        XCTAssertEqual(
            link("living_room", "kitchen")?.kind, .opening,
            "open-plan sections get a proposed open link")
        XCTAssertEqual(link("living_room", "kitchen")?.width ?? 0, 3.5, accuracy: 1e-6)
        XCTAssertEqual(
            link("kitchen", "hallway")?.kind, .door, "door seen from both sides pairs once")
        XCTAssertEqual(layout.openings.filter { Set($0.rooms) == ["kitchen", "hallway"] }.count, 1)
        XCTAssertEqual(
            link("hallway", "bedroom")?.kind, .door,
            "door missed from the far side still pairs by probing the scanned room")

        let windows = layout.openings.filter { $0.kind == .window }
        XCTAssertEqual(windows.count, 3)
        XCTAssertTrue(windows.allSatisfy { $0.rooms[1] == LayoutOpening.outside })
        let front = try XCTUnwrap(
            layout.openings.first { $0.kind == .door && $0.rooms.contains(LayoutOpening.outside) })
        XCTAssertEqual(front.rooms[0], "living_room")

        // Every normal points out of rooms[0].
        for o in layout.openings where o.kind != .stairs {
            let room = try XCTUnwrap(layout.rooms.first { $0.id == o.rooms[0] })
            let probe = SIMD2(o.center[0] + o.normal[0] * 0.2, o.center[2] + o.normal[2] * 0.2)
            XCTAssertFalse(
                Polygon.contains(room.floorPoints, probe), "\(o.id) normal points into \(room.id)")
        }

        XCTAssertEqual(Set(layout.objects.map(\.room)), ["living_room", "kitchen", "bedroom"])
        XCTAssertEqual(
            layout.objects.first { $0.category == "Sofa" }?.yawDeg ?? 0, 90, accuracy: 1e-6)
        XCTAssertEqual(layout.walls.filter { $0.room == "hallway" }.count, 4)
        XCTAssertTrue(Validation.problems(layout: layout).isEmpty)
    }

    func testUnpairedDoorNeedsADecisionAndCanBeOmitted() throws {
        let draft = LayoutBuilder.draft(SyntheticHome.captures())
        let pending = draft.openings.filter(\.needsDecision)
        XCTAssertEqual(pending.count, 1)
        XCTAssertTrue(draft.issues.contains(.unpaired(opening: pending[0].id)))
        let omitted = try LayoutBuilder.finalize(draft, unpaired: [pending[0].id: .omit])
        XCTAssertFalse(
            omitted.openings.contains {
                $0.kind == .door && $0.rooms.contains(LayoutOpening.outside)
            })
    }

    func testKeepingAnOpenPlanRoomWhole() throws {
        let draft = LayoutBuilder.draft(SyntheticHome.captures(), split: [])
        XCTAssertEqual(draft.rooms.count, 3)
        XCTAssertEqual(draft.splittableCaptures.count, 1)
        let layout = try LayoutBuilder.finalize(draft, names: [draft.rooms[0].id: "Great room"])
        XCTAssertEqual(layout.rooms[0].id, "great_room")
        XCTAssertEqual(layout.rooms[0].areaM2, 33.25, accuracy: 1e-6)
        XCTAssertEqual(layout.rooms[0].floor.count, 6)
    }

    func testRenamesBecomeUniqueIdentifiers() throws {
        let draft = LayoutBuilder.draft(SyntheticHome.captures())
        let names = Dictionary(uniqueKeysWithValues: draft.rooms.map { ($0.id, "Den <b>") })
        let layout = try LayoutBuilder.finalize(draft, names: names, reserved: ["frame_0001"])
        XCTAssertEqual(layout.rooms.map(\.id), ["den_b", "den_b_2", "den_b_3", "den_b_4"])
        XCTAssertEqual(layout.rooms[0].name, "Den b")
    }

    func testDisconnectedSessionsAreNeverJoined() {
        var captures = SyntheticHome.captures(epoch: 1)
        var stray = SyntheticHome.captures(epoch: 2)[2]
        stray.id = UUID()
        captures.append(stray)
        let draft = LayoutBuilder.draft(captures)
        XCTAssertEqual(draft.epoch, 1)
        XCTAssertEqual(draft.excludedCaptures, [stray.id])
        XCTAssertTrue(draft.issues.contains(.otherSession(rooms: 1)))
        XCTAssertFalse(draft.rooms.contains { $0.captureID == stray.id })
        let other = LayoutBuilder.draft(captures, epoch: 2)
        XCTAssertEqual(other.rooms.count, 1)
        XCTAssertTrue(
            other.openings.allSatisfy { $0.other == nil }, "a lone room pairs with nothing")
    }

    func testFloorFallsBackToWallsAndHeightToDefault() {
        var noFloor = SyntheticHome.captures()[1]
        noFloor.floor = []
        let draft = LayoutBuilder.draft([noFloor])
        XCTAssertEqual(draft.rooms.count, 1)
        XCTAssertEqual(Polygon.area(draft.rooms[0].floor), 12, accuracy: 1e-6)
        XCTAssertTrue(draft.issues.contains(.floorEstimated(room: "Hallway")))

        var empty = noFloor
        empty.surfaces = []
        let none = LayoutBuilder.draft([empty])
        XCTAssertTrue(none.rooms.isEmpty)
        XCTAssertThrowsError(try LayoutBuilder.finalize(none)) {
            XCTAssertEqual($0 as? LayoutError, .noRooms)
        }
    }

    func testStairsLinkStories() throws {
        var ground = SyntheticHome.captures()[1]
        ground.objects = [
            SyntheticHome.object("stairs", at: SIMD3(8.1, 1.3, 3), size: SIMD3(1, 2.6, 3), yaw: 0)
        ]
        var upper = SyntheticHome.room(
            id: "4D0C5E9A-0000-4000-8000-0000000000AA", epoch: 1,
            floor: [SIMD2(7.12, 0), SIMD2(9.12, 0), SIMD2(9.12, 6), SIMD2(7.12, 6)], name: "Landing"
        )
        upper.story = 1
        upper.floor = upper.floor.map { SIMD3($0.x, 2.9, $0.z) }
        let layout = try LayoutBuilder.finalize(LayoutBuilder.draft([ground, upper]))
        let stairs = try XCTUnwrap(layout.openings.first { $0.kind == .stairs })
        XCTAssertEqual(stairs.rooms, ["hallway", "landing"])
        XCTAssertEqual(layout.rooms[1].elevation, 2.9)
    }

    func testValidationCatchesContractViolations() {
        var layout = ScanLayout(rooms: [
            LayoutRoom(
                id: "a", name: "A", label: "room", story: 0, elevation: 0,
                floor: [SIMD2(0, 0), SIMD2(1, 0), SIMD2(0, 1)], height: 2.4)
        ])
        XCTAssertTrue(Validation.problems(layout: layout).isEmpty)
        layout.walls = [LayoutWall(id: "a", room: "zz", a: .zero, b: SIMD2(1, 0), height: 2)]
        layout.openings = [
            LayoutOpening(
                id: "outside", kind: .door, rooms: ["a", "a"], center: SIMD3(0, 0, 500),
                normal: SIMD2(1, 0), width: 1, height: 2)
        ]
        let problems = Validation.problems(layout: layout)
        XCTAssertTrue(problems.contains("duplicate id a"))
        XCTAssertTrue(problems.contains("invalid id outside"))
        XCTAssertTrue(problems.contains("wall a references unknown room"))
        XCTAssertTrue(problems.contains("opening outside rooms are invalid"))
        XCTAssertTrue(problems.contains { $0.contains("beyond") })
        XCTAssertTrue(LightEntity.isValid("light.kitchen_ceiling"))
        XCTAssertFalse(LightEntity.isValid("light.group "))
        XCTAssertFalse(LightEntity.isValid("switch.kitchen"))
    }
}
