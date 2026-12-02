import Foundation

public struct PauseSwitch: Sendable {
    public let file: URL

    public init(file: URL) {
        self.file = file
    }

    public var isPaused: Bool {
        FileManager.default.fileExists(atPath: file.path)
    }

    @discardableResult
    public func pause() throws -> Bool {
        guard !isPaused else { return false }
        try FileManager.default.createDirectory(at: file.deletingLastPathComponent(), withIntermediateDirectories: true)
        try Data().write(to: file)
        return true
    }

    @discardableResult
    public func resume() throws -> Bool {
        do {
            try FileManager.default.removeItem(at: file)
            return true
        } catch CocoaError.fileNoSuchFile {
            return false
        }
    }
}

public func pauseCapture(_ pause: PauseSwitch) -> CommandOutcome {
    do {
        guard try pause.pause() else { return CommandOutcome(exitCode: 0, message: "Already paused (\(pause.file.path)).") }
    } catch {
        return CommandOutcome(exitCode: 1, message: "Could not pause: \(error.localizedDescription)")
    }
    return CommandOutcome(
        exitCode: 0,
        message: "Paused (\(pause.file.path)). The running agent stops capturing within a second and stays paused, "
            + "even after a restart, until `\(AgentIdentity.executableName) resume`."
    )
}

public func resumeCapture(_ pause: PauseSwitch) -> CommandOutcome {
    do {
        guard try pause.resume() else { return CommandOutcome(exitCode: 0, message: "Not paused (\(pause.file.path)).") }
    } catch {
        return CommandOutcome(exitCode: 1, message: "Could not resume: \(error.localizedDescription)")
    }
    return CommandOutcome(exitCode: 0, message: "Resumed (\(pause.file.path)). The running agent captures again within a second.")
}
