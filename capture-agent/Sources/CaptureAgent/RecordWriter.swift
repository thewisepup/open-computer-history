import Foundation

final class RecordWriter: Sendable {
    private let spool: any SpoolAppender
    private let counts: CaptureCounts
    private let lock = NSLock()

    init(spool: any SpoolAppender, counts: CaptureCounts) {
        self.spool = spool
        self.counts = counts
    }

    /// Appends the record if the check, run under the writer's lock, allows it.
    @discardableResult
    func write(_ record: SpoolRecord, if allowed: () -> Bool = { true }) -> Bool {
        lock.withLock {
            guard allowed() else { return false }
            do {
                try spool.append(record)
                return true
            } catch {
                counts.recordFailed(error)
                return false
            }
        }
    }
}
