import AtlasCore
import Foundation
import Observation
import simd

/// Session state for one walkthrough: captures, staged photos, the reviewed
/// layout and the export. Nothing here is persisted or uploaded; the
/// Home Assistant token lives only in memory for the app's lifetime.
@MainActor
@Observable
final class ScanModel {
    enum Screen: Hashable { case capture, review }

    var path: [Screen] = []
    let support = DeviceSupport.current
    let automation: Automation

    // Captured data
    private(set) var ledger = CaptureLedger()
    private(set) var isSynthetic = false
    private(set) var skippedFramesWithoutDepth = 0
    let staging: URL

    // Review state
    private(set) var draft: DraftLayout?
    // Any edit invalidates a shown export, which no longer matches what is on screen.
    var names: [String: String] = [:] { didSet { export = nil } }
    var unpaired: [String: UnpairedChoice] = [:] { didSet { export = nil } }
    private(set) var split: Set<UUID>?
    private(set) var selectedEpoch: Int?
    var title = "Home" { didSet { export = nil } }
    var northEnabled = false { didSet { export = nil } }
    var northDeg: Double = 0 { didSet { export = nil } }
    var northConfirmed = false { didSet { export = nil } }
    /// Off exports the plan only: no photos, so the converter needs `--metadata-only`.
    var includePhotos = true { didSet { export = nil } }
    /// Names of exports written in this session; they stay in Files after a discard.
    private(set) var exportedNames: [String] = []
    /// True while an export is being written; every edit, discard and navigation waits.
    private(set) var exporting = false
    @ObservationIgnored private var generation = 0

    // Status
    var busy: String?
    var error: String?
    private(set) var export: ExportResult?
    var identificationMessage: String?

    // Home Assistant connection for light identification (memory only).
    var haURL = ""
    var haToken = ""

    struct ExportResult: Equatable {
        var folder: URL
        var zip: URL
        var rooms: Int
        var frames: Int
        var hints: Int
    }

    var captures: [CapturedRoomInput] { ledger.captures }
    var frameCount: Int { ledger.frames.count }
    var frameLimitReached: Bool { ledger.frames.count >= FrameRecorder.maximumFrames }

    init(automation: Automation) {
        self.automation = automation
        staging = FileManager.default.temporaryDirectory.appendingPathComponent(
            "hascan-staging-\(UUID().uuidString)", isDirectory: true)
        try? FileManager.default.createDirectory(
            at: staging.appendingPathComponent("frames"), withIntermediateDirectories: true)
    }

    // MARK: Capture

    func beginCapture() {
        reset()
        path = [.capture]
    }

    func reset() {
        generation += 1
        ledger = CaptureLedger()
        isSynthetic = false
        skippedFramesWithoutDepth = 0
        draft = nil
        names = [:]
        unpaired = [:]
        split = nil
        selectedEpoch = nil
        export = nil
        error = nil
        identificationMessage = nil
        northEnabled = false
        northConfirmed = false
        northDeg = 0
        includePhotos = true
        title = "Home"
        try? FileManager.default.removeItem(at: staging)
        try? FileManager.default.createDirectory(
            at: staging.appendingPathComponent("frames"), withIntermediateDirectories: true)
    }

    func beginAttempt() -> Int { ledger.beginAttempt() }

    func takeFrameID() -> String { ledger.takeFrameID() }

    func commit(_ room: CapturedRoomInput, attempt: Int) {
        ledger.commit(room, attempt: attempt)
        rebuildDraft()
    }

    /// Throws away a room attempt with every photo and hint taken during it.
    func discard(attempt: Int) {
        deleteStaged(ledger.discard(attempt: attempt))
        rebuildDraft()
    }

    func removeCapture(_ id: UUID) {
        guard !exporting else { return }
        deleteStaged(ledger.removeCapture(id))
        rebuildDraft()
    }

    private func deleteStaged(_ paths: [String]) {
        for path in paths {
            try? FileManager.default.removeItem(at: staging.appendingPathComponent(path))
        }
    }

    func addFrame(_ frame: ScanFrame, epoch: Int, attempt: Int?) {
        ledger.addFrame(frame, epoch: epoch, attempt: attempt)
    }

    func noteFrameWithoutDepth() { skippedFramesWithoutDepth += 1 }

    func addHint(entityID: String, position: SIMD3<Double>, epoch: Int, attempt: Int?) {
        guard !exporting else { return }
        export = nil
        ledger.addHint(
            LightHint(entityID: entityID, position: position), epoch: epoch, attempt: attempt)
    }

