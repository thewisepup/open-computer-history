import Foundation
import Vision

/// Reads the text in the image with Vision, one line per recognized line.
public func recognizeText(inImageAt file: URL) throws -> String {
    let request = VNRecognizeTextRequest()
    request.recognitionLevel = .accurate
    request.recognitionLanguages = ["en-US"]
    request.usesLanguageCorrection = true
    return try autoreleasepool {
        try VNImageRequestHandler(url: file).perform([request])
        return (request.results ?? []).compactMap { $0.topCandidates(1).first?.string }.joined(separator: "\n")
    }
}
