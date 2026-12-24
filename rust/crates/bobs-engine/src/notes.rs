//! Agents add to the project's memory with lines in their answers, such as `REMEMBER lesson: ...`. Like handing out
//! work, plain text works the same for every kind of agent, also for one that can only look.

use crate::work::Job;
use bobs_memory::{Added, Memory};
use bobs_proto::{MemoryKind, StepKind};
use std::path::Path;

/// How many notes one answer can add.
const MOST: usize = 5;

#[derive(Debug, PartialEq)]
enum Note {
    Remember(MemoryKind, String),
    /// A note's name, and why.
    Forget(String, String),
}

fn read(line: &str) -> Option<Note> {
    let marks = [' ', '*', '-', '`', '#', '>'];
    let line = line.trim_matches(marks);
    if let Some(rest) = line.strip_prefix("REMEMBER").filter(|r| r.starts_with([' ', ':', '*'])) {
        let (head, text) = rest.split_once(':').unwrap_or(("", rest));
        let kind = MemoryKind::parse(head.trim_matches(marks).split([' ', '(', ',']).next().unwrap_or_default());
        // Models like to put a subject there instead of the kind. That's part of the note then.
        let text = if kind.is_some() || head.trim_matches(marks).is_empty() { text } else { rest };
        let text = text.trim_start_matches(marks).trim_start_matches(':').trim_start_matches(marks);
        return (!text.is_empty()).then(|| Note::Remember(kind.unwrap_or(MemoryKind::Fact), text.into()));
    }
    let (name, why) = line.strip_prefix("FORGET ")?.split_once(':').unwrap_or((line.strip_prefix("FORGET ")?, ""));
    let name = name.trim_matches(marks);
    (!name.contains(' ')).then(|| Note::Forget(name.into(), why.trim_matches(marks).into()))
}

/// Take the notes out of an answer. Lines in a code block are only shown, and stay.
fn split(answer: &str) -> (String, Vec<Note>) {
    let (mut rest, mut notes, mut code) = (Vec::<&str>::new(), Vec::new(), false);
    // A heading above the notes has nothing under it any more.
    let bare = |l: &str| {
        let l = l.trim();
        l.is_empty() || l.starts_with('#') || l.ends_with(':') || l.ends_with(":**") || l.bytes().all(|b| b == b'-' || b == b'*')
    };
    for line in answer.lines() {
        code ^= line.trim_start().starts_with("```");
        if let Some(note) = read(line).filter(|_| !code) {
            notes.push(note);
            while rest.pop_if(|l| bare(l)).is_some() {}
            rest.push("");
        } else if !(line.trim().is_empty() && rest.last().is_some_and(|l| l.trim().is_empty())) {
            rest.push(line);
        }
    }
    if notes.is_empty() { (answer.into(), notes) } else { (rest.join("\n").trim().into(), notes) }
}

impl Job {
    /// Store what an answer says to remember, and leave the rest of it.
    pub fn take_notes(&self, answer: &mut String) {
        let (rest, notes) = split(answer);
        if notes.is_empty() {
            return;
        }
        *answer = if rest.is_empty() { "Noted.".into() } else { rest };
        let from = self.part.as_ref().map_or("a chat".into(), |p| format!("job {}", p.job));
        // Whoever only does a step doesn't know enough to throw something away.
        let tidies = self.part.as_ref().is_none_or(|p| p.kind == StepKind::Finish);
        let memory = Memory::new(Path::new(&self.project.folder));
        let mut said = Vec::new();
        {
            let _one_at_a_time = self.place.lock();
            for note in notes.into_iter().take(MOST) {
                said.push(match note {
                    Note::Remember(kind, text) => match memory.add(kind, &text, &self.card.name, &from) {
                        Ok(Added::New(_)) => format!("Remembered for this project ({}): {text}", kind.name()),
                        Ok(Added::Known(_)) => continue,
                        Err(why) => format!("A note wasn't kept: {why}."),
                    },
                    Note::Forget(..) if !tidies => continue,
                    Note::Forget(name, why) => match memory.all() {
                        Ok(all) if all.iter().any(|e| e.name == name && e.pinned) => format!("The note {name} is pinned, so it stays."),
                        Ok(all) if !all.iter().any(|e| e.name == name && e.retired.is_none()) => continue,
                        _ => match memory.retire(&name, &why) {
                            Ok(()) => format!("Retired the note {name}: {why}"),
                            Err(why) => format!("The note {name} couldn't be retired: {why}"),
                        },
                    },
                });
            }
        }
        said.into_iter().for_each(|text| self.note(text));
    }
}

#[test]
fn notes_are_taken_out_of_an_answer() {
    let answer = "All done.\n\n- **REMEMBER lesson:** Run `make db` first.\n```\nREMEMBER fact: only an example\n```\nREMEMBER: no kind\n\
                  REMEMBER rounding rule: Halves go up.\nREMEMBERED: nothing\nFORGET old-note: it's wrong now\nFORGET about it";
    let (rest, notes) = split(answer);
    assert_eq!(rest, "All done.\n\n```\nREMEMBER fact: only an example\n```\n\nREMEMBERED: nothing\n\nFORGET about it");
    assert_eq!(
        notes,
        [
            Note::Remember(MemoryKind::Lesson, "Run `make db` first.".into()),
            Note::Remember(MemoryKind::Fact, "no kind".into()),
            Note::Remember(MemoryKind::Fact, "rounding rule: Halves go up.".into()),
            Note::Forget("old-note".into(), "it's wrong now".into())
        ]
    );
    assert_eq!(split("Done.\n\n---\n\n**Lessons for later:**\nREMEMBER fact: x\n\nBye.").0, "Done.\n\nBye.");
    assert_eq!(split("REMEMBER fact:  "), ("REMEMBER fact:  ".into(), vec![]));
}
