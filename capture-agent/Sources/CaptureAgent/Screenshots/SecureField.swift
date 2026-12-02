enum FocusedField: Equatable {
    case password, other, unknown
}

func focusedField<Element: AccessibilityElement>(in application: Element) -> FocusedField {
    let secure = "AXSecureTextField"
    switch application.element("AXFocusedUIElement") {
    case .missing:
        return .other
    case .timedOut:
        return .unknown
    case .value(let focused):
        guard case .value(let role) = focused.string("AXRole") else { return .unknown }
        switch focused.string("AXSubrole") {
        case .timedOut: return .unknown
        case .value(secure): return .password
        case .value, .missing: return role == secure ? .password : .other
        }
    }
}
