import XCTest
import simd

@testable import AtlasCore

final class LightingTests: XCTestCase {
    func testLocatesTheSyntheticFixtureFromAnOffBaselineAndOnPulse() throws {
        let frames = SyntheticHome.identificationFrames()
        let result = try LightIdentification.analyze(
            baseline: frames.baseline, during: frames.during
        ).get()
        XCTAssertEqual(result.onFrames, 4)
        XCTAssertLessThan(
            simd_distance(result.position, SyntheticHome.lightPosition), 0.12,
            "found \(result.position)")
    }

    func testNoChangeWhenTheLightNeverTurnsOn() {
        let frames = SyntheticHome.identificationFrames(onFrames: 0..<0)
        XCTAssertEqual(
            failure(LightIdentification.analyze(baseline: frames.baseline, during: frames.during)),
            .noChange)
    }

    func testSingleOnFrameIsNotEnough() {
        let frames = SyntheticHome.identificationFrames(onFrames: 2..<3)
        XCTAssertEqual(
            failure(LightIdentification.analyze(baseline: frames.baseline, during: frames.during)),
            .noChange)
    }

    func testRejectsAMovedCamera() {
        let frames = SyntheticHome.identificationFrames(jitter: 0.05)
        guard
            case .cameraMoved = failure(
                LightIdentification.analyze(baseline: frames.baseline, during: frames.during))
        else {
            return XCTFail("moved camera must be rejected")
        }
    }

    func testRejectsTwoBrightRegionsAsAmbiguous() {
        let set = blobFrames(spots: [
            [(40, 40), (120, 80)], [(40, 40), (120, 80)], [(40, 40), (120, 80)],
        ])
        XCTAssertEqual(
            failure(LightIdentification.analyze(baseline: set.baseline, during: set.during)),
            .ambiguous)
    }

    func testRejectsASpotThatWanders() {
        let set = blobFrames(spots: [[(30, 30)], [(120, 90)], [(60, 100)]])
        XCTAssertEqual(
            failure(LightIdentification.analyze(baseline: set.baseline, during: set.during)),
            .unstable)
    }

    func testBackprojectsAStableSpotThroughDepth() throws {
        let set = blobFrames(spots: [[(100, 50)], [(100, 50)], [(101, 50)]], depthMM: 2500)
        let r = try LightIdentification.analyze(baseline: set.baseline, during: set.during).get()
        XCTAssertEqual(r.u, 100.3, accuracy: 0.6)
        XCTAssertEqual(r.depth, 2.5, accuracy: 1e-9)
        // Identity pose: X = (u - cx) * d / fx, Y = -(v - cy) * d / fy, Z = -d.
        XCTAssertEqual(r.position.z, -2.5, accuracy: 1e-9)
        XCTAssertEqual(r.position.x, (r.u - 79.5) * 2.5 / 130, accuracy: 1e-9)
        XCTAssertEqual(r.position.y, -(r.v - 59.5) * 2.5 / 130, accuracy: 1e-9)
    }

    func testFailsWithoutDepth() {
        let set = blobFrames(spots: [[(100, 50)], [(100, 50)], [(100, 50)]], depthMM: 0)
        XCTAssertEqual(
            failure(LightIdentification.analyze(baseline: set.baseline, during: set.during)),
            .noDepth)
    }

    func testNotEnoughFrames() {
        let set = blobFrames(spots: [[(100, 50)]])
        XCTAssertEqual(
            failure(LightIdentification.analyze(baseline: set.baseline, during: set.during)),
            .notEnoughFrames)
    }

    // MARK: helpers

    func failure(_ r: Result<LightIdentification.Result, LightIdentification.Failure>)
        -> LightIdentification.Failure?
    {
        if case .failure(let f) = r { return f }
        return nil
    }

    /// 160x120 frames on a mid-gray background with soft bright blobs at the given pixels.
    func blobFrames(spots: [[(Int, Int)]], depthMM: UInt16 = 2000) -> (
        baseline: [LuminanceFrame], during: [LuminanceFrame]
    ) {
        let k = CameraIntrinsics(width: 160, height: 120, fx: 130, fy: 130, cx: 79.5, cy: 59.5)
        let depth = DepthMap(
            width: 80, height: 60, millimeters: .init(repeating: depthMM, count: 80 * 60),
            confidence: .init(repeating: 2, count: 80 * 60))
        func image(_ blobs: [(Int, Int)]) -> [UInt8] {
            var px = [UInt8](repeating: 0, count: 160 * 120)
            for y in 0..<120 {
                for x in 0..<160 {
                    var v = 90.0 + Double((x * 7 + y * 3) % 5)
                    for (bx, by) in blobs {
                        let d2 = Double((x - bx) * (x - bx) + (y - by) * (y - by))
                        v += 140 * exp(-d2 / 18)
                    }
                    px[y * 160 + x] = UInt8(min(255, v))
                }
            }
            return px
        }
        let baseline = (0..<2).map { _ in
            LuminanceFrame(
                intrinsics: k, cameraToWorld: matrix_identity_double4x4, pixels: image([]),
                depth: depth)
        }
        let during = spots.map {
            LuminanceFrame(
                intrinsics: k, cameraToWorld: matrix_identity_double4x4, pixels: image($0),
                depth: depth)
        }
        return (baseline, during)
    }
}
