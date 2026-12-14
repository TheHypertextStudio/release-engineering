import CoreGraphics
import Foundation

/// What the collateral runner asked the app to present for this launch.
public enum CollateralMode: Equatable, Sendable {
    case moment(id: String, kind: String)
    case story(id: String, kind: String)

    public var id: String {
        switch self {
        case .moment(let id, _), .story(let id, _):
            return id
        }
    }

    public var kind: String {
        switch self {
        case .moment(_, let kind), .story(_, let kind):
            return kind
        }
    }

    public var isStory: Bool {
        if case .story = self {
            return true
        }
        return false
    }
}

/// Appearance variant requested by the collateral matrix.
public struct CollateralAppearance: Equatable, Sendable {
    public enum Base: String, Sendable {
        case light
        case dark
    }

    public let rawValue: String
    public let base: Base
    public let isHighContrast: Bool

    public var isDark: Bool {
        base == .dark
    }

    public init(_ rawValue: String) {
        let trimmed = rawValue.trimmingCharacters(in: .whitespacesAndNewlines)
        let resolved = trimmed.isEmpty ? "light" : trimmed
        self.rawValue = resolved
        self.base = resolved.hasPrefix("dark") ? .dark : .light
        self.isHighContrast = resolved.contains("contrast")
    }
}

private final class CollateralIPCSink: @unchecked Sendable {
    private let lock = NSLock()
    private var clearedSuites: Set<String> = []

    func resetOnce(suiteName: String) {
        lock.lock()
        let shouldReset = clearedSuites.insert(suiteName).inserted
        lock.unlock()
        if shouldReset {
            UserDefaults().removePersistentDomain(forName: suiteName)
        }
    }

    func appendLine(_ payload: [String: Any], to url: URL?) {
        guard let url,
              let data = try? JSONSerialization.data(withJSONObject: payload, options: [.sortedKeys]),
              var line = String(data: data, encoding: .utf8)
        else {
            return
        }
        line.append("\n")
        guard let bytes = line.data(using: .utf8) else { return }

        lock.lock()
        defer { lock.unlock() }
        let directory = url.deletingLastPathComponent()
        try? FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        if !FileManager.default.fileExists(atPath: url.path) {
            FileManager.default.createFile(atPath: url.path, contents: nil)
        }
        guard let handle = try? FileHandle(forWritingTo: url) else { return }
        defer { try? handle.close() }
        _ = try? handle.seekToEnd()
        try? handle.write(contentsOf: bytes)
    }
}

/// Typed session parsed from `HYPERTEXT_COLLATERAL_*` environment variables.
///
/// Returns `nil` outside collateral capture so shipping builds pay zero runtime cost.
public struct CollateralSession: Sendable {
    public let mode: CollateralMode
    public let appearance: CollateralAppearance
    public let localeIdentifier: String
    public let locale: Locale
    public let formFactor: String
    public let clock: Date
    public let timeZone: TimeZone
    public let windowSize: CGSize?
    public let orientation: String?
    public let dataDirectory: URL?
    public let ipcURL: URL?
    public let pace: Double
    public let runID: String
    public let environment: [String: String]

    private static let sink = CollateralIPCSink()

    public init(
        mode: CollateralMode,
        appearance: CollateralAppearance,
        localeIdentifier: String,
        formFactor: String,
        clock: Date,
        timeZone: TimeZone,
        windowSize: CGSize?,
        orientation: String?,
        dataDirectory: URL?,
        ipcURL: URL?,
        pace: Double,
        runID: String,
        environment: [String: String] = [:]
    ) {
        self.mode = mode
        self.appearance = appearance
        self.localeIdentifier = localeIdentifier
        self.locale = Locale(identifier: localeIdentifier)
        self.formFactor = formFactor
        self.clock = clock
        self.timeZone = timeZone
        self.windowSize = windowSize
        self.orientation = orientation
        self.dataDirectory = dataDirectory
        self.ipcURL = ipcURL
        self.pace = max(0.1, pace)
        self.runID = runID
        self.environment = environment
    }

    public static func fromEnvironment(
        _ env: [String: String] = ProcessInfo.processInfo.environment
    ) -> CollateralSession? {
        guard env["HYPERTEXT_COLLATERAL"] == "1" else {
            return nil
        }

        let kind = nonEmpty(env["HYPERTEXT_COLLATERAL_KIND"]) ?? "core"
        let mode: CollateralMode
        if let story = nonEmpty(env["HYPERTEXT_COLLATERAL_STORY"]) {
            mode = .story(id: story, kind: kind)
        } else if let moment = nonEmpty(env["HYPERTEXT_COLLATERAL_MOMENT"]) {
            mode = .moment(id: moment, kind: kind)
        } else {
            return nil
        }

        let appearance = CollateralAppearance(env["HYPERTEXT_COLLATERAL_APPEARANCE"] ?? "light")
        let localeID = nonEmpty(env["HYPERTEXT_COLLATERAL_LOCALE"]) ?? "en-US"
        let formFactor = nonEmpty(env["HYPERTEXT_COLLATERAL_FORM_FACTOR"]) ?? "default"
        let clock = parseClock(env["HYPERTEXT_COLLATERAL_CLOCK"])
        let zoneID = nonEmpty(env["HYPERTEXT_COLLATERAL_TIMEZONE"])
        let timeZone = zoneID.flatMap(TimeZone.init(identifier:)) ?? TimeZone(secondsFromGMT: 0) ?? .current
        let windowSize = parseWindow(env["HYPERTEXT_COLLATERAL_WINDOW"])
        let orientation = nonEmpty(env["HYPERTEXT_COLLATERAL_ORIENTATION"])
        let dataDirectory = nonEmpty(env["HYPERTEXT_COLLATERAL_DATA_DIR"]).map { URL(fileURLWithPath: $0, isDirectory: true) }
        let ipcURL = nonEmpty(env["HYPERTEXT_COLLATERAL_IPC"]).map { URL(fileURLWithPath: $0) }
        let rawPace = nonEmpty(env["HYPERTEXT_COLLATERAL_PACE"]).flatMap(Double.init) ?? 1.0
        let runID = nonEmpty(env["HYPERTEXT_COLLATERAL_RUN_ID"]) ?? mode.id

        return CollateralSession(
            mode: mode,
            appearance: appearance,
            localeIdentifier: localeID,
            formFactor: formFactor,
            clock: clock,
            timeZone: timeZone,
            windowSize: windowSize,
            orientation: orientation,
            dataDirectory: dataDirectory,
            ipcURL: ipcURL,
            pace: rawPace,
            runID: runID,
            environment: env
        )
    }

