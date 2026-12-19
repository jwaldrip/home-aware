import XCTest
import simd

@testable import AtlasCore

final class ProjectionTests: XCTestCase {
    let intrinsics = CameraIntrinsics(
        width: 1920, height: 1440, fx: 1450, fy: 1450, cx: 955.5, cy: 718.25)

    func testARKitConventionPixelMapping() {
        // Identity pose: camera at origin looking down -Z, +Y up.
        let p = Projection(intrinsics: intrinsics, cameraToWorld: matrix_identity_double4x4)
        let hit = p.project(SIMD3(0.5, 0.25, -2))!
        XCTAssertEqual(hit.u, 955.5 + 1450 * 0.5 / 2, accuracy: 1e-9)
        XCTAssertEqual(hit.v, 718.25 - 1450 * 0.25 / 2, accuracy: 1e-9)  // +Y is up, so v decreases
        XCTAssertEqual(hit.depth, 2, accuracy: 1e-12)
        XCTAssertNil(p.project(SIMD3(0, 0, 1)), "points behind the camera do not project")
    }

    func testRoundTripThroughAnArbitraryPose() {
        let pose = Matrix.lookAt(eye: SIMD3(2, 1.5, -3), target: SIMD3(-1, 0.4, 2))
        let p = Projection(intrinsics: intrinsics, cameraToWorld: pose)
        for world in [SIMD3(0.0, 0.5, 1.0), SIMD3(-0.8, 1.9, 0.2), SIMD3(1.2, 0.1, 0.5)] {
            let px = p.project(world)!
            let back = p.unproject(u: px.u, v: px.v, depth: px.depth)
            XCTAssertLessThan(simd_distance(back, world), 1e-9)
            let ray = p.ray(u: px.u, v: px.v)
            XCTAssertLessThan(
                simd_length(simd_cross(ray, simd_normalize(world - Matrix.translation(pose)))), 1e-9
            )
        }
    }

    func testDepthSamplingUsesPixelCenters() {
        let depth = DepthMap(
            width: 256, height: 192, millimeters: .init(repeating: 1000, count: 256 * 192),
            confidence: .init(repeating: 2, count: 256 * 192))
        let (u, v) = depth.imagePixel(column: 0, row: 0, imageWidth: 1920, imageHeight: 1440)
        XCTAssertEqual(u, 0.5 * 1920 / 256 - 0.5, accuracy: 1e-12)
        XCTAssertEqual(v, 0.5 * 1440 / 192 - 0.5, accuracy: 1e-12)
        let (j, i) = depth.imagePixel(column: 255, row: 191, imageWidth: 1920, imageHeight: 1440)
        XCTAssertEqual(
            depth.depthPixel(u: j, v: i, imageWidth: 1920, imageHeight: 1440)!.column, 255)
        XCTAssertEqual(depth.depthPixel(u: j, v: i, imageWidth: 1920, imageHeight: 1440)!.row, 191)
    }

    func testScaledIntrinsicsKeepTheFieldOfView() {
        let s = intrinsics.scaled(toWidth: 480, height: 360)
        let p = Projection(intrinsics: intrinsics, cameraToWorld: matrix_identity_double4x4)
        let q = Projection(intrinsics: s, cameraToWorld: matrix_identity_double4x4)
        let a = p.project(SIMD3(0.3, -0.2, -1.5))!
        let b = q.project(SIMD3(0.3, -0.2, -1.5))!
        XCTAssertEqual((b.u + 0.5) * 4, a.u + 0.5, accuracy: 1e-9)
        XCTAssertEqual((b.v + 0.5) * 4, a.v + 0.5, accuracy: 1e-9)
    }

    func testRobustDepthRejectsInvalidSparseAndEdgeNeighbourhoods() {
        var mm = [UInt16](repeating: 2000, count: 16 * 12)
        var conf = [UInt8](repeating: 2, count: 16 * 12)
        let good = DepthMap(width: 16, height: 12, millimeters: mm, confidence: conf)
        XCTAssertEqual(
            good.robustDepth(u: 80, v: 60, imageWidth: 160, imageHeight: 120)!, 2, accuracy: 1e-9)

        for k in 0..<mm.count where k % 16 >= 8 { mm[k] = 4000 }
        let edge = DepthMap(width: 16, height: 12, millimeters: mm, confidence: conf)
        XCTAssertNil(edge.robustDepth(u: 80, v: 60, imageWidth: 160, imageHeight: 120))

        conf = .init(repeating: 0, count: 16 * 12)
        let low = DepthMap(
            width: 16, height: 12, millimeters: .init(repeating: 2000, count: 16 * 12),
            confidence: conf)
        XCTAssertNil(low.robustDepth(u: 80, v: 60, imageWidth: 160, imageHeight: 120))
    }

    func testMetersConvertToLittleEndianMillimetersWithInvalidZero() {
        let d = DepthMap(
            width: 4, height: 1, meters: [1.2345, 0, .nan, 70], confidence: [2, 1, 0, 9])
        XCTAssertEqual(d.millimeters, [1235, 0, 0, 0])
        XCTAssertEqual(d.confidence, [2, 1, 0, 2])
        XCTAssertEqual(Array(d.littleEndianData), [0xD3, 0x04, 0, 0, 0, 0, 0, 0])
    }

    func testSyntheticDepthAgreesWithGeometry() {
        // Looking straight down from 1.5 m in the living area: depth is 1.5 m everywhere on the floor.
        let pose = Matrix.lookAt(eye: SIMD3(2.5, 1.5, 1.8), target: SIMD3(2.5, 0, 1.8001))
        let r = SyntheticHome.render(pose: pose)
        let center = r.depth.millimeters[
            (SyntheticHome.depthHeight / 2) * SyntheticHome.depthWidth + SyntheticHome.depthWidth
                / 2]
        XCTAssertEqual(Int(center), 1500, accuracy: 2)
        // Back-projecting every valid depth pixel lands on a modelled surface: the floor here.
        let p = Projection(intrinsics: SyntheticHome.imageIntrinsics, cameraToWorld: pose)
        var checked = 0
        for i in stride(from: 0, to: SyntheticHome.depthHeight, by: 10) {
            for j in stride(from: 0, to: SyntheticHome.depthWidth, by: 10) {
                let mm = r.depth.millimeters[i * SyntheticHome.depthWidth + j]
                guard mm > 0 else { continue }
                let (u, v) = r.depth.imagePixel(
                    column: j, row: i, imageWidth: 320, imageHeight: 240)
                let world = p.unproject(u: u, v: v, depth: Double(mm) / 1000)
                XCTAssertEqual(world.y, 0, accuracy: 0.003)
                XCTAssertEqual(Int(mm), 1500, accuracy: 2)
                checked += 1
            }
        }
        XCTAssertGreaterThan(checked, 50)
    }
}
