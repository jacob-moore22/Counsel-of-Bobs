//! Everything the daemon knows and does, without how clients reach it: projects, cards, runs and who is watching.
//!
//! Plans, reviews and retries come later and build on this.

mod board;
mod discover;
mod hand;
mod place;
mod prompt;
mod signal;
mod work;

pub use board::{Board, Sent};
pub use discover::{PORTS, discover};
pub use place::Watching;
pub use signal::Signal;
