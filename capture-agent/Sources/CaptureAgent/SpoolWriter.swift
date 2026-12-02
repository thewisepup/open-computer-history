import Darwin
import Foundation

public protocol SpoolLine {
    func jsonLine() throws -> Data
}

extension SpoolRecord: SpoolLine {}
extension ScreenshotRecord: SpoolLine {}

public protocol SpoolAppender: AnyObject, Sendable {
    func append(_ record: some SpoolLine) throws
}

public final class SpoolWriter: SpoolAppender, @unchecked Sendable {
    public static let openFileName = "open.part"
    public static let lockFileName = "agent.lock"
    public static let lastFinishedFileName = "last-finished"
    public static let finishedSuffix = ".jsonl"
    static let folderMode: mode_t = 0o700
    static let fileMode: mode_t = 0o600
    static let lastFinishedReadLimit = 64

    public struct InUse: Error, CustomStringConvertible {
        public let directory: URL
        public var description: String { "another agent is writing to \(directory.path)" }
    }

    public let directory: URL
    private let now: @Sendable () -> Date
    private let log: AgentLog
    private let lock = NSLock()
    private var state = SpoolWriterState.notStarted

    public init(directory: URL, now: @escaping @Sendable () -> Date, log: AgentLog) {
        self.directory = directory
        self.now = now
        self.log = log
    }

    deinit {
        switch state {
        case .notStarted:
            break
        case .idle(let spool):
            spool.close()
        case .open(let spool, let file, _):
            try? file.close()
            spool.close()
        }
    }

    var openFile: URL { directory.appendingPathComponent(Self.openFileName) }

    @discardableResult
    public func start() throws -> URL? {
        try finish()
    }

    public func append(_ record: some SpoolLine) throws {
        var line = try record.jsonLine()
        line.append(UInt8(ascii: "\n"))
        try lock.withLock {
            try startIfNeeded()
            let file = try openHandle()
            if case .open(_, _, .unknown) = state {
                try dropUnfinishedLine(file)
                handle(.tailRepaired)
            }
            try file.seekToEnd()
            do {
                try file.write(contentsOf: line)
            } catch {
                handle(.writeFailed)
                throw error
            }
        }
    }

    @discardableResult
    public func finish() throws -> URL? {
        try lock.withLock {
            try startIfNeeded()
            return try finishLocked()
        }
    }

    private func handle(_ event: SpoolWriterState.Event) {
        state.handle(event, log: log, .spool)
    }

    private func startIfNeeded() throws {
        guard case .notStarted = state else { return }
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        chmod(directory.path, Self.folderMode)
        let lockPath = directory.appendingPathComponent(Self.lockFileName).path
        let descriptor: Int32
        do {
            descriptor = try lockExclusively(lockPath, mode: Self.fileMode)
        } catch is LockHeld {
            throw InUse(directory: directory)
        }
        do {
            fchmod(descriptor, Self.fileMode)
            chmod(openFile.path, Self.fileMode)
            let names = try FileManager.default.contentsOfDirectory(atPath: directory.path)
            let stamps = names.compactMap { name in
                name.hasSuffix(Self.finishedSuffix) ? SpoolTime(fileStamp: name.dropLast(Self.finishedSuffix.count)) : nil
            }
            let (lastFinishedFile, saved) = try openLastFinished()
            let lastFinished = max(saved ?? SpoolTime(milliseconds: 0), stamps.max() ?? SpoolTime(milliseconds: 0))
            handle(.started(lockFile: descriptor, lastFinishedFile: lastFinishedFile, lastFinished: lastFinished))
        } catch {
            close(descriptor)
            throw error
        }
    }

    private func openLastFinished() throws -> (descriptor: Int32, saved: SpoolTime?) {
        let path = directory.appendingPathComponent(Self.lastFinishedFileName).path
        let descriptor = open(path, O_RDWR | O_CREAT | O_CLOEXEC, Self.fileMode)
        guard descriptor >= 0 else { throw posixError() }
        fchmod(descriptor, Self.fileMode)
        var bytes = [UInt8](repeating: 0, count: Self.lastFinishedReadLimit)
        let count = pread(descriptor, &bytes, bytes.count, 0)
        guard count >= 0 else {
            let error = posixError()
            close(descriptor)
            throw error
        }
        let firstLine = String(decoding: bytes.prefix(count), as: UTF8.self).split(separator: "\n").first
        return (descriptor, firstLine.flatMap { SpoolTime(fileStamp: $0) })
    }

