//! Lays out text: wraps it, and shows simple Markdown with colors.

use crate::screen::{Style, width};

pub type Line = Vec<(Style, String)>;

/// Wrap a message. `style` is for ordinary text.
pub fn layout(text: &str, max: usize, style: Style) -> Vec<Line> {
    let (mut out, mut code) = (Vec::new(), false);
    for line in text.trim_end().split('\n') {
        let trimmed = line.trim_start();
        if trimmed.starts_with("```") {
            code = !code;
            continue;
        }
        if code {
            out.extend(wrap(&line.chars().map(|c| (c, Style::CODE)).collect::<Vec<_>>(), max, 0, false));
            continue;
        }
        let heading = trimmed.starts_with('#') && trimmed.trim_start_matches('#').starts_with(' ');
        let indent = line.len() - trimmed.len();
        // The lines after a bullet's first start under its text.
        let bullet = trimmed.split_once(' ').map_or(0, |(mark, _)| {
            let number =
                mark.strip_suffix(['.', ')']).is_some_and(|n| !n.is_empty() && n.len() < 4 && n.bytes().all(|b| b.is_ascii_digit()));
            if number || matches!(mark, "-" | "*" | "+") { mark.len() + 1 } else { 0 }
        });
        let shown = if heading { trimmed.trim_start_matches('#').trim_start() } else { line };
        let styled = inline(shown, if heading { Style::BRIGHT } else { style });
        out.extend(wrap(&styled, max, (indent + bullet).min(max / 3), true));
    }
    out
}

/// Take out the marks for **bold** and `code`, and color what's in them.
fn inline(text: &str, base: Style) -> Vec<(char, Style)> {
    let (mut out, mut rest) = (Vec::new(), text);
    while let Some(ch) = rest.chars().next() {
        let marked = [("**", Style::BRIGHT), ("`", Style::CODE)].into_iter().find_map(|(mark, style)| {
            let inner = rest.strip_prefix(mark)?;
            let end = inner.find(mark).filter(|end| *end > 0)?;
            Some((&inner[..end], style, &inner[end + mark.len()..]))
        });
        match marked {
            Some((inner, style, after)) => {
                out.extend(inner.chars().map(|c| (c, style)));
                rest = after;
            }
            None => {
                out.push((ch, base));
                rest = &rest[ch.len_utf8()..];
            }
        }
    }
    out
}

/// Break styled text into lines of at most `max` columns, at spaces if `words`.
fn wrap(text: &[(char, Style)], max: usize, indent: usize, words: bool) -> Vec<Line> {
    let max = max.max(2);
    let (mut lines, mut from) = (Vec::new(), 0);
    loop {
        let lead = if lines.is_empty() { 0 } else { indent.min(max - 2) };
        let (mut used, mut end, mut space) = (lead, from, None);
        while let Some((ch, _)) = text.get(end) {
            used += width(*ch);
            if used > max {
                break;
            }
            if *ch == ' ' && text[from..end].iter().any(|(c, _)| *c != ' ') {
                space = Some(end);
            }
            end += 1;
        }
        let mut next = end;
        if end < text.len() && words {
            if text[end].0 == ' ' {
                next = end + 1;
            } else if let Some(space) = space {
                (end, next) = (space, space + 1);
            }
        }
        let next = if next == from && from < text.len() { from + 1 } else { next };
        let mut line: Line = Vec::new();
        if lead > 0 {
            line.push((Style::TEXT, " ".repeat(lead)));
        }
        for (ch, style) in &text[from..end] {
            match line.last_mut() {
                Some((last, piece)) if last == style => piece.push(*ch),
                _ => line.push((*style, ch.to_string())),
            }
        }
        lines.push(line);
        from = next;
        if from >= text.len() {
            return lines;
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::screen::text_width;

    fn plain(lines: &[Line]) -> Vec<String> {
        lines.iter().map(|l| l.iter().map(|(_, t)| t.as_str()).collect()).collect()
    }

    #[test]
    fn wraps_at_words_and_hangs_bullets() {
        let lines = layout("one two three\n\n- alpha beta gamma\n12. x", 11, Style::TEXT);
        assert_eq!(plain(&lines), ["one two", "three", "", "- alpha", "  beta", "  gamma", "12. x"]);
        assert_eq!(plain(&layout("abcdefghij", 4, Style::TEXT)), ["abcd", "efgh", "ij"]);
        assert_eq!(plain(&layout("日本語", 4, Style::TEXT)), ["日本", "語"]);
    }

    #[test]
    fn markdown_marks_become_colors() {
        let lines = layout("## Title\na **b c** `d` 2*3 **\n```rust\n  let x  =  1;\n```", 40, Style::TEXT);
        assert_eq!(plain(&lines), ["Title", "a b c d 2*3 **", "  let x  =  1;"]);
        assert_eq!(lines[1][1], (Style::BRIGHT, "b c".into()));
        assert_eq!(lines[2][0].0, Style::CODE);
    }

    #[test]
    fn nothing_is_wider_than_asked_and_nothing_hangs() {
        let text = "  - 日本 **語 x** `y\n\n   \n# \n**\n\t- a\u{301}bc 👩\u{200d}💻👩 ---------\n1) ";
        for max in 0..30 {
            for line in plain(&layout(text, max, Style::TEXT)) {
                assert!(text_width(&line) <= max.max(2), "{max}: {line:?}");
            }
        }
    }
}
