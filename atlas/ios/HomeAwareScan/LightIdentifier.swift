import AtlasCore
import Foundation
import Observation

/// One deliberate light identification: an off baseline, then frames sampled
/// while Home Aware pulses the chosen light. Sampling starts before the
/// request is sent and continues until the server confirms the pulse and its
/// off readback, so the on period is always covered.
@MainActor
@Observable
final class LightIdentifier {
    enum State: Equatable {
        case idle
        case baseline
        case pulsing
        case analysing
        case found(String)
        case failed(String)
    }

    private(set) var state: State = .idle
    static let baselineFrames = 6
    static let interval: Duration = .milliseconds(125)
    /// Longer than the server's own bound on the pulse and readback.
    static let requestDeadline: Duration = .seconds(25)

    @ObservationIgnored private var completion: Result<Void, Error>?

    var isRunning: Bool {
        switch state {
        case .baseline, .pulsing, .analysing: return true
        default: return false
        }
    }

    func reset() { state = .idle }

    func discardResult(_ message: String) { state = .failed(message) }

    /// `sample` returns the current camera frame; `request` performs the
    /// server call. Returns the light position in ARKit world coordinates.
    func run(
        sample: @escaping @MainActor () -> LuminanceFrame?,
        request: @escaping @Sendable () async throws -> Void
    ) async -> LightIdentification.Result? {
        state = .baseline
        completion = nil
        var baseline: [LuminanceFrame] = []
        var attempts = 0
        while baseline.count < Self.baselineFrames && attempts < Self.baselineFrames * 4 {
            attempts += 1
            if let f = sample() { baseline.append(f) }
            try? await Task.sleep(for: Self.interval)
        }
        guard baseline.count >= 2 else {
            state = .failed(
                "The camera is not delivering frames. Keep scanning a moment, then try again.")
            return nil
        }

        state = .pulsing
        let call = Task { @MainActor [weak self] in
            do {
                try await request()
                self?.completion = .success(())
            } catch {
                self?.completion = .failure(error)
            }
        }
        var during: [LuminanceFrame] = []
        let deadline = ContinuousClock.now.advanced(by: Self.requestDeadline)
        var finishedAt: ContinuousClock.Instant?
        while ContinuousClock.now < deadline {
            if let f = sample() {
                during.append(f)
                if during.count > 240 { during.removeFirst() }
            }
            if completion != nil && finishedAt == nil { finishedAt = .now }
            // A few frames after confirmation show the light back off.
            if let finishedAt, ContinuousClock.now >= finishedAt.advanced(by: .milliseconds(400)) {
                break
            }
            try? await Task.sleep(for: Self.interval)
        }
        guard let completion else {
            call.cancel()
            state = .failed(
                "Home Assistant did not confirm the pulse in time. Nothing was recorded.")
            return nil
        }
        if case .failure(let error) = completion {
            state = .failed(
                (error as? HomeAssistantClient.Failure)?.message ?? error.localizedDescription)
            return nil
        }

        state = .analysing
        let b = baseline
        let d = during
        let result = await Task.detached(priority: .userInitiated) {
            LightIdentification.analyze(baseline: b, during: d)
        }.value
        switch result {
        case .success(let r):
            state = .found(
                String(
                    format: "Light found %.1f m from the camera in %d bright frames.", r.depth,
                    r.onFrames))
            return r
        case .failure(let f):
            state = .failed(f.message)
            return nil
        }
    }
}
