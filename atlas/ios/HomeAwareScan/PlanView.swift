import AtlasCore
import SwiftUI

/// Draws the draft plan with -Z up and +X right, matching how Atlas draws it.
struct PlanView: View {
    let draft: DraftLayout
    var names: [String: String] = [:]
    var story: Int
    var northDeg: Double?

    var body: some View {
        Canvas { context, size in
            let rooms = draft.rooms.filter { $0.story == story }
            let points = rooms.flatMap(\.floor)
            guard let minX = points.map(\.x).min(), let maxX = points.map(\.x).max(),
                let minZ = points.map(\.y).min(), let maxZ = points.map(\.y).max()
            else { return }
            let margin = 18.0
            let scale = min(
                (size.width - 2 * margin) / max(maxX - minX, 0.1),
                (size.height - 2 * margin) / max(maxZ - minZ, 0.1))
            let ox = (size.width - (maxX - minX) * scale) / 2
            let oy = (size.height - (maxZ - minZ) * scale) / 2
            func pt(_ p: SIMD2<Double>) -> CGPoint {
                CGPoint(x: ox + (p.x - minX) * scale, y: oy + (p.y - minZ) * scale)
            }
            let roomIDs = Set(rooms.map(\.id))

            for (i, room) in rooms.enumerated() {
                var path = Path()
                path.addLines(room.floor.map(pt))
                path.closeSubpath()
                context.fill(path, with: .color(Palette.roomFills[i % Palette.roomFills.count]))
                context.stroke(
                    path, with: .color(.black.opacity(room.isSection ? 0.25 : 0.0)),
                    style: StrokeStyle(lineWidth: 1, dash: [4, 3]))
            }
            for wall in draft.walls where roomIDs.contains(wall.room) {
                var path = Path()
                path.move(to: pt(wall.a))
                path.addLine(to: pt(wall.b))
                context.stroke(path, with: .color(Color(white: 0.18)), lineWidth: 3)
            }
            for opening in draft.openings where opening.rooms.contains(where: roomIDs.contains) {
                let c = pt(opening.center.plan)
                let d = SIMD2(-opening.normal.y, opening.normal.x) * opening.width / 2
                var path = Path()
                path.move(to: pt(opening.center.plan - d))
                path.addLine(to: pt(opening.center.plan + d))
                let color: Color
                switch opening.kind {
                case .window: color = Color(red: 0.25, green: 0.55, blue: 0.85)
                case .door: color = opening.needsDecision ? Palette.warning : Palette.accent
                case .opening, .stairs: color = Color(red: 0.55, green: 0.45, blue: 0.75)
                }
                context.stroke(
                    path, with: .color(color),
                    style: StrokeStyle(
                        lineWidth: 6, lineCap: .round, dash: opening.proposed ? [6, 4] : []))
                if opening.needsDecision {
                    context.draw(
                        Text("?").font(.caption.bold()).foregroundStyle(Palette.warning),
                        at: CGPoint(x: c.x, y: c.y - 12))
                }
            }
            for room in rooms {
                let label = names[room.id] ?? room.name
                context.draw(
                    Text(label).font(.caption.weight(.semibold)),
                    at: pt(Polygon.centroid(room.floor)))
            }
            if let northDeg {
                // The top of the plan faces local -Z, whose bearing is north_deg; north is rotated by -north_deg.
                let center = CGPoint(x: size.width - 28, y: 28)
                let r = -northDeg * .pi / 180
                var arrow = Path()
                arrow.move(to: CGPoint(x: center.x + 14 * sin(r), y: center.y - 14 * cos(r)))
                arrow.addLine(to: CGPoint(x: center.x - 14 * sin(r), y: center.y + 14 * cos(r)))
                context.stroke(arrow, with: .color(.red), lineWidth: 2)
                context.draw(
                    Text("N").font(.caption2.bold()),
                    at: CGPoint(x: center.x + 22 * sin(r), y: center.y - 22 * cos(r)))
            }
        }
        .accessibilityElement()
        .accessibilityLabel(accessibilitySummary)
    }

    private var accessibilitySummary: String {
        let rooms = draft.rooms.filter { $0.story == story }
        let list = rooms.map { r in
            String(format: "%@, %.1f square meters", names[r.id] ?? r.name, Polygon.area(r.floor))
        }
        let doors = draft.openings.filter { $0.kind == .door }.count
        let windows = draft.openings.filter { $0.kind == .window }.count
        return "Floor plan, story \(story): " + list.joined(separator: "; ")
            + ". \(doors) doors, \(windows) windows."
    }
}
