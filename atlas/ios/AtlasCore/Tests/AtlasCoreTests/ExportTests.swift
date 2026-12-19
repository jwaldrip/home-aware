import XCTest
import simd

@testable import AtlasCore

final class ExportTests: XCTestCase {
    var temp: URL!

    override func setUpWithError() throws {
        temp = FileManager.default.temporaryDirectory.appendingPathComponent(
            "atlascore-\(UUID().uuidString)", isDirectory: true)
        try FileManager.default.createDirectory(at: temp, withIntermediateDirectories: true)
    }

    override func tearDownWithError() throws {
        try? FileManager.default.removeItem(at: temp)
    }

    func testCRC32KnownVector() {
        XCTAssertEqual(CRC32.checksum(Data("123456789".utf8)), 0xCBF4_3926)
    }

    func testScanJSONUsesTheExactContractKeys() throws {
        let staging = temp.appendingPathComponent("staging")
        let bundle = try SyntheticHome.bundle(staging: staging)
        let json = try XCTUnwrap(
            JSONSerialization.jsonObject(with: BundleWriter.encode(bundle)) as? [String: Any])
        XCTAssertEqual(
            Set(json.keys),
            [
                "format", "version", "synthetic", "app", "created", "north_deg", "north_source",
                "atlas_from_arkit", "layout", "frames", "light_hints",
            ])
        XCTAssertEqual(json["format"] as? String, "home-aware-scan")
        XCTAssertEqual(json["version"] as? Int, 1)
        XCTAssertEqual(json["synthetic"] as? Bool, true)
        XCTAssertEqual(json["north_source"] as? String, "none")
        XCTAssertEqual(json["created"] as? String, "2026-12-11T14:40:00Z")
        XCTAssertEqual((json["atlas_from_arkit"] as? [Double])?.count, 16)

        let layout = try XCTUnwrap(json["layout"] as? [String: Any])
        XCTAssertEqual(Set(layout.keys), ["rooms", "walls", "openings", "objects"])
        let room = try XCTUnwrap((layout["rooms"] as? [[String: Any]])?.first)
        XCTAssertEqual(
            Set(room.keys),
            [
                "id", "name", "label", "story", "elevation", "floor", "height", "area_m2",
                "volume_m3",
            ])
        XCTAssertEqual(
            Set(try XCTUnwrap((layout["walls"] as? [[String: Any]])?.first).keys),
            ["id", "room", "a", "b", "height"])
        XCTAssertEqual(
            Set(try XCTUnwrap((layout["openings"] as? [[String: Any]])?.first).keys),
            ["id", "kind", "rooms", "center", "normal", "width", "height"])
        XCTAssertEqual(
            Set(try XCTUnwrap((layout["objects"] as? [[String: Any]])?.first).keys),
            ["id", "room", "category", "center", "size", "yaw_deg"])
        let frame = try XCTUnwrap((json["frames"] as? [[String: Any]])?.first)
        XCTAssertEqual(
            Set(frame.keys),
            [
                "id", "image", "width", "height", "fx", "fy", "cx", "cy", "camera_to_world",
                "depth", "depth_width", "depth_height", "confidence",
            ])
        XCTAssertEqual(frame["image"] as? String, "frames/frame_0001.jpg")
        XCTAssertEqual(
            Set(try XCTUnwrap((json["light_hints"] as? [[String: Any]])?.first).keys),
            ["entity_id", "position"])

        let decoded = try JSONDecoder().decode(ScanBundle.self, from: BundleWriter.encode(bundle))
        XCTAssertEqual(decoded, bundle)
    }