    func removeHint(_ entityID: String) {
        guard !exporting else { return }
        export = nil
        ledger.removeHint(entityID)
    }

    func finishCapture() {
        // A photo whose files failed to write is dropped, never exported half-written.
        let fm = FileManager.default
        let staging = self.staging
        ledger.pruneFrames { frame in
            [frame.image, frame.depth, frame.confidence].contains {
                !fm.fileExists(atPath: staging.appendingPathComponent($0).path)
            }
        }
        rebuildDraft()
        path = [.review]
    }

    // MARK: Synthetic example

    func openSyntheticExample() async {
        reset()
        busy = "Rendering the synthetic example"
        let staging = self.staging
        let result = await Task.detached(priority: .userInitiated) {
            () -> Result<[ScanFrame], Error> in
            Result { try SyntheticHome.stageFrames(into: staging) }
        }.value
        busy = nil
        switch result {
        case .success(let rendered):
            isSynthetic = true
            title = "Synthetic home"
            ledger.load(captures: SyntheticHome.captures(), frames: rendered, epoch: 1)
            rebuildDraft()
            path = [.review]
        case .failure(let e):
            error = "The synthetic example could not be prepared: \(e.localizedDescription)"
        }
    }

    /// Runs light identification on synthetic frames. No network request is made.
    func identifySyntheticLight() async {
        identificationMessage = nil
        let outcome = await Task.detached(priority: .userInitiated) {
            () -> Result<LightIdentification.Result, LightIdentification.Failure> in
            let frames = SyntheticHome.identificationFrames()
            return LightIdentification.analyze(baseline: frames.baseline, during: frames.during)
        }.value
        switch outcome {
        case .success(let r):
            addHint(
                entityID: SyntheticHome.lightEntity, position: r.position, epoch: 1, attempt: nil)
            identificationMessage = String(
                format:
                    "Synthetic light found %.2f m away in %d bright frames. No device was contacted.",
                r.depth, r.onFrames)
        case .failure(let f):
            identificationMessage = f.message
        }
    }

    // MARK: Review

    var epochs: [Int] { Array(Set(captures.map(\.epoch))).sorted() }

    func selectEpoch(_ epoch: Int) {
        guard !exporting else { return }
        selectedEpoch = epoch
        rebuildDraft()
    }

    func setSplit(_ capture: UUID, _ on: Bool) {
        guard !exporting else { return }
        var current = split ?? draft?.splitCaptures ?? []
        if on { current.insert(capture) } else { current.remove(capture) }
        split = current
        rebuildDraft()
    }

    func rebuildDraft() {
        export = nil
        guard !captures.isEmpty else {
            draft = nil
            return
        }
        draft = LayoutBuilder.draft(captures, split: split, epoch: selectedEpoch)
    }

    var exportFrames: [ScanFrame] { includePhotos ? ledger.frames(epoch: draft?.epoch) : [] }
    var availableFrames: Int { ledger.frames(epoch: draft?.epoch).count }
    var exportHints: [LightHint] { ledger.hints(epoch: draft?.epoch) }
    var pendingDecisions: [DraftOpening] { draft?.openings.filter(\.needsDecision) ?? [] }

    // MARK: Export

    func buildBundle(created: Date = Date()) throws -> ScanBundle {
        guard let draft else { throw LayoutError.noRooms }
        let frames = exportFrames
        let layout = try LayoutBuilder.finalize(
            draft, names: names, unpaired: unpaired, reserved: Set(frames.map(\.id)))
        let north = northEnabled && northConfirmed
        let bearing = ((northDeg.truncatingRemainder(dividingBy: 360)) + 360).truncatingRemainder(
            dividingBy: 360)
        return ScanBundle(
            synthetic: isSynthetic,
            app: isSynthetic ? "Home Aware Scan (synthetic example)" : "Home Aware Scan",
            created: created,
            northDeg: north ? bearing : 0,
            northSource: north ? .user : .none,
            layout: layout,
            frames: frames,
            lightHints: exportHints
        )
    }

    nonisolated static var exportDirectory: URL {
        FileManager.default.urls(for: .documentDirectory, in: .userDomainMask)[0]
            .appendingPathComponent("Exports", isDirectory: true)
    }

