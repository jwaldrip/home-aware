import Foundation
import simd

/// Bookkeeping for a multi-room walkthrough. Every photo and light hint is
/// tagged with the ARSession run (`epoch`) whose coordinates it uses and with
/// the room attempt it was taken during, so discarding or removing a room
/// also removes its photos and hints, and an export only ever carries data
/// from the one session it exports.
public struct CaptureLedger: Sendable, Equatable {
    public struct Frame: Sendable, Equatable {
        public var frame: ScanFrame
        public var epoch: Int
        public var attempt: Int?
    }

    public struct Hint: Sendable, Equatable {
        public var hint: LightHint
        public var epoch: Int
        public var attempt: Int?
    }

    public private(set) var captures: [CapturedRoomInput] = []
    public private(set) var frames: [Frame] = []
    public private(set) var hints: [Hint] = []
    /// Room attempt each kept capture came from.
    public private(set) var captureAttempts: [UUID: Int] = [:]
    private var nextFrame = 1
    private var nextAttempt = 1

    public init() {}

    /// Frame ids are never reused, even after frames are dropped, so a stale
    /// file can never be mistaken for a new photo.
    public mutating func takeFrameID() -> String {
        defer { nextFrame += 1 }
        return BundleWriter.frameID(nextFrame)
    }

    public mutating func beginAttempt() -> Int {
        defer { nextAttempt += 1 }
        return nextAttempt
    }

    public mutating func addFrame(_ frame: ScanFrame, epoch: Int, attempt: Int?) {
        frames.append(Frame(frame: frame, epoch: epoch, attempt: attempt))
    }

    /// One hint per entity; a new identification replaces the old one.
    public mutating func addHint(_ hint: LightHint, epoch: Int, attempt: Int?) {
        hints.removeAll { $0.hint.entityID == hint.entityID }
        hints.append(Hint(hint: hint, epoch: epoch, attempt: attempt))
    }

    public mutating func removeHint(_ entityID: String) {
        hints.removeAll { $0.hint.entityID == entityID }
    }

    /// Keeps a finished room. Its epoch must match the photos taken during the attempt.
    public mutating func commit(_ capture: CapturedRoomInput, attempt: Int) {
        captures.append(capture)
        captureAttempts[capture.id] = attempt
    }

    /// Drops a room attempt that produced no kept room. Returns the staged
    /// file paths (relative) that should be deleted.
    @discardableResult
    public mutating func discard(attempt: Int) -> [String] {
        let dropped = frames.filter { $0.attempt == attempt }
        frames.removeAll { $0.attempt == attempt }
        hints.removeAll { $0.attempt == attempt }
        return dropped.flatMap { [$0.frame.image, $0.frame.depth, $0.frame.confidence] }
    }

    /// Removes a kept room with the photos and hints taken while scanning it.
    @discardableResult
    public mutating func removeCapture(_ id: UUID) -> [String] {
        captures.removeAll { $0.id == id }
        guard let attempt = captureAttempts.removeValue(forKey: id) else { return [] }
        return discard(attempt: attempt)
    }

    /// Drops frames whose staged files are missing (failed writes).
    public mutating func pruneFrames(where missing: (ScanFrame) -> Bool) {
        frames.removeAll { missing($0.frame) }
    }

    public func frames(epoch: Int?) -> [ScanFrame] {
        guard let epoch else { return [] }
        return frames.filter { $0.epoch == epoch }.map(\.frame)
    }

    public func hints(epoch: Int?) -> [LightHint] {
        guard let epoch else { return [] }
        return hints.filter { $0.epoch == epoch }.map(\.hint)
    }

    /// Replaces everything with a prepared set (used by the synthetic example).
    public mutating func load(captures: [CapturedRoomInput], frames: [ScanFrame], epoch: Int) {
        self = CaptureLedger()
        let attempt = beginAttempt()
        for c in captures { commit(c, attempt: attempt) }
        for f in frames { addFrame(f, epoch: epoch, attempt: attempt) }
        nextFrame = frames.count + 1
    }
}
