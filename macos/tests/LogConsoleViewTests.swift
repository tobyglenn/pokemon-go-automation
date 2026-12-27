// Compile with swiftc -parse-as-library macos/{PoGOTheme,LogConsoleView}.swift and this file.
// All checks use an offscreen AppKit view with synthetic text, without launching PoGO Fleet.
import AppKit
import Foundation

private final class EditCounter: NSObject, NSTextStorageDelegate {
    var edits: [NSRange] = []
    func textStorage(
        _ textStorage: NSTextStorage, didProcessEditing editedMask: NSTextStorageEditActions,
        range editedRange: NSRange, changeInLength delta: Int
    ) {
        if editedMask.contains(.editedCharacters) { edits.append(editedRange) }
    }
}

@main @MainActor
private struct LogConsoleViewTests {
    private static func originalFormat(_ text: String, newestFirst: Bool) -> String {
        let normalized = text.replacingOccurrences(of: "\r\n", with: "\n").replacingOccurrences(of: "\r", with: "\n")
        if normalized.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty { return "waiting" }
        guard newestFirst else { return normalized }
        var lines = normalized.components(separatedBy: "\n")
        while lines.last == "" { lines.removeLast() }
        return lines.reversed().joined(separator: "\n")
    }

    private static func document(_ raw: String, _ latest: Bool, key: String = "job") -> LogConsoleView {
        LogConsoleView(text: raw, documentKey: key, newestFirst: latest, placeholder: "waiting")
    }

    private static func verifyStreaming(_ latest: Bool) {
        let scroll = ConsoleScrollView(frame: NSRect(x: 0, y: 0, width: 630, height: 375))
        let view = scroll.documentView as! NSTextView
        precondition(view.isSelectable && !view.isEditable && view.usesFindBar && view.isIncrementalSearchingEnabled)
        let counter = EditCounter()
        view.textStorage!.delegate = counter
        var text = ""
        let chunks = [
            "", "  ", "\r", "\n", "a", "bc", "\r", "\n\n", "  ", "\nsecond", " line\nthird", "\n\n",
            "\r\r\n", "paused 🧑", "‍💻", " e", "\u{301}", "\n", "🍎\rnew line\n", "最後の行", "\r", "\n",
        ]
        for chunk in chunks + chunks.reversed() {
            text += chunk
            let expected = originalFormat(text, newestFirst: latest)
            let formatted = formatConsoleLog(text, newestFirst: latest, placeholder: "waiting")
            precondition(formatted.utf8.elementsEqual(expected.utf8))
            scroll.update(document(text, latest))
            precondition(view.string.utf8.elementsEqual(expected.utf8), "Incorrect ordering after chunk \(chunk.debugDescription)")
        }
        // Foundation's default canonical-equivalence search can skip a literal CR
        // next to an isolated combining mark. Streaming and initial load must agree.
        let marked = "first\r\u{301}second"
        let expected = latest ? "\u{301}second\nfirst" : "first\n\u{301}second"
        scroll.update(document("first\r", latest))
        scroll.update(document(marked, latest))
        precondition(view.string == expected)
        precondition(formatConsoleLog(marked, newestFirst: latest, placeholder: "") == expected)
        scroll.update(document(" ", latest, key: "new"))
        scroll.update(LogConsoleView(text: " ", documentKey: "new", newestFirst: latest, placeholder: "empty"))
        precondition(view.string == "empty")
        let raw = "first\nselected 🐾\nthird"
        scroll.update(document(raw, latest))
        let initial = (view.string as NSString).range(of: "selected 🐾")
        view.setSelectedRange(initial)
        let before = counter.edits.count
        for _ in 0..<15 { scroll.update(document(raw, latest)) }
        precondition(counter.edits.count == before && view.selectedRange() == initial)
        let newRaw = raw + " part two\r\nfourth line\n"
        scroll.update(document(newRaw, latest))
        precondition(view.string == originalFormat(newRaw, newestFirst: latest))
        precondition((view.string as NSString).substring(with: view.selectedRange()) == "selected 🐾")
        precondition(counter.edits.count == before + 1 && counter.edits.last!.length < view.textStorage!.length)
        scroll.update(document(newRaw, !latest))
        precondition(view.string == originalFormat(newRaw, newestFirst: !latest))
        scroll.update(document("shortened", !latest, key: "other"))
        precondition(view.string == "shortened" && view.selectedRange().length == 0)
    }

    private static func visibleRange(_ scroll: ConsoleScrollView) -> NSRange {
        let view = scroll.documentView as! NSTextView
        let layout = view.layoutManager!
        let container = view.textContainer!
        // The first pass can refine TextKit's height estimate for offscreen paragraphs.
        for _ in 0..<2 {
            let rect = scroll.contentView.bounds.offsetBy(dx: -view.textContainerOrigin.x, dy: -view.textContainerOrigin.y)
            layout.ensureLayout(forBoundingRect: rect, in: container)
        }
        let rect = scroll.contentView.bounds.offsetBy(dx: -view.textContainerOrigin.x, dy: -view.textContainerOrigin.y)
        let glyphs = layout.glyphRange(forBoundingRect: rect, in: container)
        return layout.characterRange(forGlyphRange: glyphs, actualGlyphRange: nil)
    }

    private static func verifyScrolling(_ latest: Bool) {
        let scroll = ConsoleScrollView(frame: NSRect(x: 0, y: 0, width: 640, height: 420))
        let view = scroll.documentView as! NSTextView
        var text = (0..<20_000).map { "Line \($0) | " + String(repeating: "text ", count: 18) + "\n" }.joined()
        scroll.update(document(text, latest))
        scroll.layoutSubtreeIfNeeded()
        for width: CGFloat in [640, 920, 360, 640] {
            scroll.setFrameSize(NSSize(width: width, height: 400))
            scroll.layoutSubtreeIfNeeded()
            text += "new console output\n"
            scroll.update(document(text, latest))
            let edge = visibleRange(scroll)
            precondition(latest ? edge.location == 0 : NSMaxRange(edge) == view.textStorage!.length)
        }
        scroll.contentView.scroll(to: NSPoint(x: 0, y: 1_500))
        scroll.reflectScrolledClipView(scroll.contentView)
        let before = visibleRange(scroll)
        let expected = (view.string as NSString).substring(with: before)
        let addition = String(repeating: "a line of output ✓\n", count: 5)
        scroll.update(document(text + addition, latest))
        let after = visibleRange(scroll)
        precondition(after.location == before.location + (latest ? addition.utf16.count : 0))
        precondition((view.string as NSString).substring(with: after) == expected)
        precondition(view.textStorage!.length == text.utf16.count + addition.utf16.count - (latest ? 1 : 0))
    }

    static func main() {
        _ = NSApplication.shared
        for latest in [true, false] {
            verifyStreaming(latest)
            verifyScrolling(latest)
        }
        print("PASS  Console line endings, Unicode chunks, selection, incremental edits, order, resize and scroll anchors")
    }
}
