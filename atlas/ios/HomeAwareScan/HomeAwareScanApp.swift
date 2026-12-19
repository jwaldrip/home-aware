import SwiftUI

@main
struct HomeAwareScanApp: App {
    @State private var model = ScanModel(
        automation: Automation(arguments: ProcessInfo.processInfo.arguments))

    var body: some Scene {
        WindowGroup {
            RootView()
                .environment(model)
                .task { await model.runAutomationIfRequested() }
        }
    }
}

struct RootView: View {
    @Environment(ScanModel.self) private var model

    var body: some View {
        @Bindable var model = model
        NavigationStack(path: $model.path) {
            StartView()
                .navigationDestination(for: ScanModel.Screen.self) { screen in
                    switch screen {
                    case .capture: CaptureScreen()
                    case .review: ReviewView()
                    }
                }
        }
        .tint(Palette.accent)
    }
}

enum Palette {
    static let accent = Color(red: 0.11, green: 0.43, blue: 0.42)
    static let warning = Color(red: 0.72, green: 0.42, blue: 0.05)
    static let roomFills: [Color] = [
        Color(red: 0.80, green: 0.88, blue: 0.84), Color(red: 0.93, green: 0.86, blue: 0.74),
        Color(red: 0.84, green: 0.85, blue: 0.93), Color(red: 0.92, green: 0.82, blue: 0.84),
        Color(red: 0.86, green: 0.90, blue: 0.76), Color(red: 0.80, green: 0.87, blue: 0.92),
    ]
}
