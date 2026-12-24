use bobs_proto::{json, serde};
use serde::{Deserialize, Serialize};

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(crate = "bobs_proto::serde", rename_all = "lowercase")]
pub enum Role {
    System,
    User,
    Assistant,
    Tool,
}

/// One message of a conversation, in the OpenAI format.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(crate = "bobs_proto::serde")]
pub struct Message {
    pub role: Role,
    pub content: Content,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub tool_calls: Vec<ToolCall>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub tool_call_id: Option<String>,
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(crate = "bobs_proto::serde", untagged)]
pub enum Content {
    Text(String),
    /// Text and images.
    Parts(Vec<json::Value>),
}

#[derive(Clone, Debug, Default, PartialEq, Eq, Serialize, Deserialize)]
#[serde(crate = "bobs_proto::serde")]
pub struct ToolCall {
    pub id: String,
    #[serde(rename = "type")]
    pub kind: String,
    pub function: Function,
}

#[derive(Clone, Debug, Default, PartialEq, Eq, Serialize, Deserialize)]
#[serde(crate = "bobs_proto::serde")]
pub struct Function {
    pub name: String,
    /// JSON, as text. Written by the model, so it can be anything.
    pub arguments: String,
}

impl Message {
    fn new(role: Role, text: impl Into<String>) -> Self {
        Message { role, content: Content::Text(text.into()), tool_calls: Vec::new(), tool_call_id: None }
    }

    pub fn system(text: impl Into<String>) -> Self {
        Self::new(Role::System, text)
    }

    pub fn user(text: impl Into<String>) -> Self {
        Self::new(Role::User, text)
    }

    pub fn assistant(text: impl Into<String>, calls: Vec<ToolCall>) -> Self {
        Message { tool_calls: calls, ..Self::new(Role::Assistant, text) }
    }

    pub fn tool(call: &str, output: impl Into<String>) -> Self {
        Message { tool_call_id: Some(call.to_string()), ..Self::new(Role::Tool, output) }
    }

    /// An image for the model to look at. `data` is a `data:image/...` address.
    pub fn image(text: &str, data: &str) -> Self {
        let parts = vec![json::json!({"type": "text", "text": text}), json::json!({"type": "image_url", "image_url": {"url": data}})];
        Message { content: Content::Parts(parts), ..Self::new(Role::User, "") }
    }

    /// The text, or "" for a message with images.
    pub fn text(&self) -> &str {
        match &self.content {
            Content::Text(text) => text,
            Content::Parts(_) => "",
        }
    }
}
