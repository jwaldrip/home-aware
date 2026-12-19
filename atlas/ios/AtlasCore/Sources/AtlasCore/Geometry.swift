import Foundation
import simd

/// Plan-space polygon helpers. Points are `[x, z]` stored as `SIMD2(x, z)`.
public enum Polygon {
    public static func signedArea(_ p: [SIMD2<Double>]) -> Double {
        guard p.count >= 3 else { return 0 }
        var sum = 0.0
        for i in 0..<p.count {
            let a = p[i]
            let b = p[(i + 1) % p.count]
            sum += a.x * b.y - b.x * a.y
        }
        return sum / 2
    }

    public static func area(_ p: [SIMD2<Double>]) -> Double { abs(signedArea(p)) }

    /// Area-weighted centroid; vertex mean for degenerate input.
    public static func centroid(_ p: [SIMD2<Double>]) -> SIMD2<Double> {
        let a = signedArea(p)
        guard abs(a) > 1e-12 else {
            return p.isEmpty ? .zero : p.reduce(.zero, +) / Double(p.count)
        }
        var c = SIMD2<Double>.zero
        for i in 0..<p.count {
            let u = p[i]
            let v = p[(i + 1) % p.count]
            let cross = u.x * v.y - v.x * u.y
            c += (u + v) * cross
        }
        return c / (6 * a)
    }

    /// Even-odd point-in-polygon test.
    public static func contains(_ p: [SIMD2<Double>], _ q: SIMD2<Double>) -> Bool {
        guard p.count >= 3 else { return false }
        var inside = false
        var j = p.count - 1
        for i in 0..<p.count {
            let a = p[i]
            let b = p[j]
            if (a.y > q.y) != (b.y > q.y) {
                let x = (b.x - a.x) * (q.y - a.y) / (b.y - a.y) + a.x
                if q.x < x { inside.toggle() }
            }
            j = i
        }
        return inside
    }

    /// Removes repeated points and nearly collinear vertices.
    public static func simplify(_ input: [SIMD2<Double>], tolerance: Double = 0.01) -> [SIMD2<
        Double
    >] {
        var p: [SIMD2<Double>] = []
        for q in input where p.last.map({ simd_distance($0, q) > tolerance }) ?? true {
            p.append(q)
        }
        if p.count > 1, simd_distance(p[0], p[p.count - 1]) <= tolerance { p.removeLast() }
        var changed = true
        while changed && p.count > 3 {
            changed = false
            for i in 0..<p.count {
                let a = p[(i + p.count - 1) % p.count]
                let b = p[i]
                let c = p[(i + 1) % p.count]
                let ac = c - a
                let len = simd_length(ac)
                let off = len > 1e-12 ? abs(cross(ac, b - a)) / len : simd_distance(a, b)
                if off <= tolerance {
                    p.remove(at: i)
                    changed = true
                    break
                }
            }
        }
        return p
    }

    /// True when no two non-adjacent edges touch and no edge is degenerate.
    public static func isSimple(_ p: [SIMD2<Double>]) -> Bool {
        let n = p.count
        guard n >= 3, area(p) > 1e-6 else { return false }
        for i in 0..<n {
            let a = p[i]
            let b = p[(i + 1) % n]
            if simd_distance(a, b) < 1e-9 { return false }
            for j in (i + 1)..<n {
                if j == i || (j + 1) % n == i || j == (i + 1) % n { continue }
                if segmentsTouch(a, b, p[j], p[(j + 1) % n]) { return false }
            }
        }
        return true
    }

    /// Keeps the part of `p` on the side where `dot(x - origin, normal) <= 0`
    /// (Sutherland-Hodgman against one half-plane).
    public static func clip(_ p: [SIMD2<Double>], origin: SIMD2<Double>, normal: SIMD2<Double>)
        -> [SIMD2<Double>]
    {
        guard !p.isEmpty else { return [] }
        var out: [SIMD2<Double>] = []
        let side = { (q: SIMD2<Double>) in simd_dot(q - origin, normal) }
        for i in 0..<p.count {
            let a = p[i]
            let b = p[(i + 1) % p.count]
            let sa = side(a)
            let sb = side(b)
            if sa <= 0 { out.append(a) }
            if (sa < 0 && sb > 0) || (sa > 0 && sb < 0) {
                out.append(a + (b - a) * (sa / (sa - sb)))
            }
        }
        return out
    }