    func testFolderAndZipContainExactlyTheReferencedFiles() throws {
        let staging = temp.appendingPathComponent("staging")
        let bundle = try SyntheticHome.bundle(staging: staging)
        try Data("stray".utf8).write(to: staging.appendingPathComponent("frames/stray.txt"))

        let folder = try BundleWriter.writeFolder(
            bundle, staging: staging, into: temp, title: "Synthetic Home")
        XCTAssertEqual(folder.lastPathComponent, "synthetic_home.hascan")
        let frameFiles = try FileManager.default.contentsOfDirectory(
            atPath: folder.appendingPathComponent("frames").path
        ).sorted()
        XCTAssertEqual(frameFiles.count, bundle.frames.count * 3)
        XCTAssertFalse(frameFiles.contains("stray.txt"))

        for frame in bundle.frames {
            let depth = try Data(contentsOf: folder.appendingPathComponent(frame.depth))
            let conf = try Data(contentsOf: folder.appendingPathComponent(frame.confidence))
            XCTAssertEqual(depth.count, frame.depthWidth * frame.depthHeight * 2)
            XCTAssertEqual(conf.count, frame.depthWidth * frame.depthHeight)
            XCTAssertTrue(conf.allSatisfy { $0 <= 2 })
            let jpeg = try Data(contentsOf: folder.appendingPathComponent(frame.image))
            XCTAssertEqual(Array(jpeg.prefix(3)), [0xFF, 0xD8, 0xFF])
        }

        let zip = try BundleWriter.writeZip(
            folder: folder, to: temp.appendingPathComponent("synthetic_home.hascan.zip"))
        let entries = try readCentralDirectory(Data(contentsOf: zip))
        XCTAssertEqual(entries.first?.name, "synthetic_home.hascan/scan.json")
        XCTAssertEqual(entries.count, 1 + bundle.frames.count * 3)
        XCTAssertTrue(
            entries.allSatisfy {
                $0.name.hasPrefix("synthetic_home.hascan/") && !$0.name.contains("..")
            })
        let scanJSON = try Data(contentsOf: folder.appendingPathComponent("scan.json"))
        XCTAssertEqual(entries[0].crc, CRC32.checksum(scanJSON))
        XCTAssertEqual(entries[0].size, UInt32(scanJSON.count))
    }

    func testInvalidBundlesAreNeverWritten() throws {
        var bundle = try SyntheticHome.bundle(staging: temp.appendingPathComponent("staging"))
        bundle.lightHints = [LightHint(entityID: "switch.fan", position: .zero)]
        XCTAssertThrowsError(
            try BundleWriter.writeFolder(
                bundle, staging: temp.appendingPathComponent("staging"), into: temp, title: "x")
        ) {
            guard case .invalid = $0 as? ExportError else { return XCTFail("expected invalid") }
        }
        XCTAssertFalse(
            FileManager.default.fileExists(atPath: temp.appendingPathComponent("x.hascan").path))
    }

    func testMissingFrameFileIsReported() throws {
        let staging = temp.appendingPathComponent("staging")
        let bundle = try SyntheticHome.bundle(staging: staging)
        try FileManager.default.removeItem(
            at: staging.appendingPathComponent("frames/frame_0002.depth"))
        XCTAssertThrowsError(
            try BundleWriter.writeFolder(bundle, staging: staging, into: temp, title: "y")
        ) {
            XCTAssertEqual($0 as? ExportError, .missingFrameFile("frames/frame_0002.depth"))
        }
    }

    /// Writes the cross-check fixture when `HASCAN_FIXTURE_DIR` is set.
    func testWriteFixtureWhenRequested() throws {
        guard let dir = ProcessInfo.processInfo.environment["HASCAN_FIXTURE_DIR"] else {
            throw XCTSkip("set HASCAN_FIXTURE_DIR to write the fixture")
        }
        let out = URL(fileURLWithPath: dir, isDirectory: true)
        let staging = temp.appendingPathComponent("staging")
        let bundle = try SyntheticHome.bundle(staging: staging)
        try FileManager.default.createDirectory(at: out, withIntermediateDirectories: true)
        // Only this test's own fixture names are refreshed.
        try? FileManager.default.removeItem(at: out.appendingPathComponent("synthetic.hascan"))
        try? FileManager.default.removeItem(at: out.appendingPathComponent("synthetic.hascan.zip"))
        let written = try BundleWriter.export(
            bundle, staging: staging, into: out, title: "synthetic")
        XCTAssertEqual(written.folder.lastPathComponent, "synthetic.hascan")
    }

