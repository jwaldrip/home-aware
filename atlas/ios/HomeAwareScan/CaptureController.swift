import ARKit
import AtlasCore
import Foundation
import Observation
import RoomPlan
import UIKit

/// Drives RoomPlan across several rooms on one ARSession so every room shares
/// one coordinate frame.
///
/// Every room attempt owns the photos and hints taken during it. If tracking
/// is lost or restarts while a room is being scanned, that attempt is thrown
/// away with its photos, and later rooms get a new epoch so they are never
/// silently joined to earlier ones.
@MainActor
@Observable
final class CaptureController: NSObject {
    enum Phase: Equatable {
        case ready
        case scanning
        case processing
        case betweenRooms
        /// Extra photos with LiDAR depth for the last room, on the same tracked session.
        case photoPass
        case finishing
        case failed(String)
    }

    private(set) var phase: Phase = .ready
    private(set) var epoch = 1
    private(set) var notice: String?
    private(set) var trackingText = "Starting"

    let arSession = ARSession()
    @ObservationIgnored private(set) lazy var captureView: RoomCaptureView = {
        let view = RoomCaptureView(frame: .zero, arSession: arSession)
        view.delegate = self
        return view
    }()

    /// The room attempt photos and hints are attributed to; nil between rooms.
    @ObservationIgnored private(set) var currentAttempt: Int?
    @ObservationIgnored private var attemptEpoch = 1
    @ObservationIgnored private var attemptCompromised = false
    @ObservationIgnored private var discardNext = false
    @ObservationIgnored private var finishAfterProcessing = false
    @ObservationIgnored private var trackingLost = false
    @ObservationIgnored private var sessionID: UUID?
    @ObservationIgnored private weak var model: ScanModel?
    @ObservationIgnored private var recorder: FrameRecorder?
    @ObservationIgnored private var timer: Timer?
    /// Last kept room, which a photo pass adds photos to.
    @ObservationIgnored private var lastRoom: (attempt: Int, epoch: Int)?
    /// Pose seen just before RoomPlan (re)configured the session, and when.
    @ObservationIgnored private var lastPose: simd_float4x4?
    @ObservationIgnored private var reconfiguredAt: Date?
    /// Photos the last room attempt kept and skipped for missing depth.
    private(set) var photosThisRoom = 0
    private(set) var photosWithoutDepthThisRoom = 0

    /// A photo pass is possible for the last kept room while its session is current.
    var canTakePhotos: Bool {
        guard phase == .betweenRooms, let lastRoom, lastRoom.epoch == epoch,
            model?.frameLimitReached == false
        else { return false }
        return ARWorldTrackingConfiguration.supportsFrameSemantics(.sceneDepth)
    }

    func attach(_ model: ScanModel) {
        guard self.model == nil else { return }
        self.model = model
        recorder = FrameRecorder(staging: model.staging)
    }

    // MARK: Room flow

    func startRoom() {
        guard let model else { return }
        notice = nil
        discardNext = false
        attemptCompromised = false
        attemptEpoch = epoch
        currentAttempt = model.beginAttempt()
        photosThisRoom = 0
        photosWithoutDepthThisRoom = 0
        recorder?.reset()
        reconfiguredAt = Date()
        captureView.captureSession.run(configuration: RoomCaptureSession.Configuration())
        phase = .scanning
        startPolling()
    }

    /// Stops the current room and keeps it; the ARSession keeps tracking.
    func doneWithRoom() {
        guard phase == .scanning else { return }
        phase = .processing
        captureView.captureSession.stop(pauseARSession: false)
    }

    /// Stops the current room and throws it away with its photos and hints.
    func cancelRoom() {
        guard phase == .scanning else { return }
        discardNext = true
        phase = .processing
        captureView.captureSession.stop(pauseARSession: false)
    }

    /// Runs world tracking with scene depth on the same session, without
    /// resetting tracking, so photos line up with the room just measured.
    func startPhotoPass() {
        guard canTakePhotos, let lastRoom else { return }
        let config = ARWorldTrackingConfiguration()
        config.frameSemantics.insert(.sceneDepth)
        reconfiguredAt = Date()
        arSession.run(config, options: [])
        currentAttempt = lastRoom.attempt
        attemptEpoch = lastRoom.epoch
        attemptCompromised = false
        photosThisRoom = 0
        photosWithoutDepthThisRoom = 0
        recorder?.reset()
        notice = nil
        phase = .photoPass
        startPolling()
    }

    func endPhotoPass(_ message: String? = nil) {
        guard phase == .photoPass else { return }
        recorder?.flush()
        currentAttempt = nil
        phase = .betweenRooms
        if let message { notice = message }
    }

    func finish() {
        if phase == .photoPass { endPhotoPass() }
        if phase == .scanning {
            finishAfterProcessing = true
            doneWithRoom()
        } else {
            wrapUp()
        }
    }

    func leave() {
        stopPolling()
        captureView.captureSession.stop()
        arSession.pause()
    }

    private func wrapUp() {
        phase = .finishing
        leave()
        recorder?.flush()
        model?.finishCapture()
    }

    /// ARKit interrupts tracking in the background: drop the room in progress
    /// and treat what follows as a separate session.
    func appDidLeaveForeground() {
        if phase == .scanning {
            attemptCompromised = true
            cancelRoom()
        }
        startNewEpoch(
            "Scanning was interrupted. Rooms you scan next are kept separate because their position relative to earlier rooms is unknown."
        )
    }

