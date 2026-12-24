//! Text from a model can hold terminal control codes. Nothing is printed without going through here.

/// Only what is safe to print: line breaks and tabs stay, other control characters and invisible formatting go.
pub fn printable(text: &str) -> String {
    text.chars().filter(|c| matches!(c, '\n' | '\t') || !(c.is_control() || is_invisible(*c))).collect()
}

/// Characters that change the direction or order of text without showing up themselves.
/// The joiners U+200C and U+200D stay, because emoji and some scripts need them.
fn is_invisible(c: char) -> bool {
    matches!(c, '\u{200B}' | '\u{200E}' | '\u{200F}' | '\u{2028}'..='\u{202E}' | '\u{2060}'..='\u{2069}' | '\u{FEFF}' | '\u{E0000}'..='\u{E007F}')
}

#[cfg(test)]
mod tests {
    use super::printable;

    #[test]
    fn control_codes_go_and_text_stays() {
        assert_eq!(printable("a\x1b[31mred\x1b[0m\r\x07\u{9b}2J"), "a[31mred[0m2J");
        assert_eq!(printable("safe\u{202E}txt.exe"), "safetxt.exe");
        assert_eq!(printable("né 日本語 👩\u{200D}💻\n\tok"), "né 日本語 👩\u{200D}💻\n\tok");
    }
}
