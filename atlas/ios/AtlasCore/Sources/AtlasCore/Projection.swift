import Foundation
import simd

/// Pinhole intrinsics in pixels of the unrotated sensor image.
///
/// Projection follows ARKit: the camera looks down -Z with +Y up, and a camera
/// point `(X, Y, Z)` lands at `u = cx + fx * X / -Z`, `v = cy - fy * Y / -Z`.
public struct CameraIntrinsics: Equatable, Sendable {
    public var width: Int
    public var height: Int
    public var fx: Double
    public var fy: Double
    public var cx: Double
    public var cy: Double

    public init(width: Int, height: Int, fx: Double, fy: Double, cx: Double, cy: Double) {
        self.width = width
        self.height = height
        self.fx = fx
        self.fy = fy
        self.cx = cx
        self.cy = cy
    }

    /// Intrinsics for the same field of view at another resolution.
    public func scaled(toWidth w: Int, height h: Int) -> CameraIntrinsics {
        let sx = Double(w) / Double(width)
        let sy = Double(h) / Double(height)
        return CameraIntrinsics(
            width: w, height: h, fx: fx * sx, fy: fy * sy, cx: (cx + 0.5) * sx - 0.5,
            cy: (cy + 0.5) * sy - 0.5)
    }
}

public struct Projection: Sendable {
    public var intrinsics: CameraIntrinsics
    public var cameraToWorld: simd_double4x4

    public init(intrinsics: CameraIntrinsics, cameraToWorld: simd_double4x4) {
        self.intrinsics = intrinsics
        self.cameraToWorld = cameraToWorld
    }

    /// Pixel and depth (meters along -Z) of a world point; nil behind the camera.
    public func project(_ world: SIMD3<Double>) -> (u: Double, v: Double, depth: Double)? {
        let c = Matrix.transform(cameraToWorld.inverse, world)
        guard c.z < -1e-6 else { return nil }
        let d = -c.z
        return (intrinsics.cx + intrinsics.fx * c.x / d, intrinsics.cy - intrinsics.fy * c.y / d, d)
    }

    /// Camera-space point at pixel `(u, v)` with z-depth `depth` meters.
    public func cameraPoint(u: Double, v: Double, depth: Double) -> SIMD3<Double> {
        SIMD3(
            (u - intrinsics.cx) * depth / intrinsics.fx,
            -(v - intrinsics.cy) * depth / intrinsics.fy, -depth)
    }

    public func unproject(u: Double, v: Double, depth: Double) -> SIMD3<Double> {
        Matrix.transform(cameraToWorld, cameraPoint(u: u, v: v, depth: depth))
    }

    /// World-space ray direction (unit) through pixel `(u, v)`.
    public func ray(u: Double, v: Double) -> SIMD3<Double> {
        let c = cameraPoint(u: u, v: v, depth: 1)
        let r = cameraToWorld * SIMD4(c.x, c.y, c.z, 0)
        return simd_normalize(SIMD3(r.x, r.y, r.z))
    }
}

/// LiDAR depth: row-major uint16 millimeters (0 invalid) with row-major
/// uint8 confidence 0/1/2, covering the same field of view as the image.
public struct DepthMap: Equatable, Sendable {
    public var width: Int
    public var height: Int
    public var millimeters: [UInt16]
    public var confidence: [UInt8]

    public init(width: Int, height: Int, millimeters: [UInt16], confidence: [UInt8]) {
        precondition(millimeters.count == width * height && confidence.count == width * height)
        self.width = width
        self.height = height
        self.millimeters = millimeters
        self.confidence = confidence
    }

    /// Converts ARKit-style float meters to millimeters; non-finite, non-positive
    /// or out-of-range values become 0 (invalid).
    public init(width: Int, height: Int, meters: [Float], confidence: [UInt8]) {
        let mm = meters.map { m -> UInt16 in
            guard m.isFinite, m > 0 else { return 0 }
            let v = (Double(m) * 1000).rounded()
            return v >= 1 && v <= 65535 ? UInt16(v) : 0
        }
        self.init(
            width: width, height: height, millimeters: mm, confidence: confidence.map { min($0, 2) }
        )
    }

    /// Image pixel center sampled by depth pixel `(i, j)` (column `j`, row `i`):
    /// `u = (j + 0.5) * imageWidth / depthWidth - 0.5`.
    public func imagePixel(column j: Int, row i: Int, imageWidth: Int, imageHeight: Int) -> (
        u: Double, v: Double
    ) {
        (
            (Double(j) + 0.5) * Double(imageWidth) / Double(width) - 0.5,
            (Double(i) + 0.5) * Double(imageHeight) / Double(height) - 0.5
        )
    }

    /// Depth pixel covering image pixel `(u, v)`.
    public func depthPixel(u: Double, v: Double, imageWidth: Int, imageHeight: Int) -> (
        column: Int, row: Int
    )? {
        let j = Int(((u + 0.5) * Double(width) / Double(imageWidth) - 0.5).rounded())
        let i = Int(((v + 0.5) * Double(height) / Double(imageHeight) - 0.5).rounded())
        guard (0..<width).contains(j), (0..<height).contains(i) else { return nil }
        return (j, i)
    }

    /// Median valid depth in meters within `radius` depth pixels of the image
    /// pixel, considering only samples at or above `minimumConfidence`.
    public func robustDepth(
        u: Double, v: Double, imageWidth: Int, imageHeight: Int, radius: Int = 2,
        minimumConfidence: UInt8 = 1
    ) -> Double? {
        guard
            let (j0, i0) = depthPixel(u: u, v: v, imageWidth: imageWidth, imageHeight: imageHeight)
        else { return nil }
        var samples: [UInt16] = []
        for i in max(0, i0 - radius)...min(height - 1, i0 + radius) {
            for j in max(0, j0 - radius)...min(width - 1, j0 + radius) {
                let k = i * width + j
                if millimeters[k] > 0 && confidence[k] >= minimumConfidence {
                    samples.append(millimeters[k])
                }
            }
        }
        let needed = ((2 * radius + 1) * (2 * radius + 1) + 2) / 3
        guard samples.count >= max(1, needed) else { return nil }
        samples.sort()
        let median = Double(samples[samples.count / 2]) / 1000
        // Reject neighbourhoods that straddle a depth edge.
        let spread = Double(samples[samples.count * 3 / 4] - samples[samples.count / 4]) / 1000
        return spread <= max(0.15, median * 0.1) ? median : nil
    }

    public var littleEndianData: Data {
        var data = Data(capacity: millimeters.count * 2)
        for v in millimeters {
            data.append(UInt8(v & 0xff))
            data.append(UInt8(v >> 8))
        }
        return data
    }

    public var confidenceData: Data { Data(confidence) }
}
