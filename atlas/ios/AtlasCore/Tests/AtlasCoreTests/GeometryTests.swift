import XCTest
import simd

@testable import AtlasCore

final class GeometryTests: XCTestCase {
    let lShape: [SIMD2<Double>] = [[0, 0], [7, 0], [7, 3.5], [3.5, 3.5], [3.5, 6], [0, 6]].map {
        SIMD2($0[0], $0[1])
    }

    func testAreaIsWindingIndependent() {
        XCTAssertEqual(Polygon.area(lShape), 33.25, accuracy: 1e-9)
        XCTAssertEqual(Polygon.area(lShape.reversed()), 33.25, accuracy: 1e-9)
        XCTAssertEqual(
            Polygon.signedArea(lShape), -Polygon.signedArea(lShape.reversed()), accuracy: 1e-9)
    }

    func testCentroidOfLShapeLiesInsideTheHeavierLeg() {
        let c = Polygon.centroid(lShape)
        // Rectangle 7x3.5 centred (3.5,1.75) area 24.5 plus 3.5x2.5 centred (1.75,4.75) area 8.75.
        XCTAssertEqual(c.x, (3.5 * 24.5 + 1.75 * 8.75) / 33.25, accuracy: 1e-9)
        XCTAssertEqual(c.y, (1.75 * 24.5 + 4.75 * 8.75) / 33.25, accuracy: 1e-9)
    }

    func testContainmentRespectsTheNotch() {
        XCTAssertTrue(Polygon.contains(lShape, SIMD2(1, 5)))
        XCTAssertTrue(Polygon.contains(lShape, SIMD2(6, 1)))
        XCTAssertFalse(Polygon.contains(lShape, SIMD2(5, 5)))
    }

    func testSimplifyDropsDuplicatesAndCollinearPoints() {
        let noisy: [SIMD2<Double>] = [
            SIMD2(0, 0), SIMD2(0.001, 0), SIMD2(2, 0), SIMD2(4, 0.002), SIMD2(4, 3), SIMD2(0, 3),
            SIMD2(0, 0.004),
        ]
        XCTAssertEqual(Polygon.simplify(noisy).count, 4)
    }

    func testBowtieIsNotSimple() {
        let bowtie: [SIMD2<Double>] = [SIMD2(0, 0), SIMD2(2, 2), SIMD2(2, 0), SIMD2(0, 2)]
        XCTAssertFalse(Polygon.isSimple(bowtie))
        XCTAssertTrue(Polygon.isSimple(lShape))
    }

    func testPartitionSplitsOpenPlanAtTheBisector() throws {
        let cells = try XCTUnwrap(
            Polygon.partition(lShape, centers: [SIMD2(1.75, 1.75), SIMD2(5.25, 1.75)]))
        XCTAssertEqual(cells.count, 2)
        XCTAssertEqual(Polygon.area(cells[0]), 21, accuracy: 1e-6)
        XCTAssertEqual(Polygon.area(cells[1]), 12.25, accuracy: 1e-6)
        let (p, q) = try XCTUnwrap(Polygon.sharedEdge(cells[0], cells[1]))
        XCTAssertEqual(simd_distance(p, q), 3.5, accuracy: 1e-6)
        XCTAssertEqual(p.x, 3.5, accuracy: 1e-6)
    }

    func testPartitionRefusesADisconnectedCell() {
        // A U-shaped floor whose middle section would own both arms' tips.
        let u: [SIMD2<Double>] = [
            [0, 0], [9, 0], [9, 6], [6, 6], [6, 2], [3, 2], [3, 6], [0, 6],
        ].map { SIMD2($0[0], $0[1]) }
        XCTAssertNil(Polygon.partition(u, centers: [SIMD2(4.5, 5.5), SIMD2(4.5, 0.5)]))
    }

    func testYawRoundTrip() {
        for yaw in [-170.0, -45, 0, 30, 90, 135] {
            XCTAssertEqual(Matrix.yawDegrees(Matrix.yawRotation(degrees: yaw)), yaw, accuracy: 1e-9)
        }
        // Local +X maps to (cos, 0, -sin): 90 degrees turns +X into -Z.
        let r = Matrix.yawRotation(degrees: 90)
        XCTAssertEqual(r.columns.0.z, -1, accuracy: 1e-12)
    }

    func testIdentifiers() {
        XCTAssertTrue(Identifiers.isValid("living_room"))
        XCTAssertFalse(Identifiers.isValid("outside"))
        XCTAssertFalse(Identifiers.isValid("1room"))
        XCTAssertFalse(Identifiers.isValid(String(repeating: "a", count: 33)))
        XCTAssertEqual(Identifiers.slug("Café & Den!", fallback: "x"), "cafe_den")
        XCTAssertEqual(Identifiers.slug("42", fallback: "room"), "room")
        var pool = IdentifierPool(reserved: ["frame_0001"])
        XCTAssertEqual(pool.make("Kitchen"), "kitchen")
        XCTAssertEqual(pool.make("kitchen"), "kitchen_2")
        XCTAssertEqual(pool.make("Outside"), "item")
        XCTAssertEqual(pool.make("Frame 0001"), "frame_0001_2")
    }

    func testPlainTextStripsMarkupAndControls() {
        XCTAssertEqual(
            PlainText.clean("  <b>Den</b>\n\tnook\u{200B} ", fallback: "x"), "bDen/b nook")
        XCTAssertEqual(PlainText.clean("   ", fallback: "Room"), "Room")
        XCTAssertEqual(PlainText.clean(String(repeating: "é", count: 90), fallback: "x").count, 80)
    }
}
