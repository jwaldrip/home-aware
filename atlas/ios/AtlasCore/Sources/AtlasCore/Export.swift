import Foundation

#if canImport(ImageIO)
    import CoreGraphics
    import ImageIO
    import UniformTypeIdentifiers
#endif

public enum ExportError: Error, Equatable, CustomStringConvertible {
    case invalid([String])
    case missingFrameFile(String)
    case exists(String)
    case io(String)

    public var description: String {
        switch self {
        case .invalid(let p):
            return "The scan does not meet the export contract: "
                + p.prefix(5).joined(separator: "; ")
        case .missingFrameFile(let f): return "A captured photo file is missing: \(f)"
        case .exists(let name): return "\(name) already exists and was left untouched."
        case .io(let m): return "Could not write the export: \(m)"
        }
    }
}

/// Writes `<name>.hascan/` folders and their ZIP archives.
///
/// Frame files are staged by the capture code under `staging/frames/` as
/// `<id>.jpg`, `<id>.depth` and `<id>.conf`; only frames referenced by the
/// bundle are copied, so the export never carries stray files. Nothing that
/// already exists is ever replaced.
public enum BundleWriter {
    public static func frameID(_ index: Int) -> String { String(format: "frame_%04d", index) }

    public static func encode(_ bundle: ScanBundle) throws -> Data {
        let encoder = JSONEncoder()
        encoder.outputFormatting = [.sortedKeys, .withoutEscapingSlashes, .prettyPrinted]
        return try encoder.encode(bundle)
    }

    public static func folderName(_ title: String) -> String {
        Identifiers.slug(title, fallback: "home") + ".hascan"
    }

    /// First `<slug>[_n].hascan` for which neither the folder nor its `.zip` exists.
    public static func uniqueFolderName(_ title: String, in directory: URL) -> String {
        let fm = FileManager.default
        let base = Identifiers.slug(title, fallback: "home")
        var n = 1
        while true {
            let name = (n == 1 ? base : "\(base)_\(n)") + ".hascan"
            let folder = directory.appendingPathComponent(name).path
            if !fm.fileExists(atPath: folder) && !fm.fileExists(atPath: folder + ".zip") {
                return name
            }
            n += 1
        }
    }

    /// Writes a new folder and ZIP side by side under unique names. Both are
    /// built in a private scratch directory and moved into place only when
    /// complete; earlier exports are never touched, even on failure.
    public static func export(
        _ bundle: ScanBundle, staging: URL, into directory: URL, title: String
    ) throws -> (folder: URL, zip: URL) {
        let fm = FileManager.default
        let scratch = directory.appendingPathComponent(
            ".partial-\(UUID().uuidString)", isDirectory: true)
        defer { try? fm.removeItem(at: scratch) }
        do {
            try fm.createDirectory(at: scratch, withIntermediateDirectories: true)
        } catch {
            throw ExportError.io(error.localizedDescription)
        }
        let name = uniqueFolderName(title, in: directory)
        let builtFolder = try writeFolder(bundle, staging: staging, into: scratch, name: name)
        let builtZip = try writeZip(
            folder: builtFolder, to: scratch.appendingPathComponent(name + ".zip"))
        let folder = directory.appendingPathComponent(name, isDirectory: true)
        let zip = directory.appendingPathComponent(name + ".zip")
        do {
            try fm.moveItem(at: builtFolder, to: folder)
        } catch {
            throw ExportError.exists(name)
        }
        do {
            try fm.moveItem(at: builtZip, to: zip)
        } catch {
            try? fm.removeItem(at: folder)  // only the folder this call just placed
            throw ExportError.exists(name + ".zip")
        }
        return (folder, zip)
    }

    /// Like `export`, but keeps everything out of iCloud and device backups:
    /// the directory is excluded before anything is written, and the folder
    /// and ZIP are excluded before this returns. If an exclusion cannot be
    /// set, nothing new is left behind.
    public static func exportExcludedFromBackup(
        _ bundle: ScanBundle, staging: URL, into directory: URL, title: String
    ) throws -> (folder: URL, zip: URL) {
        let fm = FileManager.default
        do {
            try fm.createDirectory(at: directory, withIntermediateDirectories: true)
            try excludeFromBackup(directory)
        } catch {
            throw ExportError.io(
                "could not keep the export folder out of backups: \(error.localizedDescription)")
        }
        let written = try export(bundle, staging: staging, into: directory, title: title)
        do {
            try excludeFromBackup(written.folder)
            try excludeFromBackup(written.zip)
        } catch {
            try? fm.removeItem(at: written.folder)
            try? fm.removeItem(at: written.zip)
            throw ExportError.io(
                "could not keep the export out of backups: \(error.localizedDescription)")
        }
        return written
    }

