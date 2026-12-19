import AtlasCore
import SwiftUI

struct ReviewView: View {
    @Environment(ScanModel.self) private var model
    @State private var story = 0
    @State private var confirmDiscard = false

    var body: some View {
        @Bindable var model = model
        Form {
            if let draft = model.draft {
                Section {
                    let stories = Array(Set(draft.rooms.map(\.story))).sorted()
                    if stories.count > 1 {
                        Picker("Story", selection: $story) {
                            ForEach(stories, id: \.self) { Text("Story \($0)").tag($0) }
                        }
                        .pickerStyle(.segmented)
                    }
                    PlanView(
                        draft: draft, names: model.names, story: story,
                        northDeg: model.northEnabled && model.northConfirmed ? model.northDeg : nil
                    )
                    .frame(height: 300)
                    .listRowInsets(EdgeInsets())
                    .accessibilityIdentifier("plan")
                    if model.isSynthetic {
                        Label(
                            "Synthetic example: invented rooms, rendered photos.",
                            systemImage: "cube.transparent"
                        )
                        .font(.footnote)
                    }
                } header: {
                    Text("Plan")
                } footer: {
                    Text(
                        "Dashed lines are links the app proposed between open areas. Amber doorways were seen from one room only. You can correct connections later in Atlas."
                    )
                }

                if !draft.issues.isEmpty {
                    Section("Check these") {
                        ForEach(Array(Set(draft.issues.map(\.message))).sorted(), id: \.self) {
                            message in
                            Label(message, systemImage: "exclamationmark.triangle").foregroundStyle(
                                Palette.warning)
                        }
                    }
                }

                if model.epochs.count > 1 {
                    Section {
                        Picker(
                            "Export session",
                            selection: Binding(
                                get: { draft.epoch ?? 1 }, set: { model.selectEpoch($0) })
                        ) {
                            ForEach(model.epochs, id: \.self) { e in
                                let n = model.captures.filter { $0.epoch == e }.count
                                Text("Session \(e) (\(n) room\(n == 1 ? "" : "s"))").tag(e)
                            }
                        }
                    } footer: {
                        Text(
                            "Rooms from different sessions have no shared position. Export one session at a time."
                        )
                    }
                }

                Section("Rooms") {
                    ForEach(draft.rooms) { room in
                        VStack(alignment: .leading, spacing: 4) {
                            TextField(
                                "Room name",
                                text: Binding(
                                    get: { model.names[room.id] ?? room.name },
                                    set: { model.names[room.id] = $0 })
                            )
                            .font(.body.weight(.medium))
                            .accessibilityLabel("Name for room \(room.name)")
                            Text(
                                String(
                                    format: "%.1f m² · ceiling %.2f m · story %d%@",
                                    Polygon.area(room.floor), room.height, room.story,
                                    room.isSection ? " · open area" : "")
                            )
                            .font(.footnote)
                            .foregroundStyle(.secondary)
                        }
                        .swipeActions {
                            if !model.isSynthetic {
                                Button("Remove", role: .destructive) {
                                    model.removeCapture(room.captureID)
                                }
                            }
                        }
                    }
                    ForEach(
                        Array(draft.splittableCaptures).sorted(by: { $0.uuidString < $1.uuidString }
                        ), id: \.self
                    ) { capture in
                        Toggle(
                            "Split open areas into separate rooms",
                            isOn: Binding(
                                get: { draft.splitCaptures.contains(capture) },
                                set: { model.setSplit(capture, $0) }))
                    }
                }

                if !model.pendingDecisions.isEmpty {
                    Section {
                        ForEach(model.pendingDecisions) { opening in
                            let room = draft.rooms.first { $0.id == opening.rooms[0] }
                            Picker(
                                "\(opening.kind == .door ? "Door" : "Opening") in \(room.map { model.names[$0.id] ?? $0.name } ?? "room")",
                                selection: Binding(
                                    get: { model.unpaired[opening.id] ?? .outside },
                                    set: { model.unpaired[opening.id] = $0 })
                            ) {
                                Text("Leads outside").tag(UnpairedChoice.outside)
                                Text("Leads to an unscanned room").tag(UnpairedChoice.omit)
                            }
                        }
                    } header: {
                        Text("Doorways seen from one side")
                    } footer: {
                        Text("Doorways to unscanned rooms are left out rather than guessed.")
                    }
                }

                Section {
                    Toggle("Set north", isOn: $model.northEnabled)
                    if model.northEnabled {
                        Stepper(value: $model.northDeg, in: 0...359, step: 1) {
                            Text("Top of the plan faces \(Int(model.northDeg))°")
                        }
                        Toggle("I checked this bearing", isOn: $model.northConfirmed)
                    }
                } header: {
                    Text("North")
                } footer: {
                    Text(
                        "Compass bearing of the plan's top edge. Home Aware uses it for sun-aware shading only after you confirm it here or in Atlas."
                    )
                }

                Section("Lights") {
                    if model.exportHints.isEmpty {
                        Text(
                            "No lights identified. This is optional; you can place lights in Atlas."
                        ).foregroundStyle(.secondary)
                    }
                    ForEach(model.exportHints, id: \.entityID) { hint in
                        HStack {
                            Label(hint.entityID, systemImage: "lightbulb")
                            Spacer()
                            Button("Remove", role: .destructive) { model.removeHint(hint.entityID) }
                                .buttonStyle(.borderless)
                        }
                    }
                    if model.isSynthetic {
                        Button("Identify the synthetic light (no network)") {
                            Task { await model.identifySyntheticLight() }
                        }
                        .accessibilityIdentifier("identify-synthetic")
                    }
                    if let message = model.identificationMessage {
                        Text(message).font(.footnote)
                    }
                }

                Section {
                    TextField("Export name", text: $model.title)
                    LabeledContent("Photos with depth", value: "\(model.availableFrames)")
                    Toggle("Include photos", isOn: $model.includePhotos)
                        .disabled(model.availableFrames == 0)
                    if model.availableFrames == 0 || !model.includePhotos {
                        Text(
                            "This export holds the measured plan only. Convert it with --metadata-only; Atlas then has no photographic view."
                        )
                        .font(.footnote)
                        .foregroundStyle(.secondary)
                    }
                    if model.skippedFramesWithoutDepth > 0 {
                        LabeledContent(
                            "Photos skipped (no depth)", value: "\(model.skippedFramesWithoutDepth)"
                        )
                    }
                    Button {
                        Task { await model.writeExport() }
                    } label: {
                        Label("Export .hascan", systemImage: "square.and.arrow.down").frame(
                            maxWidth: .infinity)
                    }
                    .buttonStyle(.borderedProminent)
                    .disabled(model.busy != nil)
                    .accessibilityIdentifier("export")
                    if let busy = model.busy {
                        HStack {
                            ProgressView()
                            Text(busy)
                        }
                    }
                    if let error = model.error { Text(error).foregroundStyle(.red) }
                    if let export = model.export {
                        VStack(alignment: .leading, spacing: 6) {
                            Label(
                                "Exported \(export.rooms) rooms, \(export.frames) photos, \(export.hints) lights",
                                systemImage: "checkmark.circle.fill"
                            )
                            .foregroundStyle(Palette.accent)
                            Text(
                                "Saved in Files › On My iPhone › Home Aware Scan › Exports as \(export.folder.lastPathComponent) and \(export.zip.lastPathComponent)."
                            )
                            .font(.footnote)
                            ShareLink(item: export.zip) {
                                Label("Share ZIP", systemImage: "square.and.arrow.up")
                            }
                        }
                        .accessibilityIdentifier("export-result")
                    }
                } header: {
                    Text("Export")
                } footer: {
                    Text(
                        "The export contains photos of your home. It stays visible in Files but is kept out of iCloud and device backups. Copy it to a private computer, convert it there and import only the resulting .haatlas into Home Assistant."
                    )
                }

                Section {
                    Button("Discard this scan", role: .destructive) { confirmDiscard = true }
                }
            } else {
                Text("No rooms captured yet.")
            }
        }
        // Nothing can change or leave while an export is being written.
        .disabled(model.exporting)
        .navigationTitle("Review")
        .navigationBarBackButtonHidden(true)
        .toolbar {
            ToolbarItem(placement: .cancellationAction) {
                Button("Done") { confirmDiscard = true }
                    .disabled(model.exporting)
            }
        }
        .confirmationDialog(
            "Discard this scan?", isPresented: $confirmDiscard, titleVisibility: .visible
        ) {
            Button("Discard", role: .destructive) { model.discardScan() }
            Button("Keep", role: .cancel) {}
        } message: {
            Text(
                model.exportedNames.isEmpty
                    ? "Rooms and photos have not been exported and will be removed."
                    : "Exports already written stay in Files (\(model.exportedNames.joined(separator: ", "))). Changes since the last export and the working copy are removed."
            )
        }
    }
}