    /// Ephemeral `UserDefaults` isolated to this collateral run so user preferences stay untouched.
    public func isolatedDefaults() -> UserDefaults {
        let sanitized = runID.map { char -> Character in
            char.isLetter || char.isNumber || char == "-" ? char : "-"
        }
        let suiteName = "studio.hypertext.collateral.\(sanitized)"
        Self.sink.resetOnce(suiteName: suiteName)
        return UserDefaults(suiteName: suiteName) ?? .standard
    }

    /// Notify the capture driver that the window and initial UI are settled and ready to record.
    public func signalReady(windowNumber: Int? = nil, metadata: [String: String] = [:]) {
        var payload: [String: Any] = [
            "event": "ready",
            "ts": ProcessInfo.processInfo.systemUptime,
            "pid": Int(ProcessInfo.processInfo.processIdentifier),
        ]
        if let windowNumber {
            payload["window"] = windowNumber
        }
        if !metadata.isEmpty {
            payload["metadata"] = metadata
        }
        Self.sink.appendLine(payload, to: ipcURL)
    }

    /// Emit a named story beat timestamp so downstream tools can extract keyframes or verify pacing.
    public func beat(_ id: String, note: String? = nil) {
        var payload: [String: Any] = [
            "event": "beat",
            "id": id,
            "ts": ProcessInfo.processInfo.systemUptime,
        ]
        if let note {
            payload["note"] = note
        }
        Self.sink.appendLine(payload, to: ipcURL)
    }

    /// Notify the capture driver that choreography is finished.
    public func signalDone(status: String = "ok", error: String? = nil) {
        var payload: [String: Any] = [
            "event": "done",
            "status": status,
            "ts": ProcessInfo.processInfo.systemUptime,
        ]
        if let error {
            payload["error"] = error
        }
        Self.sink.appendLine(payload, to: ipcURL)
    }

    /// Wait in real time, scaled by `HYPERTEXT_COLLATERAL_PACE`.
    public func pause(_ seconds: Double) async {
        let scaled = max(0, seconds) / pace
        guard scaled > 0 else { return }
        try? await Task.sleep(for: .seconds(scaled))
    }

    /// Deliver text naturally character-by-character so recorded animations feel human rather than instant.
    public func type(
        _ text: String,
        charactersPerSecond: Double = 22,
        into update: @MainActor (String) -> Void
    ) async {
        let baseInterval = 1.0 / max(4, charactersPerSecond)
        var current = ""
        await update(current)
        for character in text {
            guard !Task.isCancelled else { return }
            current.append(character)
            await update(current)
            let multiplier: Double = switch character {
            case ".", ",", "!", "?":
                2.4
            case " ":
                1.25
            default:
                1.0
            }
            await pause(baseInterval * multiplier)
        }
    }

    private static func nonEmpty(_ value: String?) -> String? {
        guard let value else { return nil }
        let trimmed = value.trimmingCharacters(in: .whitespacesAndNewlines)
        return trimmed.isEmpty ? nil : trimmed
    }

    private static func parseWindow(_ raw: String?) -> CGSize? {
        guard let raw = nonEmpty(raw) else { return nil }
        let parts = raw.lowercased().split(separator: "x", maxSplits: 1)
        guard parts.count == 2,
              let width = Double(parts[0]),
              let height = Double(parts[1]),
              width > 0,
              height > 0
        else {
            return nil
        }
        return CGSize(width: width, height: height)
    }

    private static func parseClock(_ raw: String?) -> Date {
        guard let raw = nonEmpty(raw) else {
            return Date(timeIntervalSince1970: 1_767_692_460) // 2026-01-06T09:41:00Z
        }
        let withFractional = ISO8601DateFormatter()
        withFractional.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
        if let parsed = withFractional.date(from: raw) {
            return parsed
        }
        let standard = ISO8601DateFormatter()
        standard.formatOptions = [.withInternetDateTime]
        if let parsed = standard.date(from: raw) {
            return parsed
        }
        let local = DateFormatter()
        local.locale = Locale(identifier: "en_US_POSIX")
        local.dateFormat = "yyyy-MM-dd'T'HH:mm:ss"
        return local.date(from: raw) ?? Date(timeIntervalSince1970: 1_767_692_460)
    }
}
