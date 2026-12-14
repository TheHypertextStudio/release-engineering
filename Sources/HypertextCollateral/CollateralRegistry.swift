import Foundation

/// Errors raised when executing a collateral moment or story.
public enum CollateralRegistryError: Error, LocalizedError, Equatable {
    case unregisteredMoment(String)
    case unregisteredStory(String)

    public var errorDescription: String? {
        switch self {
        case .unregisteredMoment(let id):
            return "No collateral moment registered for '\(id)'."
        case .unregisteredStory(let id):
            return "No collateral story registered for '\(id)'."
        }
    }
}

/// Declarative per-app registry mapping matrix moment and story IDs to SwiftUI/AppKit setup handlers.
@MainActor
public final class CollateralRegistry {
    public typealias Handler = @MainActor (CollateralSession) async throws -> Void

    private var moments: [String: Handler] = [:]
    private var stories: [String: Handler] = [:]

    public init() {}

    /// Register a static still moment handler. The registry emits `ready` after `prepare` finishes.
    @discardableResult
    public func moment(_ id: String, prepare: @escaping Handler) -> Self {
        moments[id] = prepare
        return self
    }

    /// Register a motion story handler. The registry emits `ready` before `run` starts and `done` after it finishes.
    @discardableResult
    public func story(_ id: String, run: @escaping Handler) -> Self {
        stories[id] = run
        return self
    }

    public var registeredMomentIDs: [String] {
        moments.keys.sorted()
    }

    public var registeredStoryIDs: [String] {
        stories.keys.sorted()
    }

    /// Execute the handler matching `session.mode` and drive the IPC lifecycle.
    public func execute(
        session: CollateralSession,
        windowNumber: @MainActor () -> Int? = { nil }
    ) async throws {
        do {
            switch session.mode {
            case .moment(let id, _):
                guard let handler = moments[id] else {
                    throw CollateralRegistryError.unregisteredMoment(id)
                }
                try await handler(session)
                // Give SwiftUI/CoreAnimation a brief frame turn to flush the prepared state before `ready`.
                await session.pause(0.12)
                session.signalReady(windowNumber: windowNumber())
            case .story(let id, _):
                guard let handler = stories[id] else {
                    throw CollateralRegistryError.unregisteredStory(id)
                }
                await session.pause(0.12)
                session.signalReady(windowNumber: windowNumber())
                try await handler(session)
                session.signalDone(status: "ok")
            }
        } catch {
            session.signalDone(status: "error", error: String(describing: error))
            throw error
        }
    }
}
