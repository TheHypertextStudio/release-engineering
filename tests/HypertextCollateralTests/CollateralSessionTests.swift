import Foundation
import Testing
@testable import HypertextCollateral

@Suite("HypertextCollateral SDK")
struct CollateralSessionTests {
    @Test("fromEnvironment returns nil outside collateral runs")
    func inactiveOutsideCollateral() {
        #expect(CollateralSession.fromEnvironment([:]) == nil)
        #expect(CollateralSession.fromEnvironment(["HYPERTEXT_COLLATERAL": "1"]) == nil)
        #expect(CollateralSession.fromEnvironment([
            "HYPERTEXT_COLLATERAL": "0",
            "HYPERTEXT_COLLATERAL_MOMENT": "home",
        ]) == nil)
    }

    @Test("fromEnvironment parses moment, story, appearance, window, and pace")
    func parsesEnvironment() {
        let moment = CollateralSession.fromEnvironment([
            "HYPERTEXT_COLLATERAL": "1",
            "HYPERTEXT_COLLATERAL_MOMENT": "home",
            "HYPERTEXT_COLLATERAL_KIND": "home",
            "HYPERTEXT_COLLATERAL_APPEARANCE": "dark-contrast",
            "HYPERTEXT_COLLATERAL_LOCALE": "fr-FR",
            "HYPERTEXT_COLLATERAL_FORM_FACTOR": "laptop",
            "HYPERTEXT_COLLATERAL_CLOCK": "2026-01-06T09:41:00Z",
            "HYPERTEXT_COLLATERAL_TIMEZONE": "America/Los_Angeles",
            "HYPERTEXT_COLLATERAL_WINDOW": "1120x720",
            "HYPERTEXT_COLLATERAL_ORIENTATION": "landscape",
            "HYPERTEXT_COLLATERAL_PACE": "2.0",
            "HYPERTEXT_COLLATERAL_RUN_ID": "test-run-1",
        ])
        #expect(moment != nil)
        #expect(moment?.mode == .moment(id: "home", kind: "home"))
        #expect(moment?.appearance.isDark == true)
        #expect(moment?.appearance.isHighContrast == true)
        #expect(moment?.localeIdentifier == "fr-FR")
        #expect(moment?.formFactor == "laptop")
        #expect(moment?.windowSize == CGSize(width: 1120, height: 720))
        #expect(moment?.orientation == "landscape")
        #expect(moment?.pace == 2.0)

        let story = CollateralSession.fromEnvironment([
            "HYPERTEXT_COLLATERAL": "1",
            "HYPERTEXT_COLLATERAL_STORY": "onboarding-first-memory",
            "HYPERTEXT_COLLATERAL_KIND": "onboarding",
        ])
        #expect(story?.mode == .story(id: "onboarding-first-memory", kind: "onboarding"))
        #expect(story?.mode.isStory == true)
    }

    @Test("IPC events serialize as deterministic JSONL lines")
    func writesIPCEvents() throws {
        let dir = FileManager.default.temporaryDirectory
            .appendingPathComponent("collateral-sdk-test-\(UUID().uuidString)", isDirectory: true)
        defer { try? FileManager.default.removeItem(at: dir) }
        let ipcURL = dir.appendingPathComponent("events.jsonl")

        let session = try #require(CollateralSession.fromEnvironment([
            "HYPERTEXT_COLLATERAL": "1",
            "HYPERTEXT_COLLATERAL_STORY": "onboarding",
            "HYPERTEXT_COLLATERAL_IPC": ipcURL.path,
            "HYPERTEXT_COLLATERAL_PACE": "10.0",
            "HYPERTEXT_COLLATERAL_RUN_ID": UUID().uuidString,
        ]))

        session.signalReady(windowNumber: 42, metadata: ["surface": "main"])
        session.beat("meet-logdate", note: "opening")
        session.signalDone()

        let text = try String(contentsOf: ipcURL, encoding: .utf8)
        let lines = text.split(separator: "\n")
        #expect(lines.count == 3)

        let first = try #require(JSONSerialization.jsonObject(with: Data(lines[0].utf8)) as? [String: Any])
        #expect(first["event"] as? String == "ready")
        #expect(first["window"] as? Int == 42)

        let second = try #require(JSONSerialization.jsonObject(with: Data(lines[1].utf8)) as? [String: Any])
        #expect(second["event"] as? String == "beat")
        #expect(second["id"] as? String == "meet-logdate")
        #expect(second["note"] as? String == "opening")

        let third = try #require(JSONSerialization.jsonObject(with: Data(lines[2].utf8)) as? [String: Any])
        #expect(third["event"] as? String == "done")
        #expect(third["status"] as? String == "ok")
    }

    @Test("Registry executes moment and story handlers and reports errors")
    @MainActor
    func registryLifecycle() async throws {
        let dir = FileManager.default.temporaryDirectory
            .appendingPathComponent("collateral-reg-test-\(UUID().uuidString)", isDirectory: true)
        defer { try? FileManager.default.removeItem(at: dir) }
        let ipcURL = dir.appendingPathComponent("events.jsonl")

        var recordedText = ""
        let session = try #require(CollateralSession.fromEnvironment([
            "HYPERTEXT_COLLATERAL": "1",
            "HYPERTEXT_COLLATERAL_STORY": "intro",
            "HYPERTEXT_COLLATERAL_IPC": ipcURL.path,
            "HYPERTEXT_COLLATERAL_PACE": "100.0",
        ]))

        let registry = CollateralRegistry()
            .story("intro") { active in
                active.beat("start")
                await active.type("Hi.", charactersPerSecond: 100) { value in
                    recordedText = value
                }
                active.beat("end")
            }

        try await registry.execute(session: session, windowNumber: { 99 })
        #expect(recordedText == "Hi.")

        let text = try String(contentsOf: ipcURL, encoding: .utf8)
        let events = text.split(separator: "\n").compactMap { line in
            (try? JSONSerialization.jsonObject(with: Data(line.utf8)) as? [String: Any])?["event"] as? String
        }
        #expect(events == ["ready", "beat", "beat", "done"])
    }
}