    func testRepeatedExportsNeverReplaceEarlierOnes() throws {
        let staging = temp.appendingPathComponent("staging")
        let bundle = try SyntheticHome.bundle(staging: staging)
        let exports = temp.appendingPathComponent("Exports")
        try FileManager.default.createDirectory(at: exports, withIntermediateDirectories: true)

        let first = try BundleWriter.export(bundle, staging: staging, into: exports, title: "Home")
        let firstScan = try Data(contentsOf: first.folder.appendingPathComponent("scan.json"))
        let firstZip = try Data(contentsOf: first.zip)
        let second = try BundleWriter.export(bundle, staging: staging, into: exports, title: "Home")
        XCTAssertEqual(first.folder.lastPathComponent, "home.hascan")
        XCTAssertEqual(second.folder.lastPathComponent, "home_2.hascan")
        XCTAssertEqual(second.zip.lastPathComponent, "home_2.hascan.zip")

        // An unrelated file holding only the zip name also reserves the base.
        try Data("keep".utf8).write(to: exports.appendingPathComponent("home_3.hascan.zip"))
        let third = try BundleWriter.export(bundle, staging: staging, into: exports, title: "Home")
        XCTAssertEqual(third.folder.lastPathComponent, "home_4.hascan")
        XCTAssertEqual(
            try Data(contentsOf: exports.appendingPathComponent("home_3.hascan.zip")),
            Data("keep".utf8))

        // A failing export leaves every earlier export byte-identical and adds nothing.
        try FileManager.default.removeItem(
            at: staging.appendingPathComponent("frames/frame_0003.conf"))
        let before = try FileManager.default.contentsOfDirectory(atPath: exports.path).sorted()
        XCTAssertThrowsError(
            try BundleWriter.export(bundle, staging: staging, into: exports, title: "Home"))
        XCTAssertEqual(
            try FileManager.default.contentsOfDirectory(atPath: exports.path).sorted(), before)
        XCTAssertEqual(
            try Data(contentsOf: first.folder.appendingPathComponent("scan.json")), firstScan)
        XCTAssertEqual(try Data(contentsOf: first.zip), firstZip)
    }

    func testWritersRefuseExistingDestinations() throws {
        let staging = temp.appendingPathComponent("staging")
        let bundle = try SyntheticHome.bundle(staging: staging)
        let folder = try BundleWriter.writeFolder(
            bundle, staging: staging, into: temp, title: "Home")
        XCTAssertThrowsError(
            try BundleWriter.writeFolder(bundle, staging: staging, into: temp, title: "Home")
        ) {
            XCTAssertEqual($0 as? ExportError, .exists("home.hascan"))
        }
        let zip = temp.appendingPathComponent("home.hascan.zip")
        try Data("old".utf8).write(to: zip)
        XCTAssertThrowsError(try BundleWriter.writeZip(folder: folder, to: zip))
        XCTAssertEqual(try Data(contentsOf: zip), Data("old".utf8))
    }

    func testExportsAreExcludedFromBackupBeforeAndAfterWriting() throws {
        let staging = temp.appendingPathComponent("staging")
        let bundle = try SyntheticHome.bundle(staging: staging)
        let exports = temp.appendingPathComponent("Exports")
        XCTAssertFalse(FileManager.default.fileExists(atPath: exports.path))
        let written = try BundleWriter.exportExcludedFromBackup(
            bundle, staging: staging, into: exports, title: "Home")
        XCTAssertTrue(BundleWriter.isExcludedFromBackup(exports))
        XCTAssertTrue(BundleWriter.isExcludedFromBackup(written.folder))
        XCTAssertTrue(BundleWriter.isExcludedFromBackup(written.zip))
        XCTAssertFalse(
            BundleWriter.isExcludedFromBackup(staging), "control: ordinary folders are not excluded"
        )

        // A failed export adds nothing and leaves the excluded directory as it was.
        try FileManager.default.removeItem(
            at: staging.appendingPathComponent("frames/frame_0001.jpg"))
        let before = try FileManager.default.contentsOfDirectory(atPath: exports.path).sorted()
        XCTAssertThrowsError(
            try BundleWriter.exportExcludedFromBackup(
                bundle, staging: staging, into: exports, title: "Home"))
        XCTAssertEqual(
            try FileManager.default.contentsOfDirectory(atPath: exports.path).sorted(), before)
        XCTAssertTrue(BundleWriter.isExcludedFromBackup(exports))
    }

    func readCentralDirectory(_ data: Data) throws -> [(name: String, crc: UInt32, size: UInt32)] {
        let bytes = [UInt8](data)
        func u16(_ o: Int) -> Int { Int(bytes[o]) | Int(bytes[o + 1]) << 8 }
        func u32(_ o: Int) -> UInt32 {
            UInt32(bytes[o]) | UInt32(bytes[o + 1]) << 8 | UInt32(bytes[o + 2]) << 16 | UInt32(
                bytes[o + 3]) << 24
        }
        let end = bytes.count - 22
        XCTAssertEqual(u32(end), 0x0605_4b50)
        var o = Int(u32(end + 16))
        var out: [(String, UInt32, UInt32)] = []
        for _ in 0..<u16(end + 10) {
            XCTAssertEqual(u32(o), 0x0201_4b50)
            let n = u16(o + 28)
            out.append(
                (
                    String(decoding: bytes[(o + 46)..<(o + 46 + n)], as: UTF8.self), u32(o + 16),
                    u32(o + 24)
                ))
            o += 46 + n + u16(o + 30) + u16(o + 32)
        }
        return out
    }
}
