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
    public static let finishedSuffix = ".jsonl"
    static let folderMode: mode_t = 0o700
    static let fileMode: mode_t = 0o600

    public struct InUse: Error, CustomStringConvertible {
        public let directory: URL
        public var description: String { "another agent is writing to \(directory.path)" }
    }

    public let directory: URL
    private let now: @Sendable () -> Date
    private let lock = NSLock()
    private var lockFile: Int32 = -1
    private var handle: FileHandle?
    private var tailMayBeTorn = false
    private var lastFinished = SpoolTime(milliseconds: 0)

    public init(directory: URL, now: @escaping @Sendable () -> Date) {
        self.directory = directory
        self.now = now
    }

    deinit {
        try? handle?.close()
        if lockFile >= 0 { close(lockFile) }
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
            if tailMayBeTorn {
                try dropUnfinishedLine(file)
                tailMayBeTorn = false
            }
            try file.seekToEnd()
            do {
                try file.write(contentsOf: line)
            } catch {
                tailMayBeTorn = true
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

    private func startIfNeeded() throws {
        guard lockFile < 0 else { return }
        try FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
        chmod(directory.path, Self.folderMode)
        let lockPath = directory.appendingPathComponent(Self.lockFileName).path
        let descriptor: Int32
        do {
            descriptor = try lockExclusively(lockPath, mode: Self.fileMode)
        } catch is LockHeld {
            throw InUse(directory: directory)
        }
        fchmod(descriptor, Self.fileMode)
        chmod(openFile.path, Self.fileMode)
        let names = try FileManager.default.contentsOfDirectory(atPath: directory.path)
        let stamps = names.compactMap { name in
            name.hasSuffix(Self.finishedSuffix) ? SpoolTime(fileStamp: name.dropLast(Self.finishedSuffix.count)) : nil
        }
        lastFinished = max(lastFinished, stamps.max() ?? lastFinished)
        lockFile = descriptor
    }

    private func openHandle() throws -> FileHandle {
        if let handle { return handle }
        if !FileManager.default.fileExists(atPath: openFile.path) {
            FileManager.default.createFile(atPath: openFile.path, contents: nil, attributes: [.posixPermissions: Self.fileMode])
        }
        let file = try FileHandle(forUpdating: openFile)
        handle = file
        return file
    }

    private func finishLocked() throws -> URL? {
        guard FileManager.default.fileExists(atPath: openFile.path) else { return nil }
        let file = try openHandle()
        try dropUnfinishedLine(file)
        tailMayBeTorn = false
        guard try file.seekToEnd() > 0 else { return nil }
        try file.synchronize()
        while true {
            let stamp = SpoolTime(milliseconds: max(SpoolTime(now()).milliseconds, lastFinished.milliseconds + 1))
            let finished = directory.appendingPathComponent(stamp.fileStamp + Self.finishedSuffix)
            if renamex_np(openFile.path, finished.path, UInt32(RENAME_EXCL)) == 0 {
                try? file.close()
                handle = nil
                lastFinished = stamp
                return finished
            }
            guard errno == EEXIST else { throw posixError() }
            lastFinished = stamp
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
