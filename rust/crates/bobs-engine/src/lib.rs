//! Everything the daemon knows and does, without how clients reach it: projects, cards, runs and who is watching.
//!
//! Plans, reviews and retries come later and build on this.

mod board;
mod place;
mod work;

pub use board::{Board, Started};
pub use place::Watching;
