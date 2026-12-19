import AtlasCore
import RoomPlan
import SwiftUI

struct CaptureScreen: View {
    @Environment(ScanModel.self) private var model
    @Environment(\.scenePhase) private var scenePhase
    @State private var controller = CaptureController()
    @State private var showIdentify = false
    @State private var confirmLeave = false

    var body: some View {
        ZStack(alignment: .bottom) {
            RoomCaptureRepresentable(view: controller.captureView)
                .ignoresSafeArea()
                .accessibilityLabel("Camera view with RoomPlan guidance")

            VStack(alignment: .leading, spacing: 10) {
                if let notice = controller.notice {
                    StatusRow(symbol: "info.circle.fill", tint: Palette.warning, text: notice)
                }
                HStack {
                    Label(controller.trackingText, systemImage: "location.viewfinder")
                    Spacer()
                    Text(
                        "\(model.captures.count) room\(model.captures.count == 1 ? "" : "s") · \(model.frameCount) photos"
                    )
                }
                .font(.footnote.weight(.medium))
                .accessibilityElement(children: .combine)

                if controller.photosWithoutDepthThisRoom > 0 {
                    Text(
                        "\(controller.photosWithoutDepthThisRoom) photos in this pass arrived without LiDAR depth and were skipped. \(controller.photosThisRoom) were kept."
                    )
                    .font(.footnote)
                }
                if model.frameLimitReached {
                    Text("Photo limit reached. Rooms are still measured.").font(.footnote)
                }

                controls
            }
            .padding(14)
            .background(.regularMaterial, in: RoundedRectangle(cornerRadius: 16))
            .padding(12)

            if showIdentify {
                IdentifyPanel(controller: controller, isPresented: $showIdentify)
                    .padding(12)
                    .transition(.move(edge: .bottom))
            }
        }
        .navigationTitle(title)
        .navigationBarTitleDisplayMode(.inline)
        .navigationBarBackButtonHidden(true)
        .toolbar {
            ToolbarItem(placement: .cancellationAction) {
                Button("Leave") { confirmLeave = true }
            }
            ToolbarItem(placement: .primaryAction) {
                Button {
                    withAnimation { showIdentify.toggle() }
                } label: {
                    Label("Identify a light", systemImage: "lightbulb")
                }
                .disabled(![.scanning, .betweenRooms, .photoPass].contains(controller.phase))
            }
        }
        .confirmationDialog(
            "Leave scanning?", isPresented: $confirmLeave, titleVisibility: .visible
        ) {
            if !model.captures.isEmpty || controller.phase == .scanning {
                Button("Review rooms") { controller.finish() }
            }
            Button("Discard everything", role: .destructive) {
                controller.leave()
                model.discardScan()
            }
            Button("Keep scanning", role: .cancel) {}
        } message: {
            Text(
                controller.phase == .scanning
                    ? "The room in progress is measured and kept if you review now."
                    : "Nothing leaves this device.")
        }
        .onAppear {
            controller.attach(model)
            if controller.phase == .ready { controller.startRoom() }
        }
        .onDisappear { controller.leave() }
        .onChange(of: scenePhase) { _, phase in
            if phase == .background { controller.appDidLeaveForeground() }
        }
    }

    private var title: String {
        switch controller.phase {
        case .scanning: return "Scanning room \(model.captures.count + 1)"
        case .photoPass: return "Photos for the last room"
        default: return "Rooms"
        }
    }

    @ViewBuilder private var controls: some View {
        switch controller.phase {
        case .ready, .finishing:
            ProgressView()
        case .scanning:
            HStack {
                Button(role: .destructive) {
                    controller.cancelRoom()
                } label: {
                    Text("Discard room")
                }
                .buttonStyle(.bordered)
                Spacer()
                Button {
                    controller.doneWithRoom()
                } label: {
                    Label("Room done", systemImage: "checkmark")
                }
                .buttonStyle(.borderedProminent)
                .accessibilityIdentifier("room-done")
            }
        case .processing:
            HStack(spacing: 8) {
                ProgressView()
                Text("Measuring the room")
            }
        case .photoPass:
            Text("Move slowly around the room. A photo with depth is kept every 40 cm or 15°.")
                .font(.footnote)
            Button {
                controller.endPhotoPass()
            } label: {
                Label("Done taking photos", systemImage: "checkmark")
            }
            .buttonStyle(.borderedProminent)
        case .betweenRooms, .failed:
            if case .failed(let message) = controller.phase {
                Text(message).font(.footnote)
            }
            if controller.canTakePhotos {
                Button {
                    controller.startPhotoPass()
                } label: {
                    Label(
                        "Take photos with depth for the last room",
                        systemImage: "camera.on.rectangle")
                }
                .buttonStyle(.bordered)
                .accessibilityHint(
                    "Optional. Photos feed the photographic view in Atlas; the plan does not need them."
                )
            }
            HStack {
                Button {
                    controller.startRoom()
                } label: {
                    Label("Scan next room", systemImage: "plus")
                }
                .buttonStyle(.bordered)
                Spacer()
                Button {
                    controller.finish()
                } label: {
                    Label("Review", systemImage: "list.bullet.rectangle")
                }
                .buttonStyle(.borderedProminent)
                .disabled(model.captures.isEmpty)
            }
            Text(
                "Walk to the next room through the doorway without covering the camera so both rooms stay aligned."
            )
            .font(.footnote)
            .foregroundStyle(.secondary)
        }
    }
}

