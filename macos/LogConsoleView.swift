import AppKit
import SwiftUI

private func normalizedLog(_ text: String) -> String {
    guard text.utf8.contains(13) else { return text }
    return text.replacingOccurrences(of: "\r\n", with: "\n", options: .literal)
        .replacingOccurrences(of: "\r", with: "\n", options: .literal)
}

/// Split at ASCII line feeds without allocating a String for every log line. In newest-first
/// mode trailing empty lines stay hidden until another line arrives.
private func reversedLogLines(_ normalized: String) -> (body: String, pending: Int) {
    var text = normalized
    return text.withUTF8 { bytes in
        var end = bytes.endIndex
        while end > 0, bytes[end - 1] == 10 { end -= 1 }
        let pending = bytes.endIndex - end
        var output: [UInt8] = []
        output.reserveCapacity(end)
        for i in (0..<end).reversed() where bytes[i] == 10 {
            output.append(contentsOf: bytes[(i + 1)..<end])
            output.append(10)
            end = i
        }
        output.append(contentsOf: bytes[..<end])
        return (String(decoding: output, as: UTF8.self), pending)
    }
}

private func formattedLog(_ raw: String, newestFirst: Bool, placeholder: String) -> (body: String, pending: Int, empty: Bool) {
    guard raw.rangeOfCharacter(from: CharacterSet.whitespacesAndNewlines.inverted) != nil else {
        return (placeholder, 0, true)
    }
    let normalized = normalizedLog(raw)
    guard newestFirst else { return (normalized, 0, false) }
    let reversed = reversedLogLines(normalized)
    return (reversed.body, reversed.pending, false)
}

func formatConsoleLog(_ raw: String, newestFirst: Bool, placeholder: String) -> String {
    formattedLog(raw, newestFirst: newestFirst, placeholder: placeholder).body
}

/// Compare exact bytes, including an incomplete CRLF or a grapheme continued by a later chunk.
private func appendedText(_ raw: String, after previous: String) -> String? {
    let count = previous.utf8.count
    guard raw.utf8.count > count else { return nil }
    var current = raw
    var old = previous
    return current.withUTF8 { bytes in
        old.withUTF8 { prefix in
            guard bytes.prefix(count).elementsEqual(prefix) else { return nil }
            let joinsCRLF = prefix.last == 13 && bytes[count] == 10
            let start = joinsCRLF ? count + 1 : count
            return normalizedLog(String(decoding: bytes[start...], as: UTF8.self))
        }
    }
}

struct LogConsoleView: NSViewRepresentable {
    let text: String
    let documentKey: String
    let newestFirst: Bool
    let placeholder: String

    func sizeThatFits(_ proposal: ProposedViewSize, nsView: ConsoleScrollView, context: Context) -> CGSize? {
        proposal.replacingUnspecifiedDimensions(by: CGSize(width: 420, height: 240))
    }

    func makeNSView(context: Context) -> ConsoleScrollView {
        let scroll = ConsoleScrollView(frame: NSRect(x: 0, y: 0, width: 640, height: 420))
        scroll.update(self)
        return scroll
    }

    func updateNSView(_ scrollView: ConsoleScrollView, context: Context) {
        scrollView.update(self)
    }
}

/// Use AppKit's selectable, searchable text view. Keep document state with the view so
/// unrelated SwiftUI updates do not format or relayout an unchanged log.
final class ConsoleScrollView: NSScrollView {
    private var previous: LogConsoleView?
    private var showingPlaceholder = false
    private var pendingLineBreaks = 0
    private var viewport: NSSize = .zero
    private var sizing = false
    private let textStyle: [NSAttributedString.Key: Any] = [
        .font: NSFont.monospacedSystemFont(ofSize: 12.5, weight: .regular),
        .foregroundColor: PoGOTheme.consoleTextNS,
    ]

