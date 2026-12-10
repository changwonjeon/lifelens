// PDF 페이지 이미지에서 한국어와 영어 텍스트를 기기 내에서 추출한다.
import Foundation
import Vision

var pages: [String] = []
for path in CommandLine.arguments.dropFirst() {
    let request = VNRecognizeTextRequest()
    request.recognitionLevel = .accurate
    request.recognitionLanguages = ["ko-KR", "en-US"]
    do {
        try VNImageRequestHandler(url: URL(fileURLWithPath: path)).perform([request])
        pages.append((request.results ?? []).compactMap {
            $0.topCandidates(1).first?.string
        }.joined(separator: "\n"))
    } catch {
        pages.append("")
    }
}
FileHandle.standardOutput.write(try JSONEncoder().encode(pages))