    private func startNewEpoch(_ message: String) {
        epoch += 1
        notice = message
        recorder?.reset()
    }

    // MARK: Frames and tracking

    private func startPolling() {
        guard timer == nil else { return }
        timer = Timer.scheduledTimer(withTimeInterval: 0.25, repeats: true) { [weak self] _ in
            MainActor.assumeIsolated { self?.poll() }
        }
    }

    private func stopPolling() {
        timer?.invalidate()
        timer = nil
    }

    private func markTrackingLost() {
        trackingLost = true
        if phase == .scanning { attemptCompromised = true }
        if phase == .photoPass {
            endPhotoPass(
                "Tracking was lost, so the photo pass stopped. Photos taken before that were kept.")
        }
    }

    private func poll() {
        guard let frame = arSession.currentFrame else { return }
        if let id = sessionID, id != arSession.identifier { markTrackingLost() }
        sessionID = arSession.identifier
        // A reconfiguration that silently moved the world origin shows up as a
        // jump in the camera pose; treat it as lost tracking.
        if let since = reconfiguredAt {
            if Date().timeIntervalSince(since) > 2 {
                reconfiguredAt = nil
            } else if let before = lastPose, case .normal = frame.camera.trackingState,
                simd_distance(before.columns.3, frame.camera.transform.columns.3) > 0.75
            {
                reconfiguredAt = nil
                markTrackingLost()
            }
        }
        if reconfiguredAt == nil, case .normal = frame.camera.trackingState {
            lastPose = frame.camera.transform
        }
        switch frame.camera.trackingState {
        case .normal:
            trackingText = "Tracking"
            if trackingLost {
                trackingLost = false
                startNewEpoch(
                    phase == .scanning || attemptCompromised
                        ? "Tracking was lost during this room, so it will not be kept. Finish or discard it, then scan it again."
                        : "Tracking was lost. Rooms you scan next are kept separate because their position relative to earlier rooms is unknown."
                )
            }
        case .notAvailable:
            trackingText = "Tracking unavailable"
            markTrackingLost()
        case .limited(let reason):
            switch reason {
            case .excessiveMotion: trackingText = "Slow down"
            case .insufficientFeatures: trackingText = "Point at more detail or add light"
            case .initializing: trackingText = "Starting"
            case .relocalizing:
                trackingText = "Relocalizing"
                markTrackingLost()
            @unknown default: trackingText = "Tracking limited"
            }
        }
        guard phase == .scanning || phase == .photoPass, !attemptCompromised,
            let attempt = currentAttempt, let model,
            let recorder, !model.frameLimitReached
        else { return }
        switch recorder.consider(frame, id: { model.takeFrameID() }) {
        case .recorded(let record):
            model.addFrame(record, epoch: attemptEpoch, attempt: attempt)
            photosThisRoom += 1
        case .noDepth:
            model.noteFrameWithoutDepth()
            photosWithoutDepthThisRoom += 1
        case .unchanged: break
        }
    }

    func currentLuminanceFrame() -> LuminanceFrame? {
        arSession.currentFrame.flatMap { FrameConversion.luminance($0) }
    }

    // MARK: Results

    fileprivate func handle(room: CapturedRoom?, error: Error?) {
        guard let model, let attempt = currentAttempt else { return }
        currentAttempt = nil
        defer {
            if finishAfterProcessing {
                finishAfterProcessing = false
                wrapUp()
            }
        }
        recorder?.flush()
        if let captureError = error as? RoomCaptureSession.CaptureError,
            captureError == .worldTrackingFailure
        {
            attemptCompromised = true
        }
        if discardNext || attemptCompromised {
            let compromised = attemptCompromised
            discardNext = false
            model.discard(attempt: attempt)
            phase = .betweenRooms
            notice =
                compromised
                ? "Tracking was lost while scanning that room, so it and its photos were discarded. Scan it again."
                : "That room and its photos were discarded."
            if compromised && error != nil { startNewEpoch(notice ?? "") }
            return
        }
        guard let room else {
            model.discard(attempt: attempt)
            phase = .failed(
                "RoomPlan could not finish that room\(error.map { ": \($0.localizedDescription)" } ?? "."). Its photos were discarded."
            )
            return
        }
        var input = RoomPlanAdapter.convert(
            room, epoch: attemptEpoch, index: model.captures.count + 1)
        input.epoch = attemptEpoch
        if input.floor.isEmpty && !input.surfaces.contains(where: { $0.kind == .wall }) {
            model.discard(attempt: attempt)
            notice =
                "No walls or floor were measured in that room, so it and its photos were not kept."
        } else {
            model.commit(input, attempt: attempt)
            lastRoom = (attempt, attemptEpoch)
            if let error {
                notice =
                    "RoomPlan reported a problem but kept the room: \(error.localizedDescription)"
            }
        }
        phase = .betweenRooms
    }
}

extension CaptureController: RoomCaptureViewDelegate {
    nonisolated func captureView(
        shouldPresent roomDataForProcessing: CapturedRoomData, error: Error?
    ) -> Bool { true }

    nonisolated func captureView(didPresent processedResult: CapturedRoom, error: Error?) {
        Task { @MainActor in self.handle(room: processedResult, error: error) }
    }

    nonisolated func encode(with coder: NSCoder) {}

    // RoomCaptureViewDelegate inherits NSCoding; this controller is never archived.
    nonisolated convenience init?(coder: NSCoder) { return nil }
}