    public static func excludeFromBackup(_ url: URL) throws {
        var u = url
        var values = URLResourceValues()
        values.isExcludedFromBackup = true
        try u.setResourceValues(values)
        guard isExcludedFromBackup(url) else {
            throw ExportError.io(
                "backup exclusion did not take effect for \(url.lastPathComponent)")
        }
    }

    /// Reads the attribute back from disk, not from a cached URL value.
    public static func isExcludedFromBackup(_ url: URL) -> Bool {
        let fresh = URL(fileURLWithPath: url.path)
        return (try? fresh.resourceValues(forKeys: [.isExcludedFromBackupKey]))?
            .isExcludedFromBackup == true
    }

    /// Writes `<name>` (default from `title`) under `directory`. Refuses to
    /// replace an existing folder.
    @discardableResult
    public static func writeFolder(
        _ bundle: ScanBundle, staging: URL, into directory: URL, title: String = "home",
        name: String? = nil
    ) throws -> URL {
        let problems = Validation.problems(bundle: bundle)
        guard problems.isEmpty else { throw ExportError.invalid(problems) }
        let fm = FileManager.default
        let folderName = name ?? folderName(title)
        let folder = directory.appendingPathComponent(folderName, isDirectory: true)
        guard !fm.fileExists(atPath: folder.path) else { throw ExportError.exists(folderName) }
        do {
            try fm.createDirectory(
                at: folder.appendingPathComponent("frames", isDirectory: true),
                withIntermediateDirectories: true)
        } catch {
            throw ExportError.io(error.localizedDescription)
        }
        do {
            for frame in bundle.frames {
                for path in [frame.image, frame.depth, frame.confidence] {
                    let source = staging.appendingPathComponent(path)
                    guard let size = (try? fm.attributesOfItem(atPath: source.path))?[.size] as? Int
                    else {
                        throw ExportError.missingFrameFile(path)
                    }
                    let expected: Int? =
                        path == frame.depth
                        ? frame.depthWidth * frame.depthHeight * 2
                        : (path == frame.confidence ? frame.depthWidth * frame.depthHeight : nil)
                    if let expected, size != expected {
                        throw ExportError.invalid([
                            "\(path) has \(size) bytes, expected \(expected)"
                        ])
                    }
                    if path == frame.image && (size == 0 || size > Validation.maxJPEGBytes) {
                        throw ExportError.invalid(["\(path) is empty or larger than 32 MiB"])
                    }
                    try fm.copyItem(at: source, to: folder.appendingPathComponent(path))
                }
            }
            try encode(bundle).write(
                to: folder.appendingPathComponent("scan.json"), options: .atomic)
        } catch {
            try? fm.removeItem(at: folder)  // created by this call
            if let e = error as? ExportError { throw e }
            throw ExportError.io(error.localizedDescription)
        }
        return folder
    }

    /// ZIP holding the folder as its single top-level directory. Refuses to
    /// replace an existing archive.
    @discardableResult
    public static func writeZip(folder: URL, to archive: URL) throws -> URL {
        let fm = FileManager.default
        guard !fm.fileExists(atPath: archive.path) else {
            throw ExportError.exists(archive.lastPathComponent)
        }
        let root = folder.lastPathComponent
        var entries: [(name: String, url: URL)] = [
            ("\(root)/scan.json", folder.appendingPathComponent("scan.json"))
        ]
        let frames = folder.appendingPathComponent("frames")
        let names = (try? fm.contentsOfDirectory(atPath: frames.path)) ?? []
        for name in names.sorted() where !name.hasPrefix(".") {
            entries.append(("\(root)/frames/\(name)", frames.appendingPathComponent(name)))
        }
        do {
            var zip = try ZipWriter(url: archive)
            for entry in entries {
                try zip.add(name: entry.name, data: try Data(contentsOf: entry.url))
            }
            try zip.finish()
        } catch {
            try? fm.removeItem(at: archive)  // created by this call
            throw ExportError.io(error.localizedDescription)
        }
        return archive
    }
}

/// Minimal stored (uncompressed) ZIP writer. Photos are already JPEG and the
/// archive must open anywhere, so no compression is attempted.
public struct ZipWriter {
    private let handle: FileHandle
    private var central = Data()
    private var count = 0
    private var offset: UInt64 = 0

    /// Creates the archive file. Callers check that nothing exists there first.
    public init(url: URL) throws {
        guard FileManager.default.createFile(atPath: url.path, contents: nil, attributes: nil)
        else {
            throw ExportError.io("cannot create \(url.lastPathComponent)")
        }
        handle = try FileHandle(forWritingTo: url)
    }

