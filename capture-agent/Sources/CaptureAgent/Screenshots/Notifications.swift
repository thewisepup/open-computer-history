import AppKit
import Foundation
import UserNotifications

/// A notification whose click tries each link in turn until one opens.
public struct UserNotification: Equatable, Sendable {
    public let title: String
    public let body: String
    public let opens: [URL]
}

public enum NotificationPosting: Equatable, Sendable {
    case posted
    case awaitingPermission
    case timedOut(TimeInterval)
    case unavailable(String)
}

@discardableResult
func openFirst(_ links: [URL], using open: (URL) -> Bool) -> URL? {
    links.first(where: open)
}

final class LiveNotifications: NSObject, UNUserNotificationCenterDelegate, @unchecked Sendable {
    private static let opensKey = "opens"

    private static var inAppBundle: Bool { Bundle.main.bundleIdentifier != nil }

    override init() {
        super.init()
        if Self.inAppBundle { UNUserNotificationCenter.current().delegate = self }
    }

    /// Posts the notification, or asks permission and calls shownLater once it is posted, waiting up to the timeout.
    func post(_ notification: UserNotification, timeout: TimeInterval, shownLater: @escaping @Sendable () -> Void) -> NotificationPosting {
        guard Self.inAppBundle else { return .unavailable("the agent is not running from its app bundle") }
        let answer = PendingAnswer<NotificationPosting>()
        UNUserNotificationCenter.current().getNotificationSettings { settings in
            switch settings.authorizationStatus {
            case .notDetermined:
                answer.finish(.awaitingPermission)
                UNUserNotificationCenter.current().requestAuthorization(options: [.alert]) { granted, _ in
                    if granted { Self.add(notification) { error in if error == nil { shownLater() } } }
                }
            case .denied:
                answer.finish(.unavailable("notifications are turned off for the agent"))
            default:
                Self.add(notification) { error in answer.finish(error.map { .unavailable($0.localizedDescription) } ?? .posted) }
            }
        }
        return answer.wait(timeout: timeout) ?? .timedOut(timeout)
    }

    private static func add(_ notification: UserNotification, done: @escaping @Sendable ((any Error)?) -> Void) {
        let content = UNMutableNotificationContent()
        content.title = notification.title
        content.body = notification.body
        content.userInfo = userInfo(for: notification)
        UNUserNotificationCenter.current().add(
            UNNotificationRequest(identifier: "screen-recording", content: content, trigger: nil), withCompletionHandler: done
        )
    }

    static func userInfo(for notification: UserNotification) -> [AnyHashable: Any] {
        [opensKey: notification.opens.map(\.absoluteString)]
    }

    @discardableResult
    static func openLinks(in userInfo: [AnyHashable: Any], using open: (URL) -> Bool) -> URL? {
        openFirst((userInfo[opensKey] as? [String] ?? []).compactMap(URL.init(string:)), using: open)
    }

    func userNotificationCenter(
        _ center: UNUserNotificationCenter, didReceive response: UNNotificationResponse, withCompletionHandler done: @escaping () -> Void
    ) {
        Self.openLinks(in: response.notification.request.content.userInfo, using: NSWorkspace.shared.open)
        done()
    }

    func userNotificationCenter(
        _ center: UNUserNotificationCenter,
        willPresent notification: UNNotification,
        withCompletionHandler done: @escaping (UNNotificationPresentationOptions) -> Void
    ) {
        done([.banner, .list])
    }
}
