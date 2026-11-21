// 本地小票识别：调用 macOS 自带的 Vision / PDFKit，不联网、不需要安装任何东西。
//
// 用法：ocr <文件路径>      （png / jpg / pdf）
// 输出：一行 JSON  {"source": "image" | "pdf-text" | "pdf-ocr", "pages": N, "text": "..."}
//
// - 图片：Vision 识别，同一水平线上的文字合并成一行（"总计   MX$125.53"）。
// - PDF：先直接读取文字层（Uber 等电子小票都有）；没有文字层（扫描件）时渲染前 3 页再识别。
//
// server.py 第一次需要识别时会自动用 swiftc 编译本文件到 tools/bin/ocr。

import AppKit
import Foundation
import ImageIO
import PDFKit
import Vision

struct Output: Encodable {
    let source: String
    let pages: Int
    let text: String
}

struct Piece {
    let text: String
    let midY: CGFloat     // 坐标原点在左下角，y 越大越靠上
    let minX: CGFloat
    let height: CGFloat
}

func fail(_ message: String) -> Never {
    FileHandle.standardError.write((message + "\n").data(using: .utf8)!)
    exit(1)
}

// 把碎片按"行"合并：垂直中心足够接近的放在同一行，行内按 x 从左到右。
func groupRows(_ pieces: [Piece]) -> [String] {
    let sorted = pieces.sorted { $0.midY > $1.midY }
    var rows: [[Piece]] = []
    for p in sorted {
        if let ref = rows.last?.first, abs(ref.midY - p.midY) < max(ref.height, p.height) * 0.5 {
            rows[rows.count - 1].append(p)
        } else {
            rows.append([p])
        }
    }
    return rows.map { row in
        row.sorted { $0.minX < $1.minX }.map { $0.text }.joined(separator: "  ")
    }
}

// ---------- Vision ----------
func makeRequest(_ languages: [String]?) -> VNRecognizeTextRequest {
    let request = VNRecognizeTextRequest()
    request.recognitionLevel = .accurate
    request.usesLanguageCorrection = true
    if let languages = languages, !languages.isEmpty {
        request.recognitionLanguages = languages
    }
    if #available(macOS 13.0, *) {
        request.automaticallyDetectsLanguage = true
    }
    return request
}

enum Languages {
    static let preferred = ["zh-Hans", "zh-Hant", "en-US", "es-ES", "es-MX"]

    static let supported: Set<String> = {
        if #available(macOS 12.0, *) {
            if let list = try? makeRequest(nil).supportedRecognitionLanguages() {
                return Set(list)
            }
        }
        return []
    }()

    static func filtered(_ langs: [String]) -> [String] {
        supported.isEmpty ? langs : langs.filter { supported.contains($0) }
    }
}

func recognize(_ image: CGImage, orientation: CGImagePropertyOrientation = .up) throws -> [String] {
    // 某些系统版本不允许中文与西语同时开启，失败就逐级退回
    let attempts: [[String]?] = [Languages.filtered(Languages.preferred), Languages.filtered(["zh-Hans", "en-US"]), nil]
    var lastError: Error?
    for languages in attempts {
        let request = makeRequest(languages)
        let handler = VNImageRequestHandler(cgImage: image, orientation: orientation, options: [:])
        do {
            try handler.perform([request])
            let observations = (request.results as? [VNRecognizedTextObservation]) ?? []
            let pieces: [Piece] = observations.compactMap { obs in
                guard let best = obs.topCandidates(1).first else { return nil }
                let box = obs.boundingBox
                return Piece(text: best.string, midY: box.midY, minX: box.minX, height: box.height)
            }
            return groupRows(pieces)
        } catch {
            lastError = error
        }
    }
    throw lastError ?? NSError(domain: "ocr", code: 1, userInfo: [NSLocalizedDescriptionKey: "识别失败"])
}

func handleImage(_ url: URL) throws -> Output {
    guard let source = CGImageSourceCreateWithURL(url as CFURL, nil),
          let image = CGImageSourceCreateImageAtIndex(source, 0, nil) else {
        fail("无法读取图片")
    }
    // 手机照片可能带旋转信息（EXIF Orientation）
    var orientation = CGImagePropertyOrientation.up
    if let props = CGImageSourceCopyPropertiesAtIndex(source, 0, nil) as? [CFString: Any],
       let raw = props[kCGImagePropertyOrientation] as? UInt32,
       let o = CGImagePropertyOrientation(rawValue: raw) {
        orientation = o
    }
    let lines = try recognize(image, orientation: orientation)
    return Output(source: "image", pages: 1, text: lines.joined(separator: "\n"))
}

// ---------- PDF ----------
func pdfTextRows(_ page: PDFPage) -> [String] {
    guard let all = page.selection(for: page.bounds(for: .mediaBox)) else { return [] }
    let pieces: [Piece] = all.selectionsByLine().compactMap { sel in
        guard let text = sel.string?.trimmingCharacters(in: .whitespacesAndNewlines), !text.isEmpty else { return nil }
        let box = sel.bounds(for: page)
        return Piece(text: text, midY: box.midY, minX: box.minX, height: max(box.height, 1))
    }
    return groupRows(pieces)
}

func handlePDF(_ url: URL) throws -> Output {
    guard let doc = PDFDocument(url: url) else { fail("无法打开 PDF") }
    var rows: [String] = []
    for i in 0..<min(doc.pageCount, 5) {
        if let page = doc.page(at: i) {
            rows += pdfTextRows(page)
        }
    }
    let joined = rows.joined(separator: "\n")
    if joined.trimmingCharacters(in: .whitespacesAndNewlines).count >= 20 {
        return Output(source: "pdf-text", pages: doc.pageCount, text: joined)
    }
    // 没有文字层：渲染成图片再识别
    var lines: [String] = []
    for i in 0..<min(doc.pageCount, 3) {
        guard let page = doc.page(at: i) else { continue }
        let box = page.bounds(for: .mediaBox)
        let scale = 2200 / max(box.width, box.height, 1)
        let thumb = page.thumbnail(of: NSSize(width: box.width * scale, height: box.height * scale), for: .mediaBox)
        guard let image = thumb.cgImage(forProposedRect: nil, context: nil, hints: nil) else { continue }
        lines += try recognize(image)
    }
    return Output(source: "pdf-ocr", pages: doc.pageCount, text: lines.joined(separator: "\n"))
}

// ---------- main ----------
let args = CommandLine.arguments
guard args.count >= 2 else { fail("用法：ocr <png|jpg|pdf 文件>") }
let url = URL(fileURLWithPath: args[1])

do {
    let output = url.pathExtension.lowercased() == "pdf" ? try handlePDF(url) : try handleImage(url)
    let data = try JSONEncoder().encode(output)
    FileHandle.standardOutput.write(data)
    FileHandle.standardOutput.write("\n".data(using: .utf8)!)
} catch {
    fail("识别失败：\(error.localizedDescription)")
}
