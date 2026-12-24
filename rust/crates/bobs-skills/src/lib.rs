//! Skills that all agents share: instructions, and scripts if need be, for doing one kind of work well.
//!
//! A skill is a folder with a `SKILL.md` that starts with its name and description, the format that Claude Code and
//! Codex use too. Agents only ever get copies that the owner approved, because a skill steers every agent that reads it.

mod check;
mod diff;
mod fetch;
mod library;
mod skill;

pub use library::{Library, Usable};
pub use skill::{Skill, remove};
