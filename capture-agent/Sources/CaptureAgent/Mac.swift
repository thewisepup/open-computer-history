import Foundation

/// Everything the capture loop asks of the Mac.
public protocol Mac {
    associatedtype Element: AccessibilityElement

    func uptime() -> TimeInterval
    func now() -> Date
    func sleep(_ seconds: TimeInterval)
    func samplePresence() -> Presence
    /// Calls the handler, replacing any earlier one, with the time as the Mac goes to sleep and as it wakes.
    func onSleepChange(_ handler: @escaping @Sendable (SleepChange, Date) -> Void)
    func accessibilityTrusted() -> Bool
    func focusedApplication() -> FocusedApplication?
    func frontmostApplication() -> FocusedApplication?
    func applicationElement(_ processIdentifier: pid_t) -> Element
    func hasElectronFramework(_ bundle: URL) -> Bool
    func focusedWindowImage(_ window: FocusedWindow, longEdge: Int) -> WindowImage
    func post(_ notification: UserNotification, shownLater: @escaping @Sendable () -> Void) -> NotificationPosting
}

public struct LiveMac: Mac, Sendable {
    private let presence = LivePresence()
    private let frontmost = LiveFrontmostApplication()
    private let screenshots = OneRequestAtATime()
    private let notifications = LiveNotifications()

    /// Sets the process-wide accessibility timeout, and starts the sleep, activation and notification listeners.
    public init(callTimeout: TimeInterval) {
        LiveAccessibilityElement.setProcessCallTimeout(callTimeout)
    }

    public func uptime() -> TimeInterval { ProcessInfo.processInfo.systemUptime }
    public func now() -> Date { Date() }
    public func sleep(_ seconds: TimeInterval) { Thread.sleep(forTimeInterval: seconds) }
    public func samplePresence() -> Presence { presence.sample() }
    public func onSleepChange(_ handler: @escaping @Sendable (SleepChange, Date) -> Void) { presence.onSleepChange(handler) }
    public func accessibilityTrusted() -> Bool { isAccessibilityTrusted(prompt: false) }
    public func focusedApplication() -> FocusedApplication? { CaptureAgent.focusedApplication(orFrontmost: frontmost.application) }
    public func frontmostApplication() -> FocusedApplication? { frontmost.application() }

    public func applicationElement(_ processIdentifier: pid_t) -> LiveAccessibilityElement {
        LiveAccessibilityElement.application(processIdentifier)
    }

    public func hasElectronFramework(_ bundle: URL) -> Bool { bundleHasElectronFramework(bundle) }

    public func focusedWindowImage(_ window: FocusedWindow, longEdge: Int) -> WindowImage {
        screenshots.run(timeout: 2, otherwise: .failed) { captureFocusedWindow(window, longEdge: longEdge, answer: $0) }
    }

    public func post(_ notification: UserNotification, shownLater: @escaping @Sendable () -> Void) -> NotificationPosting {
        notifications.post(notification, timeout: 2, shownLater: shownLater)
    }
}
