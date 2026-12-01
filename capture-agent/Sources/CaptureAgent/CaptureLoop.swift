import Foundation

final class CaptureLoop<M: Mac> {
    private var decision: CaptureDecision<M.Element>
    private let mac: M
    private let pause: PauseSwitch
    private let pollInterval: TimeInterval
    private let reader: WindowTextReader<M.Element>
    private let writer: RecordWriter
    private var screenshots: (stage: CaptureScreenshot<M>, queue: ScreenshotQueue)?
    private let counts: CaptureCounts
    private let log: AgentLog

    init(
        settings: AgentSettings,
        mac: M,
        spool: any SpoolAppender,
        images: any ImageStore,
        recognize: @escaping @Sendable (URL) throws -> String,
        counts: CaptureCounts,
        log: AgentLog
    ) {
        self.decision = CaptureDecision(
            settings: settings.capture,
            denylist: settings.denylist,
            paused: settings.pause.isPaused,
            apps: AppWatch(
                focusedApplication: mac.focusedApplication,
                frontmostApplication: mac.frontmostApplication,
                denylist: settings.denylist
            ),
            windows: WindowWatch(applicationElement: mac.applicationElement),
            start: mac.uptime(),
            log: log
        )
        self.mac = mac
        self.pause = settings.pause
        self.pollInterval = settings.capture.pollInterval
        self.reader = WindowTextReader(
            settings: settings.windowText,
            denylist: settings.denylist,
            applicationElement: mac.applicationElement,
            hasElectronFramework: mac.hasElectronFramework,
            now: mac.uptime
        )
        self.writer = RecordWriter(spool: spool, counts: counts)
        if settings.screenshots.enabled {
            let stage = CaptureScreenshot(
                mac: mac,
                images: images,
                longEdge: settings.screenshots.longEdge,
                pause: settings.pause,
                idleThreshold: settings.capture.idleThreshold,
                dedup: ScreenshotDedup(changePixels: settings.screenshots.changePixels, keepAfter: settings.screenshots.keepAfter),
                reminder: PermissionReminder(file: settings.permissionReminderFile),
                log: log
            )
            let queue = ScreenshotQueue(
                recognize: recognize,
                capBytes: settings.windowText.textCapBytes,
                timeout: settings.screenshots.recognitionTimeout,
                spool: spool,
                counts: counts,
                log: log
            )
            self.screenshots = (stage, queue)
        }
        self.counts = counts
        self.log = log
        mac.onSleepChange(SleepRecords(pause: settings.pause, writer: writer).receive)
    }

    func run(while keepGoing: () -> Bool) {
        while keepGoing() {
            let started = mac.uptime()
            tick()
            mac.sleep(max(0, started + pollInterval - mac.uptime()))
        }
    }

    func waitForScreenshots() {
        screenshots?.queue.waitUntilWritten()
    }

    func stopRecordingSleep() {
        mac.onSleepChange { _, _ in false }
    }

    func stopScreenshots(by deadline: DispatchTime) -> Int {
        screenshots?.queue.stop(by: deadline) ?? 0
    }

    func tick() {
        let silenceBefore = decision.silence
        let outcome = decision.tick(
            paused: pause.isPaused, presence: mac.samplePresence(), accessibilityTrusted: mac.accessibilityTrusted, at: mac.uptime()
        )
        if decision.silence != silenceBefore { logSilence() }
        switch outcome {
        case .nothing:
            return
        case .paused:
            if writer.write(SpoolRecord.paused(at: mac.now())) { decision.recordedPause(true) }
        case .resumed:
            if writer.write(SpoolRecord.resumed(at: mac.now())) { decision.recordedPause(false) }
        case .excluded(let application, let trigger):
            exclude(application, trigger: trigger, at: mac.now())
        case .capture(let application, let trigger):
            capture(application, trigger: trigger)
        }
    }

    private func capture(_ application: FocusedApplication, trigger: SpoolRecord.Trigger) {
        let capturedAt = mac.now()
        let started = mac.uptime()
        let window = reader.read(application)
        counts.recordRead(seconds: mac.uptime() - started)
        guard !window.excluded else { return exclude(application, trigger: trigger, at: capturedAt) }
        let record = SpoolRecord.capture(
            at: capturedAt,
            trigger: trigger,
            appName: name(of: application),
            bundleID: application.bundleIdentifier,
            windowTitle: window.title,
            text: window.text,
            fullTextBytes: window.fullLength,
            timedOut: window.timedOut
        )
        guard writer.write(record, if: awake) else { return }
        counts.recordWritten(record)
        log.debug(
            .capture,
            "captured \(application.bundleIdentifier ?? "an app without a bundle id") on \(trigger.rawValue), \(window.fullLength) text bytes",
            private: window.title
        )
        guard let shot = screenshots?.stage.take(for: record, of: application) else { return }
        screenshots?.queue.add(shot)
    }

    private func exclude(_ application: FocusedApplication, trigger: SpoolRecord.Trigger, at time: Date) {
        let record = SpoolRecord.excluded(at: time, trigger: trigger, appName: name(of: application), bundleID: application.bundleIdentifier)
        if writer.write(record, if: awake) {
            counts.recordExcluded()
        }
    }

    private func awake() -> Bool {
        !mac.samplePresence().asleep
    }

    private func name(of application: FocusedApplication) -> String {
        application.name ?? application.bundleIdentifier ?? "unknown"
    }

    private func logSilence() {
        if decision.silence.isEmpty {
            log.info(.capture, "capturing again")
        } else {
            log.info(.capture, "silent: " + Silence.allCases.filter(decision.silence.contains).map(\.rawValue).joined(separator: ", "))
        }
    }
}

public final class CaptureStop: @unchecked Sendable {
    public static let grace: TimeInterval = 1

    private let lock = NSLock()
    private let finished = DispatchSemaphore(value: 0)
    private var deadline: DispatchTime?
    private var dropped = 0

    public init() {}

    var requestedDeadline: DispatchTime? { lock.withLock { deadline } }

    /// Stops new captures and returns how many screenshot records were dropped at the deadline, or nil if the capture thread had not finished a second after it.
    public func stop(by deadline: DispatchTime) -> Int? {
        lock.withLock { self.deadline = deadline }
        guard finished.wait(timeout: deadline + Self.grace) == .success else { return nil }
        return lock.withLock { dropped }
    }

    func finish(dropped: Int) {
        lock.withLock { self.dropped = dropped }
        finished.signal()
    }
}

public func startCaptureThread<M: Mac & Sendable>(
    mac: M,
    settings: AgentSettings,
    spool: SpoolWriter,
    images: JPEGImageStore,
    recognize: @escaping @Sendable (URL) throws -> String,
    counts: CaptureCounts,
    stop: CaptureStop,
    log: AgentLog
) {
    let thread = Thread {
        let loop = CaptureLoop(settings: settings, mac: mac, spool: spool, images: images, recognize: recognize, counts: counts, log: log)
        loop.run { stop.requestedDeadline == nil }
        loop.stopRecordingSleep()
        stop.finish(dropped: loop.stopScreenshots(by: stop.requestedDeadline ?? .now()))
    }
    thread.name = "capture"
    thread.stackSize = 8 << 20
    thread.start()
}
