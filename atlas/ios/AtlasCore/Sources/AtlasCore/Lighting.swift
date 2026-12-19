import Foundation
import simd

/// One grayscale camera frame used for light identification. `intrinsics`
/// describe this frame's own resolution (callers downsample the luma plane).
public struct LuminanceFrame: Sendable {
    public var intrinsics: CameraIntrinsics
    public var cameraToWorld: simd_double4x4
    public var pixels: [UInt8]
    public var depth: DepthMap?

    public init(
        intrinsics: CameraIntrinsics, cameraToWorld: simd_double4x4, pixels: [UInt8],
        depth: DepthMap? = nil
    ) {
        precondition(pixels.count == intrinsics.width * intrinsics.height)
        self.intrinsics = intrinsics
        self.cameraToWorld = cameraToWorld
        self.pixels = pixels
        self.depth = depth
    }
}

/// Locates one light from an off baseline and frames captured while the
/// server switches that light on. Every failure is reported, never papered
/// over: a moved camera, no visible change, two bright regions, a spot that
/// wanders between frames or no usable depth all reject the result.
public enum LightIdentification {
    public struct Settings: Sendable {
        public var minimumBaselineFrames = 2
        public var minimumDuringFrames = 3
        public var minimumOnFrames = 2
        /// Gray levels an on-frame must brighten by (99.9th percentile delta).
        public var minimumDelta: Double = 30
        /// Fraction of the image that must brighten past the threshold.
        public var minimumRegionFraction: Double = 0.0005
        public var maximumTranslation: Double = 0.03
        public var maximumRotationDegrees: Double = 2
        /// Second-brightest region weight relative to the first that counts as ambiguous.
        public var ambiguityRatio: Double = 0.35
        /// Allowed centroid spread between on-frames, as a fraction of the image diagonal.
        public var stabilityFraction: Double = 0.03
        /// Region spread beyond which the change is a wash, not a spot.
        public var maximumSpreadFraction: Double = 0.22

        public init() {}
    }

    public enum Failure: Error, Equatable, Sendable {
        case notEnoughFrames
        case mismatchedFrames
        case cameraMoved(meters: Double, degrees: Double)
        case noChange
        case ambiguous
        case unstable
        case noDepth

        public var message: String {
            switch self {
            case .notEnoughFrames:
                return
                    "Not enough frames were captured. Hold the camera on the light and try again."
            case .mismatchedFrames: return "Frames changed resolution during capture. Try again."
            case .cameraMoved(let m, let d):
                return String(
                    format:
                        "The camera moved %.0f cm / %.1f° during identification. Hold still and try again.",
                    m * 100, d)
            case .noChange:
                return
                    "No light switched on in view. Check that the light is in frame, that it was off, and that Home Assistant accepted the request."
            case .ambiguous:
                return
                    "More than one area brightened, so the light cannot be told apart. Frame a single light and try again."
            case .unstable: return "The bright area moved between frames. Hold still and try again."
            case .noDepth:
                return
                    "LiDAR had no reliable depth at the light. Move closer or change angle and try again."
            }
        }
    }

    public struct Result: Equatable, Sendable {
        public var position: SIMD3<Double>
        /// Pixel in the analysed frame resolution.
        public var u: Double
        public var v: Double
        public var depth: Double
        public var meanDelta: Double
        public var onFrames: Int
    }

    struct Spot {
        var u: Double
        var v: Double
        var weight: Double
        var peakU: Double
        var peakV: Double
    }

    public static func analyze(
        baseline: [LuminanceFrame], during: [LuminanceFrame], settings: Settings = Settings()
    ) -> Swift.Result<Result, Failure> {
        guard baseline.count >= settings.minimumBaselineFrames,
            during.count >= settings.minimumDuringFrames, let first = baseline.first
        else {
            return .failure(.notEnoughFrames)
        }
        let w = first.intrinsics.width
        let h = first.intrinsics.height
        let all = baseline + during
        guard all.allSatisfy({ $0.intrinsics.width == w && $0.intrinsics.height == h }) else {
            return .failure(.mismatchedFrames)
        }

        var worstT = 0.0
        var worstR = 0.0
        for frame in all {
            let (t, r) = motion(first.cameraToWorld, frame.cameraToWorld)
            worstT = max(worstT, t)
            worstR = max(worstR, r)
        }
        if worstT > settings.maximumTranslation || worstR > settings.maximumRotationDegrees {
            return .failure(.cameraMoved(meters: worstT, degrees: worstR))
        }

        var mean = [Double](repeating: 0, count: w * h)
        for frame in baseline {
            for k in 0..<mean.count { mean[k] += Double(frame.pixels[k]) }
        }
        let n = Double(baseline.count)
        for k in 0..<mean.count { mean[k] /= n }

        let diagonal = sqrt(Double(w * w + h * h))
        var spots: [Spot] = []
        var sawAmbiguity = false
        var sawWash = false
        var deltas: [Double] = []
        for frame in during {
            var delta = [Double](repeating: 0, count: w * h)
            for k in 0..<delta.count { delta[k] = max(0, Double(frame.pixels[k]) - mean[k]) }
            let peak = percentile(delta, 0.999)
            guard peak >= settings.minimumDelta else { continue }
            let threshold = max(settings.minimumDelta, 0.5 * peak)
            let regions = components(delta, width: w, height: h, threshold: threshold)
            guard let best = regions.first,
                Double(best.count) >= settings.minimumRegionFraction * Double(w * h)
            else { continue }
            if regions.count > 1, regions[1].weight > settings.ambiguityRatio * best.weight {
                sawAmbiguity = true
                continue
            }
            if best.spread > settings.maximumSpreadFraction * diagonal {
                sawWash = true
                continue
            }
            spots.append(
                Spot(
                    u: best.u, v: best.v, weight: best.weight, peakU: best.peakU, peakV: best.peakV)
            )
            deltas.append(best.weight / Double(best.count) + threshold)
        }

        guard spots.count >= settings.minimumOnFrames else {
            if sawAmbiguity || sawWash { return .failure(.ambiguous) }
            return .failure(.noChange)
        }
        let cu = spots.map(\.u).reduce(0, +) / Double(spots.count)
        let cv = spots.map(\.v).reduce(0, +) / Double(spots.count)
        let maxOffset = spots.map { hypot($0.u - cu, $0.v - cv) }.max() ?? 0
        guard maxOffset <= settings.stabilityFraction * diagonal else { return .failure(.unstable) }

        // Depth is unaffected by the light, so any captured map works; prefer
        // the most recent baseline frame, whose pose matches the analysis.
        let depthFrames = (baseline.reversed() + during).filter { $0.depth != nil }
        let peaks = spots.map { (u: $0.peakU, v: $0.peakV) }
        for frame in depthFrames {
            guard let depth = frame.depth else { continue }
            let projection = Projection(
                intrinsics: frame.intrinsics, cameraToWorld: frame.cameraToWorld)
            for candidate in [(u: cu, v: cv)] + peaks {
                if let d = depth.robustDepth(
                    u: candidate.u, v: candidate.v, imageWidth: w, imageHeight: h)
                {
                    let position = projection.unproject(u: candidate.u, v: candidate.v, depth: d)
                    return .success(
                        Result(
                            position: position, u: candidate.u, v: candidate.v, depth: d,
                            meanDelta: deltas.reduce(0, +) / Double(deltas.count),
                            onFrames: spots.count))
                }
            }
        }
        return .failure(.noDepth)
    }

