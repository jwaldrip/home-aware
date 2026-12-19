import ARKit
import AtlasCore
import CoreImage
import Foundation

/// Converts ARKit frames into contract data: unrotated JPEG, uint16 mm depth,
/// uint8 confidence, intrinsics and camera-to-world pose.
enum FrameConversion {
    static func intrinsics(_ camera: ARCamera) -> CameraIntrinsics {
        let k = camera.intrinsics
        return CameraIntrinsics(
            width: Int(camera.imageResolution.width), height: Int(camera.imageResolution.height),
            fx: Double(k.columns.0.x), fy: Double(k.columns.1.y), cx: Double(k.columns.2.x),
            cy: Double(k.columns.2.y))
    }

    static func depth(_ frame: ARFrame) -> DepthMap? {
        guard let data = frame.sceneDepth ?? frame.smoothedSceneDepth, let conf = data.confidenceMap
        else { return nil }
        let map = data.depthMap
        guard CVPixelBufferGetPixelFormatType(map) == kCVPixelFormatType_DepthFloat32,
            CVPixelBufferGetPixelFormatType(conf) == kCVPixelFormatType_OneComponent8
        else { return nil }
        let w = CVPixelBufferGetWidth(map)
        let h = CVPixelBufferGetHeight(map)
        guard CVPixelBufferGetWidth(conf) == w, CVPixelBufferGetHeight(conf) == h else {
            return nil
        }
        CVPixelBufferLockBaseAddress(map, .readOnly)
        CVPixelBufferLockBaseAddress(conf, .readOnly)
        defer {
            CVPixelBufferUnlockBaseAddress(map, .readOnly)
            CVPixelBufferUnlockBaseAddress(conf, .readOnly)
        }
        guard let mb = CVPixelBufferGetBaseAddress(map), let cb = CVPixelBufferGetBaseAddress(conf)
        else { return nil }
        let mRow = CVPixelBufferGetBytesPerRow(map)
        let cRow = CVPixelBufferGetBytesPerRow(conf)
        var meters = [Float](repeating: 0, count: w * h)
        var confidence = [UInt8](repeating: 0, count: w * h)
        for y in 0..<h {
            let mp = (mb + y * mRow).assumingMemoryBound(to: Float32.self)
            let cp = (cb + y * cRow).assumingMemoryBound(to: UInt8.self)
            for x in 0..<w {
                meters[y * w + x] = mp[x]
                confidence[y * w + x] = cp[x]
            }
        }
        return DepthMap(width: w, height: h, meters: meters, confidence: confidence)
    }

    /// Box-averaged luma plane at `1/factor` resolution, for light identification.
    static func luminance(_ frame: ARFrame, factor: Int = 6) -> LuminanceFrame? {
        let buffer = frame.capturedImage
        guard CVPixelBufferGetPlaneCount(buffer) >= 2 else { return nil }
        CVPixelBufferLockBaseAddress(buffer, .readOnly)
        defer { CVPixelBufferUnlockBaseAddress(buffer, .readOnly) }
        guard let base = CVPixelBufferGetBaseAddressOfPlane(buffer, 0) else { return nil }
        let w = CVPixelBufferGetWidthOfPlane(buffer, 0)
        let h = CVPixelBufferGetHeightOfPlane(buffer, 0)
        let row = CVPixelBufferGetBytesPerRowOfPlane(buffer, 0)
        let ow = w / factor
        let oh = h / factor
        var out = [UInt8](repeating: 0, count: ow * oh)
        let src = base.assumingMemoryBound(to: UInt8.self)
        for oy in 0..<oh {
            for ox in 0..<ow {
                var sum = 0
                for dy in 0..<factor {
                    let line = src + (oy * factor + dy) * row + ox * factor
                    for dx in 0..<factor { sum += Int(line[dx]) }
                }
                out[oy * ow + ox] = UInt8(sum / (factor * factor))
            }
        }
        let k = intrinsics(frame.camera).scaled(toWidth: ow, height: oh)
        return LuminanceFrame(
            intrinsics: k, cameraToWorld: RoomPlanAdapter.double(frame.camera.transform),
            pixels: out, depth: depth(frame))
    }
}

/// Keeps a photo with depth each time the camera has moved far enough, up to
/// the converter's frame limit. Photos without LiDAR depth are counted and
/// skipped rather than exported with missing data.
final class FrameRecorder {
    static let maximumFrames = 300
    static let minimumTranslation = 0.4
    static let minimumRotation = 15.0

    enum Outcome {
        case unchanged
        case noDepth
        case recorded(ScanFrame)
    }

    private let staging: URL
    private let queue = DispatchQueue(label: "HomeAwareScan.frames", qos: .userInitiated)
    private let context = CIContext(options: [.cacheIntermediates: false])
    private var lastPose: simd_double4x4?
    private(set) var writeErrors = 0

    init(staging: URL) {
        self.staging = staging
    }

    func reset() { lastPose = nil }

    /// `id` is called only when a photo is actually kept, so ids are not wasted.
    func consider(_ frame: ARFrame, id makeID: () -> String) -> Outcome {
        guard case .normal = frame.camera.trackingState else { return .unchanged }
        let pose = RoomPlanAdapter.double(frame.camera.transform)
        if let last = lastPose {
            let (t, r) = LightIdentification.motion(last, pose)
            guard t >= Self.minimumTranslation || r >= Self.minimumRotation else {
                return .unchanged
            }
        }
        guard let depth = FrameConversion.depth(frame) else {
            lastPose = pose
            return .noDepth
        }
        lastPose = pose
        let id = makeID()
        let record = ScanFrame(
            id: id, intrinsics: FrameConversion.intrinsics(frame.camera), cameraToWorld: pose,
            depthWidth: depth.width, depthHeight: depth.height)
        let image = CIImage(cvPixelBuffer: frame.capturedImage)
        let folder = staging.appendingPathComponent("frames", isDirectory: true)
        let context = self.context
        queue.async { [weak self] in
            let space = CGColorSpace(name: CGColorSpace.sRGB)!
            let key = CIImageRepresentationOption(
                rawValue: kCGImageDestinationLossyCompressionQuality as String)
            do {
                guard
                    let jpeg = context.jpegRepresentation(
                        of: image, colorSpace: space, options: [key: 0.85])
                else { throw CocoaError(.fileWriteUnknown) }
                try jpeg.write(to: folder.appendingPathComponent("\(id).jpg"))
                try depth.littleEndianData.write(to: folder.appendingPathComponent("\(id).depth"))
                try depth.confidenceData.write(to: folder.appendingPathComponent("\(id).conf"))
            } catch {
                self?.writeErrors += 1
            }
        }
        return .recorded(record)
    }

    /// Waits for pending photo writes.
    func flush() { queue.sync {} }
}
