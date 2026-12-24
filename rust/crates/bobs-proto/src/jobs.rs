use crate::{Role, RunId};
use serde::{Deserialize, Serialize};

pub type JobId = u64;

/// Work that goes through steps: a plan, the work itself, a review and a report.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct Job {
    pub id: JobId,
    pub title: String,
    /// What the owner asked for.
    pub asked: String,
    pub state: JobState,
    /// What the owner should know: a question, or why it stopped.
    #[serde(default)]
    pub note: String,
    /// Milliseconds since 1970.
    pub created: u64,
    /// 0 while it isn't done.
    #[serde(default)]
    pub ended: u64,
    pub steps: Vec<Step>,
    /// What the owner answered to questions.
    #[serde(default)]
    pub answers: Vec<String>,
    /// How often bobs was cut off since the last step was done.
    #[serde(default)]
    pub restarts: u32,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum JobState {
    Planning,
    Working,
    /// Nothing more happens to a step until the owner answers or resumes.
    NeedsYou,
    Stopped,
    Done,
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct Step {
    pub id: String,
    pub kind: StepKind,
    pub title: String,
    pub role: Role,
    pub task: String,
    /// The steps that have to be done first.
    pub needs: Vec<String>,
    pub state: StepState,
    /// Who does it, or did.
    #[serde(default)]
    pub card: Option<String>,
    /// Who tried and failed.
    #[serde(default)]
    pub failed: Vec<String>,
    #[serde(default)]
    pub runs: Vec<RunId>,
    /// Its answer, or its question, or what went wrong.
    #[serde(default)]
    pub report: String,
    /// What to tell the agent on top of the task the next time it starts.
    #[serde(default)]
    pub say: String,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum StepKind {
    Plan,
    Work,
    Review,
    Finish,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum StepState {
    Todo,
    Running,
    /// It asked the owner something.
    Waiting,
    Failed,
    Done,
}

impl Job {
    pub fn step(&self, id: &str) -> Option<&Step> {
        self.steps.iter().find(|s| s.id == id)
    }

    /// Something is going on, or will be without the owner doing anything.
    pub fn is_active(&self) -> bool {
        matches!(self.state, JobState::Planning | JobState::Working)
    }

    /// The owner has to do something. A job that the owner stopped can wait.
    pub fn needs_you(&self) -> bool {
        self.state == JobState::NeedsYou || self.state == JobState::Stopped && !self.note.is_empty()
    }

    /// Without the long texts, for a list.
    #[must_use]
    pub fn short(&self) -> Self {
        let step = |s: &Step| Step { task: String::new(), report: String::new(), say: String::new(), ..s.clone() };
        Job { steps: self.steps.iter().map(step).collect(), answers: Vec::new(), ..self.clone() }
    }
}
