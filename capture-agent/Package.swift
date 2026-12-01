// swift-tools-version:6.0
import PackageDescription

/// The capture agent macOS starts at login, which writes captures to the spool for the backend.
///
///     main.swift           settings, command line, LiveMac or ScriptedMac
///       |
///     AgentLifecycle        InstanceLock, spool recovery, minute log line and spool finish, SIGTERM stop
///       |
///     CaptureLoop           each tick: CaptureDecision -> WindowTextReader -> RecordWriter -> SpoolWriter
///       |                   SleepRecords writes slept and woke from the sleep notifications
///       |
///     CaptureScreenshot     SecureField -> WindowScreenshot -> ScreenshotDedup -> ImageStore
///       |
///     ScreenshotQueue       TextRecognition, then screenshot records to SpoolWriter in capture order
///
///     StateMachine          the states and events every machine above moves through; a refused event is logged
///
///     SpoolWriter           open.part -> <stamp>.jsonl
let package = Package(
    name: "CaptureAgent",
    platforms: [.macOS(.v14)],
    products: [
        .executable(name: "computer-history-agent", targets: ["computer-history-agent"]),
    ],
    targets: [
        .target(name: "CaptureAgent"),
        .executableTarget(name: "computer-history-agent", dependencies: ["CaptureAgent"]),
        .testTarget(name: "CaptureAgentTests", dependencies: ["CaptureAgent"], resources: [.copy("Fixtures/recognized-text.jpg")]),
    ]
)