struct RoomCaptureRepresentable: UIViewRepresentable {
    let view: RoomCaptureView
    func makeUIView(context: Context) -> RoomCaptureView { view }
    func updateUIView(_ uiView: RoomCaptureView, context: Context) {}
}

/// Asks Home Aware to pulse one chosen light while the camera watches.
struct IdentifyPanel: View {
    @Environment(ScanModel.self) private var model
    let controller: CaptureController
    @Binding var isPresented: Bool
    @State private var identifier = LightIdentifier()
    @State private var entityID = "light."
    @State private var confirm = false
    @State private var validation: String?

    var body: some View {
        @Bindable var model = model
        VStack(alignment: .leading, spacing: 10) {
            HStack {
                Text("Identify a light").font(.headline)
                Spacer()
                Button {
                    isPresented = false
                } label: {
                    Image(systemName: "xmark.circle.fill")
                }
                .accessibilityLabel("Close")
                .disabled(identifier.isRunning)
            }
            Text(
                "Point the camera at one light that is off. Home Aware switches only that light on briefly, then back off. Nothing else is changed."
            )
            .font(.footnote)
            .foregroundStyle(.secondary)
            TextField("https://homeassistant.example:8123", text: $model.haURL)
                .textContentType(.URL)
                .keyboardType(.URL)
                .textInputAutocapitalization(.never)
                .autocorrectionDisabled()
                .accessibilityLabel("Home Assistant address")
            SecureField("Long-lived access token (kept in memory only)", text: $model.haToken)
                .textInputAutocapitalization(.never)
                .autocorrectionDisabled()
                .accessibilityLabel("Access token")
            TextField("light.kitchen_ceiling", text: $entityID)
                .textInputAutocapitalization(.never)
                .autocorrectionDisabled()
                .accessibilityLabel("Light entity ID")
            if let validation { Text(validation).font(.footnote).foregroundStyle(.red) }

            switch identifier.state {
            case .idle: EmptyView()
            case .baseline: progress("Measuring the room with the light off")
            case .pulsing: progress("Waiting for Home Aware to pulse the light. Hold still.")
            case .analysing: progress("Finding the light")
            case .found(let m):
                StatusRow(
                    symbol: "lightbulb.fill", tint: Palette.accent,
                    text: m + " Saved as a proposal for Atlas.")
            case .failed(let m):
                StatusRow(symbol: "exclamationmark.triangle.fill", tint: Palette.warning, text: m)
            }

            Button {
                validation = validate()
                if validation == nil { confirm = true }
            } label: {
                Label("Identify", systemImage: "lightbulb.max").frame(maxWidth: .infinity)
            }
            .buttonStyle(.borderedProminent)
            .disabled(identifier.isRunning)
        }
        .padding(14)
        .background(.thickMaterial, in: RoundedRectangle(cornerRadius: 16))
        .alert("Switch \(entityID) on briefly?", isPresented: $confirm) {
            Button("Pulse this light") { Task { await run() } }
            Button("Cancel", role: .cancel) {}
        } message: {
            Text(
                "Home Aware turns this one light on for about two seconds and back off. It refuses lights that are on, grouped, protected, held or in a sleeping room. If the room is on a manual hold, resume automation first."
            )
        }
    }

    private func progress(_ text: String) -> some View {
        HStack(spacing: 8) {
            ProgressView()
            Text(text).font(.footnote)
        }
    }

    private func validate() -> String? {
        if case .failure(let f) = HomeAssistantClient.make(url: model.haURL, token: model.haToken) {
            return f.message
        }
        if !LightEntity.isValid(entityID) { return HomeAssistantClient.Failure.badEntity.message }
        return nil
    }

    private func run() async {
        guard
            case .success(let client) = HomeAssistantClient.make(
                url: model.haURL, token: model.haToken)
        else { return }
        let entity = entityID
        let epoch = controller.epoch
        let attempt = controller.currentAttempt
        let result = await identifier.run(
            sample: { [controller] in controller.currentLuminanceFrame() },
            request: { try await client.identify(entityID: entity) })
        guard let result else { return }
        // A tracking change during identification means the position no longer
        // shares coordinates with the rooms; keep nothing.
        guard controller.epoch == epoch, controller.currentAttempt == attempt || attempt == nil
        else {
            identifier.discardResult(
                "Tracking changed during identification, so the position was not kept. Try again.")
            return
        }
        model.addHint(entityID: entity, position: result.position, epoch: epoch, attempt: attempt)
    }
}
