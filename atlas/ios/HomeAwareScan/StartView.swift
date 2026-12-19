import SwiftUI

struct StartView: View {
    @Environment(ScanModel.self) private var model

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 24) {
                VStack(alignment: .leading, spacing: 8) {
                    Text("Walk your home once. Get one measured plan.")
                        .font(.title2.weight(.semibold))
                    Text(
                        "Scan each room in turn with LiDAR. The app keeps every room in one coordinate frame, pairs the doorways it sees from both sides and lets you name rooms before you export."
                    )
                    .foregroundStyle(.secondary)
                }

                StatusRow(
                    symbol: model.support.canScan
                        ? "checkmark.circle.fill" : "exclamationmark.triangle.fill",
                    tint: model.support.canScan ? Palette.accent : Palette.warning,
                    text: model.support.explanation
                )
                .accessibilityIdentifier("support-status")

                VStack(spacing: 12) {
                    Button {
                        model.beginCapture()
                    } label: {
                        Label("Scan rooms", systemImage: "camera.viewfinder")
                            .frame(maxWidth: .infinity)
                    }
                    .buttonStyle(.borderedProminent)
                    .controlSize(.large)
                    .disabled(!model.support.canScan || model.busy != nil)
                    .accessibilityHint(
                        model.support.canScan
                            ? "Starts a room-by-room LiDAR scan"
                            : "Unavailable: this device has no LiDAR"
                    )
                    .accessibilityIdentifier("scan-rooms")

                    Button {
                        Task { await model.openSyntheticExample() }
                    } label: {
                        Label("Open synthetic example", systemImage: "cube.transparent")
                            .frame(maxWidth: .infinity)
                    }
                    .buttonStyle(.bordered)
                    .controlSize(.large)
                    .disabled(model.busy != nil)
                    .accessibilityHint(
                        "Loads an invented three-room home with rendered photos and depth"
                    )
                    .accessibilityIdentifier("open-synthetic")
                }

                if let busy = model.busy {
                    HStack(spacing: 10) {
                        ProgressView()
                        Text(busy)
                    }
                    .accessibilityElement(children: .combine)
                }
                if let error = model.error {
                    StatusRow(symbol: "xmark.octagon.fill", tint: .red, text: error)
                }

                VStack(alignment: .leading, spacing: 10) {
                    Text("Privacy").font(.headline)
                    Text(
                        "Photos, depth and the plan stay on this device until you share the export yourself. Nothing is uploaded. Build the Atlas file on your own computer and import only that file into Home Assistant."
                    )
                    .font(.callout)
                    .foregroundStyle(.secondary)
                }
            }
            .padding(20)
        }
        .navigationTitle("Home Aware Scan")
    }
}

struct StatusRow: View {
    var symbol: String
    var tint: Color
    var text: String

    var body: some View {
        HStack(alignment: .firstTextBaseline, spacing: 10) {
            Image(systemName: symbol)
                .foregroundStyle(tint)
                .accessibilityHidden(true)
            Text(text)
                .fixedSize(horizontal: false, vertical: true)
        }
        .padding(12)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(tint.opacity(0.08), in: RoundedRectangle(cornerRadius: 10))
        .accessibilityElement(children: .combine)
    }
}
