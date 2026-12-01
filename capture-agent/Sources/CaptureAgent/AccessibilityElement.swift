import ApplicationServices

public enum AccessibilityResult<Value> {
    case value(Value)
    case missing
    case timedOut
}

public protocol AccessibilityElement: Hashable {
    /// A text attribute, or a URL attribute as its address.
    func string(_ attribute: String) -> AccessibilityResult<String>
    func element(_ attribute: String) -> AccessibilityResult<Self>
    func elements(_ attribute: String) -> AccessibilityResult<[Self]>
    func setTrue(_ attribute: String) -> AccessibilityResult<Void>
    func frame() -> AccessibilityResult<CGRect>
}

public struct LiveAccessibilityElement: AccessibilityElement {
    let raw: AXUIElement

    public static func == (lhs: Self, rhs: Self) -> Bool {
        CFEqual(lhs.raw, rhs.raw)
    }

    public func hash(into hasher: inout Hasher) {
        hasher.combine(CFHash(raw))
    }

    public static func setProcessCallTimeout(_ timeout: TimeInterval) {
        AXUIElementSetMessagingTimeout(AXUIElementCreateSystemWide(), Float(timeout))
    }

    public static func application(_ processIdentifier: pid_t) -> Self {
        Self(raw: AXUIElementCreateApplication(processIdentifier))
    }

    public static var systemWide: Self {
        Self(raw: AXUIElementCreateSystemWide())
    }

    public var processIdentifier: pid_t? {
        var pid: pid_t = 0
        return AXUIElementGetPid(raw, &pid) == .success ? pid : nil
    }

    public func string(_ attribute: String) -> AccessibilityResult<String> {
        switch copy(attribute) {
        case .value(let value): ((value as? String) ?? (value as? URL)?.absoluteString).map { .value($0) } ?? .missing
        case .missing: .missing
        case .timedOut: .timedOut
        }
    }

    public func element(_ attribute: String) -> AccessibilityResult<Self> {
        switch copy(attribute) {
        case .value(let value) where CFGetTypeID(value) == AXUIElementGetTypeID():
            .value(Self(raw: value as! AXUIElement))
        case .value, .missing: .missing
        case .timedOut: .timedOut
        }
    }

    public func elements(_ attribute: String) -> AccessibilityResult<[Self]> {
        switch copy(attribute) {
        case .value(let value): (value as? [AXUIElement]).map { .value($0.map(Self.init)) } ?? .missing
        case .missing: .missing
        case .timedOut: .timedOut
        }
    }

    public func setTrue(_ attribute: String) -> AccessibilityResult<Void> {
        switch AXUIElementSetAttributeValue(raw, attribute as CFString, kCFBooleanTrue) {
        case .success: .value(())
        case .cannotComplete: .timedOut
        default: .missing
        }
    }

    public func frame() -> AccessibilityResult<CGRect> {
        var origin = CGPoint.zero
        var size = CGSize.zero
        switch (copy("AXPosition"), copy("AXSize")) {
        case (.value(let position), .value(let extent))
            where CFGetTypeID(position) == AXValueGetTypeID() && CFGetTypeID(extent) == AXValueGetTypeID():
            guard AXValueGetValue(position as! AXValue, .cgPoint, &origin), AXValueGetValue(extent as! AXValue, .cgSize, &size) else {
                return .missing
            }
            return .value(CGRect(origin: origin, size: size))
        case (.timedOut, _), (_, .timedOut): return .timedOut
        default: return .missing
        }
    }

    private func copy(_ attribute: String) -> AccessibilityResult<CFTypeRef> {
        var value: CFTypeRef?
        switch AXUIElementCopyAttributeValue(raw, attribute as CFString, &value) {
        case .success: return value.map { .value($0) } ?? .missing
        case .cannotComplete: return .timedOut
        default: return .missing
        }
    }
}