    /// Splits a floor into Voronoi cells around `centers`. Returns nil when a
    /// cell would be empty, disconnected or not simple, so callers keep the
    /// room whole instead of guessing.
    public static func partition(_ floor: [SIMD2<Double>], centers: [SIMD2<Double>]) -> [[SIMD2<
        Double
    >]]? {
        guard centers.count >= 2 else { return nil }
        var cells: [[SIMD2<Double>]] = []
        for (i, ci) in centers.enumerated() {
            var cell = floor
            for (j, cj) in centers.enumerated() where j != i {
                guard simd_distance(ci, cj) > 1e-6 else { return nil }
                cell = clip(cell, origin: (ci + cj) / 2, normal: cj - ci)
            }
            cell = simplify(cell)
            guard isSimple(cell), area(cell) > 0.25 else { return nil }
            cells.append(cell)
        }
        let total = cells.reduce(0) { $0 + area($1) }
        guard abs(total - area(floor)) < max(0.01, area(floor) * 0.001) else { return nil }
        return cells
    }

    /// Longest stretch of boundary shared by two polygons (collinear,
    /// overlapping edges within `tolerance`), as a segment.
    public static func sharedEdge(
        _ a: [SIMD2<Double>], _ b: [SIMD2<Double>], tolerance: Double = 0.02
    ) -> (SIMD2<Double>, SIMD2<Double>)? {
        var best: (SIMD2<Double>, SIMD2<Double>)?
        var bestLength = 0.0
        for i in 0..<a.count {
            let p0 = a[i]
            let p1 = a[(i + 1) % a.count]
            let d = p1 - p0
            let len = simd_length(d)
            guard len > 1e-9 else { continue }
            let u = d / len
            for j in 0..<b.count {
                let q0 = b[j]
                let q1 = b[(j + 1) % b.count]
                guard abs(cross(u, q0 - p0)) <= tolerance, abs(cross(u, q1 - p0)) <= tolerance
                else { continue }
                let t0 = max(0, min(simd_dot(q0 - p0, u), simd_dot(q1 - p0, u)))
                let t1 = min(len, max(simd_dot(q0 - p0, u), simd_dot(q1 - p0, u)))
                if t1 - t0 > bestLength {
                    bestLength = t1 - t0
                    best = (p0 + u * t0, p0 + u * t1)
                }
            }
        }
        return best
    }

    /// Distance from a point to the polygon boundary.
    public static func boundaryDistance(_ p: [SIMD2<Double>], _ q: SIMD2<Double>) -> Double {
        var best = Double.infinity
        for i in 0..<p.count {
            best = min(best, segmentDistance(q, p[i], p[(i + 1) % p.count]))
        }
        return best
    }

    public static func segmentDistance(_ q: SIMD2<Double>, _ a: SIMD2<Double>, _ b: SIMD2<Double>)
        -> Double
    {
        let d = b - a
        let l2 = simd_length_squared(d)
        let t = l2 > 0 ? max(0, min(1, simd_dot(q - a, d) / l2)) : 0
        return simd_distance(q, a + d * t)
    }

    static func cross(_ a: SIMD2<Double>, _ b: SIMD2<Double>) -> Double { a.x * b.y - a.y * b.x }

    static func segmentsTouch(
        _ a: SIMD2<Double>, _ b: SIMD2<Double>, _ c: SIMD2<Double>, _ d: SIMD2<Double>
    ) -> Bool {
        let eps = 1e-9
        let d1 = cross(b - a, c - a)
        let d2 = cross(b - a, d - a)
        let d3 = cross(d - c, a - c)
        let d4 = cross(d - c, b - c)
        if ((d1 > eps && d2 < -eps) || (d1 < -eps && d2 > eps))
            && ((d3 > eps && d4 < -eps) || (d3 < -eps && d4 > eps))
        {
            return true
        }
        func onSegment(_ p: SIMD2<Double>, _ q: SIMD2<Double>, _ r: SIMD2<Double>) -> Bool {
            min(p.x, q.x) - eps <= r.x && r.x <= max(p.x, q.x) + eps && min(p.y, q.y) - eps <= r.y
                && r.y <= max(p.y, q.y) + eps
        }
        if abs(d1) <= eps && onSegment(a, b, c) { return true }
        if abs(d2) <= eps && onSegment(a, b, d) { return true }
        if abs(d3) <= eps && onSegment(c, d, a) { return true }
        if abs(d4) <= eps && onSegment(c, d, b) { return true }
        return false
    }
}

extension SIMD3 where Scalar == Double {
    /// Plan projection `[x, z]`.
    public var plan: SIMD2<Double> { SIMD2(x, z) }
}
