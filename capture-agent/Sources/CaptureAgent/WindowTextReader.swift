import Foundation

/// Window read limits, and in flagOffList the apps that never get the accessibility flag.
public struct WindowTextSettings: Equatable, Sendable {
    public var textCapBytes: Int
    public var callTimeout: TimeInterval
    public var windowTimeout: TimeInterval
    public var flagOffList: Set<String>

    public init(
        textCapBytes: Int = 50_000,
        callTimeout: TimeInterval = 0.25,
        windowTimeout: TimeInterval = 2,
        flagOffList: Set<String> = []
    ) {
        self.textCapBytes = textCapBytes
        self.callTimeout = callTimeout
        self.windowTimeout = windowTimeout
        self.flagOffList = flagOffList
    }
}

/// One read of the focused window, with fullLength in UTF-8 bytes.
public struct WindowText: Equatable, Sendable {
    public let title: String?
    public let text: String
    public let fullLength: Int
    public let timedOut: Bool
    public let excluded: Bool

    static let excluded = WindowText(title: nil, text: "", fullLength: 0, timedOut: false, excluded: true)
}

public final class WindowTextReader<Element: AccessibilityElement> {
    let settings: WindowTextSettings
    let denylist: Denylist
    let applicationElement: (pid_t) -> Element
    let hasElectronFramework: (URL) -> Bool
    let now: () -> TimeInterval
    private var flagChecked: Set<ProcessLaunch> = []

    public init(
        settings: WindowTextSettings,
        denylist: Denylist,
        applicationElement: @escaping (pid_t) -> Element,
        hasElectronFramework: @escaping (URL) -> Bool,
        now: @escaping () -> TimeInterval
    ) {
        self.settings = settings
        self.denylist = denylist
        self.applicationElement = applicationElement
        self.hasElectronFramework = hasElectronFramework
        self.now = now
    }

    /// Reads the application's focused window, keeping the text so far if a call or the window budget times out.
    public func read(_ application: FocusedApplication) -> WindowText {
        var walk = WindowWalk<Element>(
            capBytes: settings.textCapBytes,
            deadline: now() + settings.windowTimeout,
            now: now
        )
        let app = applicationElement(application.processIdentifier)
        let launch = ProcessLaunch(application)
        if !flagChecked.contains(launch) {
            let needsFlag = needsAccessibilityFlag(
                application, offList: settings.flagOffList, denylist: denylist, hasElectronFramework: hasElectronFramework
            )
            if !needsFlag || setAccessibilityFlags(on: app) {
                flagChecked.insert(launch)
            }
        }
        var title: String?
        if let window = walk.call({ app.element("AXFocusedWindow") }) {
            title = walk.call { window.string("AXTitle") }
            let document = walk.call { window.string("AXDocument") }.flatMap { $0.isEmpty ? nil : $0 }
            if WindowExclusion.excludesWindow(of: application, title: title, document: document) { return .excluded }
            walk.visit(window)
            let addressUnknown = document == nil && !walk.readPageAddress
            if addressUnknown && WindowExclusion.needsAnAddress(application) { return .excluded }
        }
        if walk.excludedPage { return .excluded }
        return WindowText(
            title: title,
            text: walk.text.text,
            fullLength: walk.text.fullLength,
            timedOut: walk.timedOut,
            excluded: false
        )
    }

    private func setAccessibilityFlags(on app: Element) -> Bool {
        for flag in accessibilityFlags {
            if case .timedOut = app.setTrue(flag) { return false }
        }
        return true
    }
}

private struct ProcessLaunch: Hashable {
    let processIdentifier: pid_t
    let bundleURL: URL?
    let launchDate: Date?

    init(_ application: FocusedApplication) {
        processIdentifier = application.processIdentifier
        bundleURL = application.bundleURL
        launchDate = application.launchDate
    }
}