    override init(frame frameRect: NSRect) {
        super.init(frame: frameRect)
        hasVerticalScroller = true
        hasHorizontalScroller = false
        autohidesScrollers = false
        borderType = .noBorder
        drawsBackground = true
        backgroundColor = PoGOTheme.consoleBgNS
        scrollerKnobStyle = .light
        contentView.drawsBackground = true
        contentView.backgroundColor = PoGOTheme.consoleBgNS

        let storage = NSTextStorage()
        let layout = NSLayoutManager()
        layout.allowsNonContiguousLayout = true
        storage.addLayoutManager(layout)
        let container = NSTextContainer(size: NSSize(width: max(200, contentSize.width - 28), height: .greatestFiniteMagnitude))
        container.widthTracksTextView = true
        layout.addTextContainer(container)
        let view = NSTextView(frame: NSRect(origin: .zero, size: contentSize), textContainer: container)
        view.isEditable = false
        view.isSelectable = true
        view.isRichText = false
        view.importsGraphics = false
        view.allowsUndo = false
        view.usesFindBar = true
        view.isIncrementalSearchingEnabled = true
        view.drawsBackground = true
        view.backgroundColor = PoGOTheme.consoleBgNS
        view.typingAttributes = textStyle
        view.textContainerInset = NSSize(width: 14, height: 14)
        view.isHorizontallyResizable = false
        view.isVerticallyResizable = true
        view.autoresizingMask = [.width]
        view.minSize = .zero
        view.maxSize = NSSize(width: CGFloat.greatestFiniteMagnitude, height: CGFloat.greatestFiniteMagnitude)
        documentView = view
    }

    @available(*, unavailable)
    required init?(coder: NSCoder) { nil }

    private struct ReadingPosition {
        var character: Int
        let offset: CGFloat
    }

    private func readingPosition(in view: NSTextView) -> ReadingPosition? {
        guard let layout = view.layoutManager, let container = view.textContainer, layout.numberOfGlyphs > 0 else { return nil }
        let visible = contentView.bounds.offsetBy(dx: -view.textContainerOrigin.x, dy: -view.textContainerOrigin.y)
        layout.ensureLayout(forBoundingRect: visible, in: container)
        let glyphs = layout.glyphRange(forBoundingRect: visible, in: container)
        guard glyphs.length > 0 else { return nil }
        let character = layout.characterIndexForGlyph(at: glyphs.location)
        let fragment = layout.lineFragmentRect(forGlyphAt: glyphs.location, effectiveRange: nil)
        return ReadingPosition(character: character, offset: visible.minY - fragment.minY)
    }

    private var resizing: (bottom: Bool, position: ReadingPosition?)?

    override func setFrameSize(_ newSize: NSSize) {
        if !sizing, resizing == nil, frame.size != newSize, let document = previous, let view = documentView as? NSTextView {
            let top = contentView.bounds.minY <= 10
            let bottom = contentView.bounds.maxY >= view.frame.height - 16 && (!top || !document.newestFirst)
            resizing = (bottom, top || bottom ? nil : readingPosition(in: view))
        }
        super.setFrameSize(newSize)
    }

    override func layout() {
        super.layout()
        guard !sizing, let view = documentView as? NSTextView else { return }
        let saved = resizing
        resizing = nil
        guard viewport != contentSize else { return }
        let bottom = saved?.bottom ?? (previous?.newestFirst == false && contentView.bounds.maxY >= view.frame.height - 16)
        let position = saved?.position ?? (saved == nil && !bottom && contentView.bounds.minY > 10 ? readingPosition(in: view) : nil)
        syncSize(view, pinBottom: bottom, reading: position)
    }