    /// Translation (meters) and rotation (degrees) between two poses.
    public static func motion(_ a: simd_double4x4, _ b: simd_double4x4) -> (Double, Double) {
        let t = simd_distance(Matrix.translation(a), Matrix.translation(b))
        let ra = simd_double3x3(
            SIMD3(a.columns.0.x, a.columns.0.y, a.columns.0.z),
            SIMD3(a.columns.1.x, a.columns.1.y, a.columns.1.z),
            SIMD3(a.columns.2.x, a.columns.2.y, a.columns.2.z))
        let rb = simd_double3x3(
            SIMD3(b.columns.0.x, b.columns.0.y, b.columns.0.z),
            SIMD3(b.columns.1.x, b.columns.1.y, b.columns.1.z),
            SIMD3(b.columns.2.x, b.columns.2.y, b.columns.2.z))
        let rel = ra.transpose * rb
        let trace = rel.columns.0.x + rel.columns.1.y + rel.columns.2.z
        let angle = acos(max(-1, min(1, (trace - 1) / 2))) * 180 / .pi
        return (t, angle)
    }

    static func percentile(_ values: [Double], _ p: Double) -> Double {
        guard !values.isEmpty else { return 0 }
        // Histogram over 0...255 avoids sorting full frames.
        var bins = [Int](repeating: 0, count: 256)
        for v in values { bins[min(255, Int(v))] += 1 }
        let target = Int(Double(values.count - 1) * p)
        var seen = 0
        for (i, c) in bins.enumerated() {
            seen += c
            if seen > target { return Double(i) }
        }
        return 255
    }

    struct Region {
        var count: Int
        var weight: Double
        var u: Double
        var v: Double
        var spread: Double
        var peakU: Double
        var peakV: Double
    }

    /// 8-connected regions above `threshold`, heaviest first, with
    /// delta-weighted centroids.
    static func components(_ delta: [Double], width w: Int, height h: Int, threshold: Double)
        -> [Region]
    {
        var label = [Int32](repeating: 0, count: w * h)
        var regions: [Region] = []
        var stack: [Int] = []
        for start in 0..<(w * h) where delta[start] > threshold && label[start] == 0 {
            let id = Int32(regions.count + 1)
            label[start] = id
            stack.append(start)
            var count = 0
            var weight = 0.0
            var su = 0.0
            var sv = 0.0
            var suu = 0.0
            var svv = 0.0
            var peak = -1.0
            var pu = 0.0
            var pv = 0.0
            while let k = stack.popLast() {
                let x = k % w
                let y = k / w
                let wt = delta[k] - threshold
                count += 1
                weight += wt
                su += wt * Double(x)
                sv += wt * Double(y)
                suu += wt * Double(x * x)
                svv += wt * Double(y * y)
                if delta[k] > peak {
                    peak = delta[k]
                    pu = Double(x)
                    pv = Double(y)
                }
                for dy in -1...1 {
                    for dx in -1...1 where dx != 0 || dy != 0 {
                        let nx = x + dx
                        let ny = y + dy
                        guard nx >= 0, ny >= 0, nx < w, ny < h else { continue }
                        let nk = ny * w + nx
                        if label[nk] == 0 && delta[nk] > threshold {
                            label[nk] = id
                            stack.append(nk)
                        }
                    }
                }
            }
            let weightSafe = max(weight, 1e-9)
            let u = su / weightSafe
            let v = sv / weightSafe
            let variance = max(0, suu / weightSafe - u * u) + max(0, svv / weightSafe - v * v)
            regions.append(
                Region(
                    count: count, weight: weight, u: u, v: v, spread: sqrt(variance), peakU: pu,
                    peakV: pv))
        }
        return regions.sorted { $0.weight > $1.weight }
    }
}
