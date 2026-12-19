import XCTest
import simd

@testable import AtlasCore

final class LedgerTests: XCTestCase {
    func frame(_ ledger: inout CaptureLedger) -> ScanFrame {
        ScanFrame(
            id: ledger.takeFrameID(), intrinsics: SyntheticHome.imageIntrinsics,
            cameraToWorld: matrix_identity_double4x4, depthWidth: 160, depthHeight: 120)
    }

    func testDiscardedRoomTakesItsPhotosAndHintsAndIdsAreNeverReused() {
        var ledger = CaptureLedger()
        let rooms = SyntheticHome.captures()

        let kept = ledger.beginAttempt()
        let a = frame(&ledger)
        ledger.addFrame(a, epoch: 1, attempt: kept)
        ledger.commit(rooms[0], attempt: kept)

        let rejected = ledger.beginAttempt()
        let b = frame(&ledger)
        let c = frame(&ledger)
        ledger.addFrame(b, epoch: 1, attempt: rejected)
        ledger.addFrame(c, epoch: 1, attempt: rejected)
        ledger.addHint(
            LightHint(entityID: "light.during_rejected", position: .zero), epoch: 1,
            attempt: rejected)
        ledger.addHint(
            LightHint(entityID: "light.between_rooms", position: .zero), epoch: 1, attempt: nil)

        let deleted = ledger.discard(attempt: rejected)
        XCTAssertEqual(
            Set(deleted), [b.image, b.depth, b.confidence, c.image, c.depth, c.confidence])
        XCTAssertEqual(ledger.frames(epoch: 1).map(\.id), [a.id])
        XCTAssertEqual(ledger.hints(epoch: 1).map(\.entityID), ["light.between_rooms"])
        XCTAssertEqual(ledger.captures.map(\.id), [rooms[0].id])

        let d = frame(&ledger)
        XCTAssertEqual(d.id, "frame_0004", "ids of discarded photos are not reused")
    }

    func testRemovingAKeptRoomRemovesItsPhotos() {
        var ledger = CaptureLedger()
        let rooms = SyntheticHome.captures()
        let first = ledger.beginAttempt()
        ledger.addFrame(frame(&ledger), epoch: 1, attempt: first)
        ledger.commit(rooms[0], attempt: first)
        let second = ledger.beginAttempt()
        let keep = frame(&ledger)
        ledger.addFrame(keep, epoch: 1, attempt: second)
        ledger.commit(rooms[1], attempt: second)

        let deleted = ledger.removeCapture(rooms[0].id)
        XCTAssertEqual(deleted.count, 3)
        XCTAssertEqual(ledger.captures.map(\.id), [rooms[1].id])
        XCTAssertEqual(ledger.frames(epoch: 1).map(\.id), [keep.id])
        XCTAssertTrue(ledger.removeCapture(UUID()).isEmpty)
    }

    func testExportOnlyCarriesTheExportedSession() throws {
        var ledger = CaptureLedger()
        var rooms = SyntheticHome.captures()
        rooms[2].epoch = 2
        let one = ledger.beginAttempt()
        ledger.addFrame(frame(&ledger), epoch: 1, attempt: one)
        ledger.commit(rooms[0], attempt: one)
        ledger.commit(rooms[1], attempt: one)
        ledger.addHint(LightHint(entityID: "light.first", position: .zero), epoch: 1, attempt: nil)
        let two = ledger.beginAttempt()
        ledger.addFrame(frame(&ledger), epoch: 2, attempt: two)
        ledger.commit(rooms[2], attempt: two)
        ledger.addHint(LightHint(entityID: "light.second", position: .zero), epoch: 2, attempt: two)

        let draft = LayoutBuilder.draft(ledger.captures)
        XCTAssertEqual(draft.epoch, 1)
        XCTAssertEqual(ledger.frames(epoch: draft.epoch).map(\.id), ["frame_0001"])
        XCTAssertEqual(ledger.hints(epoch: draft.epoch).map(\.entityID), ["light.first"])
        XCTAssertTrue(ledger.frames(epoch: nil).isEmpty)

        let other = LayoutBuilder.draft(ledger.captures, epoch: 2)
        XCTAssertEqual(ledger.frames(epoch: other.epoch).map(\.id), ["frame_0002"])
        XCTAssertEqual(ledger.hints(epoch: other.epoch).map(\.entityID), ["light.second"])
    }

    func testPruneAndReplaceHints() {
        var ledger = CaptureLedger()
        let f = frame(&ledger)
        let g = frame(&ledger)
        ledger.addFrame(f, epoch: 1, attempt: nil)
        ledger.addFrame(g, epoch: 1, attempt: nil)
        ledger.pruneFrames { $0.id == f.id }
        XCTAssertEqual(ledger.frames(epoch: 1).map(\.id), [g.id])

        ledger.addHint(
            LightHint(entityID: "light.a", position: SIMD3(1, 1, 1)), epoch: 1, attempt: nil)
        ledger.addHint(
            LightHint(entityID: "light.a", position: SIMD3(2, 2, 2)), epoch: 1, attempt: nil)
        XCTAssertEqual(ledger.hints(epoch: 1).map(\.position), [[2, 2, 2]])
        ledger.removeHint("light.a")
        XCTAssertTrue(ledger.hints(epoch: 1).isEmpty)
    }
}
