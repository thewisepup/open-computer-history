import CoreGraphics
import Foundation

struct ScreenshotDedup {
    static let windows = 12
    static let pixelTolerance = 24

    struct Window: Equatable {
        let id: CGWindowID
        let title: String?
    }

    /// retriesUnreadText marks a screenshot kept only because the window's last kept text could not be read.
    struct KeptScreenshot {
        let imagePath: String
        let thumbnail: ScreenshotThumbnail
        let keptAt: Date
        let text: KeptText
        var retriesUnreadText = false
    }

    let changePixels: Int
    let keepAfter: TimeInterval
    private var seen: [Entry] = []

    init(changePixels: Int, keepAfter: TimeInterval) {
        self.changePixels = changePixels
        self.keepAfter = keepAfter
    }

    /// Marks the window as just seen and returns its last kept screenshot if the new one duplicates it.
    mutating func see(_ thumbnail: ScreenshotThumbnail, in window: Window, at time: Date) -> KeptScreenshot? {
        guard let index = seen.firstIndex(where: { $0.window == window }) else { return nil }
        let entry = seen.remove(at: index)
        seen.append(entry)
        guard (0...keepAfter).contains(time.timeIntervalSince(entry.kept.keptAt)),
              let changed = thumbnail.changedPixels(from: entry.kept.thumbnail, tolerance: Self.pixelTolerance),
              changed < changePixels
        else { return nil }
        return entry.kept
    }

    mutating func remember(_ kept: KeptScreenshot, for window: Window) {
        seen.removeAll { $0.window == window }
        seen.append(Entry(window: window, kept: kept))
        if seen.count > Self.windows { seen.removeFirst() }
    }

    private struct Entry {
        let window: Window
        let kept: KeptScreenshot
    }
}