    private func saveLastFinished(_ stamp: SpoolTime, in spool: SpoolWriterState.Spool) throws {
        let line = Array((stamp.fileStamp + "\n").utf8)
        let written = pwrite(spool.lastFinishedFile, line, line.count, 0)
        guard written == line.count else { throw written < 0 ? posixError() : POSIXError(.EIO) }
    }

    private func openHandle() throws -> FileHandle {
        let exists = FileManager.default.fileExists(atPath: openFile.path)
        if case .open(_, let file, _) = state {
            if exists { return file }
            try? file.close()
            handle(.openFileGone)
        }
        if !exists {
            FileManager.default.createFile(atPath: openFile.path, contents: nil, attributes: [.posixPermissions: Self.fileMode])
        }
        let file = try FileHandle(forUpdating: openFile)
        handle(.opened(file, leftover: exists))
        return file
    }

    private func finishLocked() throws -> URL? {
        guard FileManager.default.fileExists(atPath: openFile.path) else {
            if case .open(_, let file, _) = state {
                try? file.close()
                handle(.openFileGone)
            }
            return nil
        }
        let file = try openHandle()
        try dropUnfinishedLine(file)
        handle(.tailRepaired)
        guard try file.seekToEnd() > 0 else { return nil }
        try file.synchronize()
        guard case .open(let spool, _, _) = state else { return nil }
        var tried = spool.lastFinished
        while true {
            let stamp = SpoolTime(milliseconds: max(SpoolTime(now()).milliseconds, tried.milliseconds + 1))
            let finished = directory.appendingPathComponent(stamp.fileStamp + Self.finishedSuffix)
            try saveLastFinished(stamp, in: spool)
            if renamex_np(openFile.path, finished.path, UInt32(RENAME_EXCL)) == 0 {
                try? file.close()
                handle(.finished(stamp))
                return finished
            }
            guard errno == EEXIST else { throw posixError() }
            tried = stamp
        }
    }

    private func dropUnfinishedLine(_ file: FileHandle) throws {
        let size = try file.seekToEnd()
        guard size > 0 else { return }
        try file.seek(toOffset: size - 1)
        if try file.read(upToCount: 1) == Data([UInt8(ascii: "\n")]) { return }
        try file.seek(toOffset: 0)
        let contents = try file.readToEnd() ?? Data()
        let keep = contents.lastIndex(of: UInt8(ascii: "\n")).map { UInt64($0) + 1 } ?? 0
        try file.truncate(atOffset: keep)
    }
}

/// The spool writer's hold on the spool: not taken yet, taken with no file open, or taken with the open file and whether its last line may be torn.
enum SpoolWriterState: StateMachine {
    struct Spool: Equatable {
        let lockFile: Int32
        let lastFinishedFile: Int32
        let lastFinished: SpoolTime

        func close() {
            Darwin.close(lastFinishedFile)
            Darwin.close(lockFile)
        }
    }

    enum Tail: Equatable {
        case clean, unknown
    }

    enum Event {
        case started(lockFile: Int32, lastFinishedFile: Int32, lastFinished: SpoolTime)
        case opened(FileHandle, leftover: Bool)
        case writeFailed
        case tailRepaired
        case finished(SpoolTime)
        case openFileGone
    }

    static let name = "spool writer"

    case notStarted
    case idle(Spool)
    case open(Spool, FileHandle, tail: Tail)

    func after(_ event: Event) -> SpoolWriterState? {
        switch (self, event) {
        case (.notStarted, .started(let lockFile, let lastFinishedFile, let lastFinished)):
            .idle(Spool(lockFile: lockFile, lastFinishedFile: lastFinishedFile, lastFinished: lastFinished))
        case (.idle(let spool), .opened(let file, let leftover)):
            .open(spool, file, tail: leftover ? .unknown : .clean)
        case (.open(let spool, let file, _), .writeFailed):
            .open(spool, file, tail: .unknown)
        case (.open(let spool, let file, _), .tailRepaired):
            .open(spool, file, tail: .clean)
        case (.open(let spool, _, _), .finished(let stamp)):
            .idle(Spool(lockFile: spool.lockFile, lastFinishedFile: spool.lastFinishedFile, lastFinished: stamp))
        case (.open(let spool, _, _), .openFileGone):
            .idle(spool)
        case (.notStarted, .opened), (.notStarted, .writeFailed), (.notStarted, .tailRepaired), (.notStarted, .finished),
             (.notStarted, .openFileGone), (.idle, .started), (.idle, .writeFailed), (.idle, .tailRepaired),
             (.idle, .finished), (.idle, .openFileGone), (.open, .started), (.open, .opened):
            nil
        }
    }
}