    public mutating func add(name: String, data: Data) throws {
        precondition(!name.hasPrefix("/") && !name.contains("..") && !name.contains("\\"))
        guard count < Int(UInt16.max) else { throw ExportError.io("too many archive entries") }
        let nameData = Data(name.utf8)
        let crc = CRC32.checksum(data)
        guard data.count < Int(UInt32.max), offset + UInt64(data.count) < UInt64(UInt32.max) else {
            throw ExportError.io("archive larger than 4 GiB")
        }
        let size = UInt32(data.count)
        var local = Data()
        local.le32(0x0403_4b50)
        local.le16(20)
        local.le16(0x0800)
        local.le16(0)
        local.le16(0)
        local.le16(0x0021)  // fixed 1980-01-01 00:00 so archives are reproducible
        local.le32(crc)
        local.le32(size)
        local.le32(size)
        local.le16(UInt16(nameData.count))
        local.le16(0)
        local.append(nameData)
        try handle.write(contentsOf: local)
        try handle.write(contentsOf: data)

        var c = Data()
        c.le32(0x0201_4b50)
        c.le16(0x0314)
        c.le16(20)
        c.le16(0x0800)
        c.le16(0)
        c.le16(0)
        c.le16(0x0021)
        c.le32(crc)
        c.le32(size)
        c.le32(size)
        c.le16(UInt16(nameData.count))
        c.le16(0)
        c.le16(0)
        c.le16(0)
        c.le16(0)
        c.le32(0o100644 << 16)
        c.le32(UInt32(offset))
        c.append(nameData)
        central.append(c)
        offset += UInt64(local.count + data.count)
        count += 1
    }

    public mutating func finish() throws {
        var end = Data()
        end.le32(0x0605_4b50)
        end.le16(0)
        end.le16(0)
        end.le16(UInt16(count))
        end.le16(UInt16(count))
        end.le32(UInt32(central.count))
        end.le32(UInt32(offset))
        end.le16(0)
        try handle.write(contentsOf: central)
        try handle.write(contentsOf: end)
        try handle.close()
    }
}

extension Data {
    mutating func le16(_ v: UInt16) {
        append(UInt8(v & 0xff))
        append(UInt8(v >> 8))
    }
    mutating func le32(_ v: UInt32) {
        for s in stride(from: 0, to: 32, by: 8) { append(UInt8((v >> UInt32(s)) & 0xff)) }
    }
}

public enum CRC32 {
    static let table: [UInt32] = (0..<256).map { i -> UInt32 in
        var c = UInt32(i)
        for _ in 0..<8 { c = c & 1 != 0 ? 0xEDB8_8320 ^ (c >> 1) : c >> 1 }
        return c
    }

    public static func checksum(_ data: Data) -> UInt32 {
        var c: UInt32 = 0xffff_ffff
        data.withUnsafeBytes { raw in
            for b in raw.bindMemory(to: UInt8.self) {
                c = table[Int((c ^ UInt32(b)) & 0xff)] ^ (c >> 8)
            }
        }
        return c ^ 0xffff_ffff
    }
}

#if canImport(ImageIO)
    public enum JPEG {
        /// Encodes tightly packed 8-bit RGB as a baseline JPEG.
        public static func encode(rgb: [UInt8], width: Int, height: Int, quality: Double = 0.9)
            -> Data?
        {
            guard rgb.count == width * height * 3,
                let provider = CGDataProvider(data: Data(rgb) as CFData),
                let image = CGImage(
                    width: width, height: height, bitsPerComponent: 8, bitsPerPixel: 24,
                    bytesPerRow: width * 3,
                    space: CGColorSpace(name: CGColorSpace.sRGB)!,
                    bitmapInfo: CGBitmapInfo(rawValue: CGImageAlphaInfo.none.rawValue),
                    provider: provider, decode: nil, shouldInterpolate: false,
                    intent: .defaultIntent)
            else { return nil }
            return encode(image, quality: quality)
        }

        public static func encode(_ image: CGImage, quality: Double = 0.9) -> Data? {
            let data = NSMutableData()
            guard
                let dest = CGImageDestinationCreateWithData(
                    data, UTType.jpeg.identifier as CFString, 1, nil)
            else { return nil }
            CGImageDestinationAddImage(
                dest, image, [kCGImageDestinationLossyCompressionQuality: quality] as CFDictionary)
            return CGImageDestinationFinalize(dest) ? data as Data : nil
        }
    }
#endif
