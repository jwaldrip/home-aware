import Foundation

/// Identifier and plain-text rules shared by scan and atlas documents.
public enum Identifiers {
    /// `^[a-z][a-z0-9_-]{0,31}$`, with `outside` reserved.
    public static func isValid(_ id: String) -> Bool {
        guard id != LayoutOpening.outside, (1...32).contains(id.count) else { return false }
        let scalars = Array(id.unicodeScalars)
        guard let first = scalars.first, ("a"..."z").contains(first) else { return false }
        return scalars.dropFirst().allSatisfy {
            ("a"..."z").contains($0) || ("0"..."9").contains($0) || $0 == "_" || $0 == "-"
        }
    }

    /// Lowercase ASCII slug that satisfies `isValid`, falling back to `fallback`.
    public static func slug(_ text: String, fallback: String) -> String {
        let folded = text.folding(
            options: [.diacriticInsensitive, .caseInsensitive],
            locale: Locale(identifier: "en_US_POSIX")
        ).lowercased()
        var out = ""
        var lastWasSeparator = false
        for scalar in folded.unicodeScalars {
            if ("a"..."z").contains(scalar) || ("0"..."9").contains(scalar) {
                out.unicodeScalars.append(scalar)
                lastWasSeparator = false
            } else if !out.isEmpty && !lastWasSeparator {
                out.append("_")
                lastWasSeparator = true
            }
        }
        while out.hasSuffix("_") { out.removeLast() }
        while let first = out.unicodeScalars.first, !("a"..."z").contains(first) {
            out.removeFirst()
        }
        if out.count > 24 { out = String(out.prefix(24)) }
        while out.hasSuffix("_") { out.removeLast() }
        if out.isEmpty || out == LayoutOpening.outside { out = fallback }
        return out
    }
}

/// Allocates identifiers unique across every layout collection.
public struct IdentifierPool {
    private var used: Set<String> = [LayoutOpening.outside]

    public init(reserved: Set<String> = []) {
        used.formUnion(reserved)
    }

    public mutating func make(_ base: String) -> String {
        let root = Identifiers.slug(base, fallback: "item")
        if !used.contains(root) {
            used.insert(root)
            return root
        }
        var n = 2
        while true {
            let suffix = "_\(n)"
            let candidate = String(root.prefix(32 - suffix.count)) + suffix
            if !used.contains(candidate) {
                used.insert(candidate)
                return candidate
            }
            n += 1
        }
    }
}

/// Printable plain text, at most 80 characters, no markup.
public enum PlainText {
    public static func clean(_ text: String, fallback: String) -> String {
        var out = ""
        var lastSpace = false
        for character in text {
            let isControl = character.unicodeScalars.contains {
                CharacterSet.controlCharacters.contains($0)
                    || $0.properties.generalCategory == .format
            }
            if character.isWhitespace
                && !character.unicodeScalars.contains(where: {
                    $0.properties.generalCategory == .format
                })
            {
                if !out.isEmpty && !lastSpace {
                    out.append(" ")
                    lastSpace = true
                }
                continue
            }
            if character == "<" || character == ">" || isControl { continue }
            out.append(character)
            lastSpace = false
        }
        while out.hasSuffix(" ") { out.removeLast() }
        if out.count > 80 { out = String(out.prefix(80)) }
        while out.hasSuffix(" ") { out.removeLast() }
        return out.isEmpty ? fallback : out
    }

    public static func isClean(_ text: String) -> Bool {
        !text.isEmpty && clean(text, fallback: "") == text
    }
}