    @discardableResult
    func writeExport() async -> ExportResult? {
        guard !exporting else { return nil }
        error = nil
        let bundle: ScanBundle
        do {
            bundle = try buildBundle()
        } catch LayoutError.noRooms {
            error = "There are no rooms to export yet."
            return nil
        } catch let LayoutError.invalid(problem) {
            error = "The layout is not valid yet: \(problem)"
            return nil
        } catch {
            self.error = error.localizedDescription
            return nil
        }
        busy = "Writing the export"
        exporting = true
        defer { exporting = false }
        let started = generation
        let staging = self.staging
        let title = self.title
        let result = await Task.detached(priority: .userInitiated) {
            () -> Result<(URL, URL), Error> in
            Result {
                // Unique names: an earlier export is never replaced. Exports stay
                // visible in Files but out of iCloud and device backups.
                let written = try BundleWriter.exportExcludedFromBackup(
                    bundle, staging: staging, into: ScanModel.exportDirectory, title: title)
                return (written.folder, written.zip)
            }
        }.value
        busy = nil
        switch result {
        case .success((let folder, let zip)):
            exportedNames.append(folder.lastPathComponent)
            // The scan was reset meanwhile: the files are written, but nothing is shown for a scan that is gone.
            guard started == generation else { return nil }
            let r = ExportResult(
                folder: folder, zip: zip, rooms: bundle.layout.rooms.count,
                frames: bundle.frames.count, hints: bundle.lightHints.count)
            export = r
            return r
        case .failure(let e):
            error = (e as? ExportError)?.description ?? e.localizedDescription
            return nil
        }
    }

    func discardScan() {
        guard !exporting else { return }
        reset()
        path = []
    }

    // MARK: Automation (simulator UI checks)

    func runAutomationIfRequested() async {
        guard let flow = automation.flow else { return }
        var status: [String: Any] = [
            "flow": flow.rawValue, "lidar": support.sceneDepth, "roomplan": support.roomPlan,
        ]
        await openSyntheticExample()
        status["rooms_in_review"] = draft?.rooms.map(\.name) ?? []
        status["pending_decisions"] = pendingDecisions.count
        if flow == .identify || flow == .export {
            await identifySyntheticLight()
            status["identification"] = identificationMessage ?? ""
        }
        if flow == .export {
            // Discard and edits are refused while the export is in flight.
            let writing = Task { await self.writeExport() }
            await Task.yield()
            status["exporting_seen"] = exporting
            discardScan()
            removeHint(SyntheticHome.lightEntity)
            status["discard_refused_while_exporting"] = draft != nil && path == [.review]
            status["hint_kept_while_exporting"] = exportHints.count == 1
            if let r = await writing.value {
                status["export_folder"] = r.folder.lastPathComponent
                status["export_zip"] = r.zip.lastPathComponent
                status["exported_rooms"] = r.rooms
                status["exported_frames"] = r.frames
                status["exported_hints"] = r.hints
                status["backup_excluded"] = [ScanModel.exportDirectory, r.folder, r.zip].allSatisfy(
                    BundleWriter.isExcludedFromBackup)
                // A second export of the same name never replaces the first.
                if let second = await writeExport() {
                    status["second_export_folder"] = second.folder.lastPathComponent
                    status["first_export_still_present"] = FileManager.default.fileExists(
                        atPath: r.zip.path)
                }
                title = "Synthetic home edited"
                status["export_cleared_after_edit"] = export == nil
                status["exported_names"] = exportedNames
            }
        }
        status["error"] = error ?? NSNull()
        status["ok"] = error == nil
        automation.writeStatus(status)
    }
}

/// Launch arguments used to drive the UI on a simulator without touch input:
/// `-HomeAwareScanDemo review|identify|export`.
struct Automation {
    enum Flow: String { case review, identify, export }
    let flow: Flow?

    init(arguments: [String]) {
        if let i = arguments.firstIndex(of: "-HomeAwareScanDemo"), i + 1 < arguments.count {
            flow = Flow(rawValue: arguments[i + 1])
        } else {
            flow = nil
        }
    }

    func writeStatus(_ status: [String: Any]) {
        let url = FileManager.default.urls(for: .documentDirectory, in: .userDomainMask)[0]
            .appendingPathComponent("automation-status.json")
        if let data = try? JSONSerialization.data(
            withJSONObject: status, options: [.prettyPrinted, .sortedKeys])
        {
            try? data.write(to: url, options: .atomic)
        }
    }
}
