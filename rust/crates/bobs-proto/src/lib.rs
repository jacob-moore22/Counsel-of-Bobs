//! Shared types: ids, events and commands. No I/O.
//!
//! Everything an agent does is an [`Event`]. The daemon stores and broadcasts them; chats, the activity window and job
//! status are all views of that stream. Clients talk to the daemon with one [`Request`] per connection, as a line of
//! JSON, and read [`Reply`] lines back.

mod stop;
mod text;

pub use serde;
pub use serde_json as json;
pub use stop::{Hook, Stop};
pub use text::printable;

use serde::{Deserialize, Serialize};

/// Goes up when a client and a daemon can no longer understand each other.
pub const PROTOCOL: u32 = 1;

/// 1-32 lowercase letters, digits, `-` or `_`, starting with a letter. Safe as a file name.
pub fn valid_name(name: &str) -> bool {
    name.len() <= 32
        && name.starts_with(|c: char| c.is_ascii_lowercase())
        && name.chars().all(|c| c.is_ascii_lowercase() || c.is_ascii_digit() || c == '-' || c == '_')
}

/// One run of an agent. Numbers count up within a project.
pub type RunId = u64;

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct Event {
    /// Counts up within a project, so a client can ask for "everything after this one".
    pub seq: u64,
    /// Milliseconds since 1970.
    pub time: u64,
    pub run: RunId,
    pub agent: String,
    #[serde(flatten)]
    pub what: What,
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(tag = "type", rename_all = "snake_case")]
pub enum What {
    /// What the owner asked. The first one starts a run; later ones arrive while it works.
    Asked {
        text: String,
    },
    /// A piece of the agent's answer.
    Text {
        text: String,
    },
    /// A piece of its thinking. Shown live and never stored.
    Thinking {
        text: String,
    },
    ToolStarted {
        call: String,
        name: String,
        detail: String,
    },
    ToolOutput {
        call: String,
        text: String,
    },
    ToolEnded {
        call: String,
        ok: bool,
    },
    /// One answer from the model is complete.
    Usage {
        prompt: u64,
        completion: u64,
        millis: u64,
    },
    /// Something the owner should know that isn't from the agent, such as a retry.
    Note {
        text: String,
    },
    Ended {
        state: EndState,
        text: String,
    },
}

impl What {
    pub fn is_stored(&self) -> bool {
        !matches!(self, What::Thinking { .. })
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum EndState {
    Done,
    /// It needs an answer from the owner.
    Blocked,
    Stopped,
    Error,
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct Project {
    pub name: String,
    pub folder: String,
}

/// One agent on the board.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct Card {
    pub name: String,
    #[serde(flatten)]
    pub kind: CardKind,
}

/// What a card runs on. Only [`CardKind::ModelServer`] holds anything that could ever be shared with other people:
/// agents on a subscription get kinds of their own, with nothing to share in them.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(tag = "kind", rename_all = "snake_case")]
pub enum CardKind {
    /// A model on the owner's own hardware. Its commands always run in the sandbox.
    ModelServer(ModelServer),
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct ModelServer {
    /// Ends in `/v1`.
    pub url: String,
    pub model: String,
    /// Tokens the server loaded the model with.
    pub context: u64,
    #[serde(default)]
    pub vision: bool,
    #[serde(default = "default_max_tokens")]
    pub max_tokens: u64,
}

fn default_max_tokens() -> u64 {
    8000
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(tag = "do", rename_all = "snake_case")]
pub enum Request {
    Status,
    Projects,
    AddProject {
        project: Project,
    },
    Cards,
    AddCard {
        card: Card,
    },
    /// Send a message to a card. Answers `Started`, then the run's events if `follow`.
    Send {
        project: String,
        card: String,
        text: String,
        #[serde(default)]
        fresh: bool,
        #[serde(default)]
        follow: bool,
    },
    /// Events after `after`, stored ones first, then live; without it only new ones. Ends with the run if one is named.
    Watch {
        project: String,
        #[serde(default)]
        run: Option<RunId>,
        #[serde(default)]
        after: Option<u64>,
    },
    Stop {
        project: String,
    },
    Shutdown,
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(tag = "is", rename_all = "snake_case")]
pub enum Reply {
    Ok,
    Error {
        message: String,
    },
    Status {
        protocol: u32,
        version: String,
        running: Vec<Running>,
    },
    Projects {
        projects: Vec<Project>,
    },
    Cards {
        cards: Vec<Card>,
    },
    /// `joined` means the card was already working, and gets the message at its next move.
    Started {
        run: RunId,
        joined: bool,
    },
    Event {
        event: Event,
    },
    /// Nothing happened for a while; the connection is fine.
    Alive,
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct Running {
    pub project: String,
    pub agent: String,
    pub run: RunId,
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn names_are_safe_file_names() {
        for good in ["a", "qwen", "my-app_2"] {
            assert!(valid_name(good), "{good}");
        }
        for bad in ["", "A", "2x", "-x", "a/b", "..", "a.b", "a b", "é", &"a".repeat(33)] {
            assert!(!valid_name(bad), "{bad}");
        }
    }

    #[test]
    fn events_survive_a_round_trip_on_one_line() {
        let all = [
            What::Asked { text: "two\nlines".into() },
            What::ToolStarted { call: "c1".into(), name: "run_shell".into(), detail: "ls".into() },
            What::Usage { prompt: 1, completion: 2, millis: 3 },
            What::Ended { state: EndState::Blocked, text: "which color?".into() },
        ];
        for what in all {
            let event = Event { seq: 1, time: 2, run: 3, agent: "qwen".into(), what };
            let line = json::to_string(&event).unwrap();
            assert!(!line.contains('\n'));
            assert_eq!(json::from_str::<Event>(&line).unwrap(), event);
        }
    }

    #[test]
    fn cards_are_readable_json() {
        let text = r#"{"name":"qwen","kind":"model_server","url":"http://127.0.0.1:8001/v1","model":"q","context":131072}"#;
        let card: Card = json::from_str(text).unwrap();
        let CardKind::ModelServer(server) = &card.kind;
        assert_eq!((server.max_tokens, server.vision), (8000, false));
        assert_eq!(json::from_str::<Card>(&json::to_string(&card).unwrap()).unwrap(), card);
    }
}
