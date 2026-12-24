//! Shows events as plain text. Everything from a model or a command goes through [`printable`].

use bobs_proto::{EndState, Event, What, printable};
use std::io::{self, IsTerminal, StdoutLock, Write};

pub struct Show {
    out: StdoutLock<'static>,
    color: bool,
    /// Whether the cursor is at the start of a line.
    fresh: bool,
    last: Last,
    /// Show who said it, for more than one run.
    names: bool,
}

#[derive(Clone, Copy, PartialEq)]
enum Last {
    Text,
    Thinking,
    Output,
    Other,
}

impl Show {
    pub fn new(names: bool) -> Self {
        let out = io::stdout();
        let color = out.is_terminal() && std::env::var_os("NO_COLOR").is_none();
        Show { out: out.lock(), color, fresh: true, last: Last::Other, names }
    }

    /// Part of something longer, such as an answer.
    fn piece(&mut self, kind: Last, style: &str, text: &str) -> io::Result<()> {
        if self.last != kind {
            self.new_line()?;
            self.last = kind;
        }
        let text = printable(text);
        if text.is_empty() {
            return Ok(());
        }
        self.fresh = text.ends_with('\n');
        self.styled(style, &text)
    }

    fn line(&mut self, style: &str, text: &str) -> io::Result<()> {
        self.new_line()?;
        self.last = Last::Other;
        self.styled(style, &printable(text))?;
        writeln!(self.out)
    }

    fn new_line(&mut self) -> io::Result<()> {
        if !self.fresh {
            writeln!(self.out)?;
            self.fresh = true;
        }
        Ok(())
    }

    fn styled(&mut self, style: &str, text: &str) -> io::Result<()> {
        if self.color && !style.is_empty() { write!(self.out, "\x1b[{style}m{text}\x1b[0m") } else { write!(self.out, "{text}") }
    }

    pub fn event(&mut self, event: &Event) -> io::Result<()> {
        const DIM: &str = "2";
        match &event.what {
            What::Asked { text } if self.names => self.line("1", &format!("> {} (run {}): {text}", event.agent, event.run))?,
            What::Asked { .. } => {}
            What::Text { text } => self.piece(Last::Text, "", text)?,
            What::Thinking { text } if self.color => self.piece(Last::Thinking, DIM, text)?,
            What::Thinking { .. } => {}
            What::ToolStarted { name, detail, .. } => {
                let (first, more) = detail.split_once('\n').map_or((detail.as_str(), ""), |(first, _)| (first, " ..."));
                self.line("36", &format!("* {name}: {first}{more}"))?;
            }
            What::ToolOutput { text, .. } => self.piece(Last::Output, DIM, text)?,
            What::ToolEnded { ok: false, .. } => self.line("31", "  (failed)")?,
            What::ToolEnded { .. } | What::Usage { .. } => {}
            What::Note { text } => self.line("33", &format!("! {text}"))?,
            What::Ended { state: EndState::Done, .. } => self.new_line()?, // its report has just been shown
            What::Ended { state: EndState::Blocked, .. } => self.line("33", "It needs your answer: send it another message.")?,
            What::Ended { state: EndState::Stopped, .. } => self.line("33", "Stopped.")?,
            What::Ended { state: EndState::Error, text } => self.line("31", &format!("It failed: {text}"))?,
        }
        self.out.flush()
    }
}
