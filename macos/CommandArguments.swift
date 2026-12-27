import Foundation

/// Split user-entered command arguments without evaluating a shell. Preserve
/// empty quoted arguments, spaces in paths, and escaped quotes/backslashes.
enum CommandArguments {
    static func split(_ input: String) throws -> [String] {
        var result = [String]()
        var value = ""
        var quote: Character?
        var escaped = false
        var started = false
        for character in input {
            if escaped {
                if quote == "\"", character != "\"", character != "\\" { value.append("\\") }
                value.append(character)
                escaped = false
            } else if character == "\\", quote != "'" {
                escaped = true
                started = true
            } else if let delimiter = quote {
                if character == delimiter { quote = nil } else { value.append(character) }
            } else if character == "\"" || character == "'" {
                quote = character
                started = true
            } else if character.isWhitespace {
                if started { result.append(value) }
                value = ""
                started = false
            } else {
                value.append(character)
                started = true
            }
        }
        guard !escaped, quote == nil else { throw BridgeError("Close the quote or finish the escape in Arguments.") }
        if started { result.append(value) }
        return result
    }
}