    private func syncSize(_ view: NSTextView, pinBottom: Bool, reading: ReadingPosition? = nil) {
        guard !sizing, let layout = view.layoutManager, let container = view.textContainer else { return }
        sizing = true
        defer { sizing = false }
        viewport = contentSize
        let width = max(240, viewport.width)
        if abs(view.frame.width - width) > 0.5 {
            view.setFrameSize(NSSize(width: width, height: view.frame.height))
        }
        let length = view.textStorage?.length ?? 0
        var top: CGFloat = 0
        if length > 0 {
            let buffer = max(1024, Int(min(32_768, (viewport.width / 6) * (viewport.height / 12))))
            // Both edges need firm bounds even before the user has scrolled there.
            let count = min(length, buffer)
            layout.ensureLayout(forCharacterRange: NSRange(location: 0, length: count))
            if length > count {
                layout.ensureLayout(forCharacterRange: NSRange(location: length - count, length: count))
            }
            if let reading {
                let anchor = min(length - 1, reading.character)
                let start = max(0, anchor - 128)
                let end = min(length, anchor + buffer)
                layout.ensureLayout(forCharacterRange: NSRange(location: start, length: end - start))
                let glyph = layout.glyphIndexForCharacter(at: anchor)
                top = layout.lineFragmentRect(forGlyphAt: glyph, effectiveRange: nil).minY + view.textContainerOrigin.y + reading.offset
            }
        }
        let used = layout.usedRect(for: container).maxY + view.textContainerInset.height * 2
        let height = max(viewport.height, ceil(used))
        if abs(view.frame.height - height) > 0.5 {
            view.setFrameSize(NSSize(width: width, height: height))
        }
        let maxY = max(0, height - viewport.height)
        let y = pinBottom ? maxY : min(maxY, max(0, top))
        contentView.scroll(to: NSPoint(x: 0, y: y))
        reflectScrolledClipView(contentView)
    }

    func update(_ document: LogConsoleView) {
        guard let view = documentView as? NSTextView, let storage = view.textStorage else { return }
        let switched = previous?.documentKey != document.documentKey || previous?.newestFirst != document.newestFirst
        if !switched, previous?.text.utf8.count == document.text.utf8.count, previous?.text == document.text,
           !showingPlaceholder || previous?.placeholder == document.placeholder {
            return
        }

        let oldHeight = view.frame.height
        let visible = contentView.bounds
        let atTop = visible.minY <= 10
        let atBottom = visible.maxY >= oldHeight - 16
        let append = !switched && !showingPlaceholder ? previous.flatMap { appendedText(document.text, after: $0.text) } : nil
        let pinBottom = !document.newestFirst && (switched || atBottom)
        var reading = (!switched && !atTop && !pinBottom) ? readingPosition(in: view) : nil
        previous = document
        if let append {
            guard !append.isEmpty else { return }
            var ranges = view.selectedRanges.map(\.rangeValue)
            storage.beginEditing()
            func insert(_ text: String, at index: Int) {
                guard !text.isEmpty else { return }
                let chunk = NSAttributedString(string: text, attributes: textStyle)
                if let saved = reading, saved.character >= index { reading?.character += chunk.length }
                for i in ranges.indices {
                    if ranges[i].location >= index {
                        ranges[i].location += chunk.length
                    } else if NSMaxRange(ranges[i]) > index {
                        ranges[i].length += chunk.length
                    }
                }
                storage.insert(chunk, at: index)
            }
            if document.newestFirst {
                // Complete the existing first line before prepending any whole newer lines.
                let continuation = pendingLineBreaks == 0 ? append.prefix { $0 != "\n" } : append.prefix(0)
                if !continuation.isEmpty {
                    let end = storage.mutableString.range(of: "\n", options: .literal).location
                    insert(String(continuation), at: end == NSNotFound ? storage.length : end)
                }
                let rest = String(append[continuation.endIndex...])
                let added = reversedLogLines(rest)
                if added.body.isEmpty {
                    pendingLineBreaks += added.pending
                } else {
                    insert(added.body + String(repeating: "\n", count: pendingLineBreaks), at: 0)
                    pendingLineBreaks = added.pending
                }
            } else {
                insert(append, at: storage.length)
            }
            storage.endEditing()
            let saved = ranges.map { NSValue(range: $0) }
            if view.selectedRanges != saved { view.selectedRanges = saved }
        } else {
            let rendered = formattedLog(document.text, newestFirst: document.newestFirst, placeholder: document.placeholder)
            showingPlaceholder = rendered.empty
            pendingLineBreaks = rendered.pending
            storage.setAttributedString(NSAttributedString(string: rendered.body, attributes: textStyle))
            view.setSelectedRange(NSRange(location: 0, length: 0))
        }

        syncSize(view, pinBottom: pinBottom, reading: reading)
    }
}
