//! The agents themselves. For now there is one kind: [`NativeLoop`], for models that are just a server.

mod history;
mod native;
mod tools;
mod utf8;

pub use native::{NativeLoop, Settings};

use bobs_models::Message;
use bobs_proto::{EndState, What};

/// What an agent needs from whoever runs it.
pub trait Host {
    fn event(&self, what: What);
    /// Messages from the owner that arrived since the last call.
    fn messages(&self) -> Vec<String>;
    /// Keep the conversation, so it can go on later from exactly here.
    fn save(&self, conversation: &[Message]);
}

/// How a run ended.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct End {
    pub state: EndState,
    pub text: String,
}

impl End {
    fn new(state: EndState, text: impl Into<String>) -> Self {
        End { state, text: text.into() }
    }
}
