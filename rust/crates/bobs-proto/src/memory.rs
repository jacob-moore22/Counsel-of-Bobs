use serde::{Deserialize, Serialize};

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum MemoryKind {
    /// How something is.
    Fact,
    /// What was chosen, and why.
    Decision,
    /// How things are done here.
    Convention,
    /// What went wrong or was learned the hard way.
    Lesson,
}

impl MemoryKind {
    pub const ALL: [MemoryKind; 4] = [MemoryKind::Fact, MemoryKind::Decision, MemoryKind::Convention, MemoryKind::Lesson];

    pub fn name(self) -> &'static str {
        match self {
            MemoryKind::Fact => "fact",
            MemoryKind::Decision => "decision",
            MemoryKind::Convention => "convention",
            MemoryKind::Lesson => "lesson",
        }
    }

    pub fn parse(text: &str) -> Option<Self> {
        Self::ALL.into_iter().find(|k| k.name().eq_ignore_ascii_case(text.trim()))
    }
}

/// Something that all agents of a project know.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct MemoryEntry {
    /// Its file's name, without the ending.
    pub name: String,
    pub kind: MemoryKind,
    pub text: String,
    /// Who wrote it: a card, or `you`.
    pub by: String,
    /// Where it comes from, such as `job 3`.
    pub from: String,
    /// Such as 2026-12-24.
    pub date: String,
    /// Agents always get it, and can't retire it.
    pub pinned: bool,
    /// Why agents don't get it any more.
    pub retired: Option<String>,
}

/// What the owner can do with a project's memory.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(tag = "change", rename_all = "snake_case")]
pub enum MemoryChange {
    Add { kind: MemoryKind, text: String },
    Edit { name: String, text: String },
    Pin { name: String, on: bool },
    Retire { name: String },
    Restore { name: String },
}
