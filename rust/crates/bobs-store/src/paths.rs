use std::env;
use std::path::{Path, PathBuf};

/// Where everything personal lives. None of it is in a project or in this program's source.
#[derive(Clone, Debug)]
pub struct Paths {
    pub config: PathBuf,
    pub data: PathBuf,
    pub run: PathBuf,
}

impl Paths {
    /// `BOBS_HOME` puts everything in one folder, which is how the tests stay apart from the real thing.
    pub fn from_env() -> Result<Self, String> {
        let var = |name| env::var_os(name).map(PathBuf::from).filter(|p| p.is_absolute());
        if let Some(home) = var("BOBS_HOME") {
            return Ok(Self::under(&home));
        }
        let home = var("HOME").ok_or("HOME isn't set")?;
        let data = var("XDG_DATA_HOME").unwrap_or_else(|| home.join(".local/share")).join("bobs");
        Ok(Paths { config: var("XDG_CONFIG_HOME").unwrap_or_else(|| home.join(".config")).join("bobs"), run: data.join("run"), data })
    }

    pub fn under(home: &Path) -> Self {
        Paths { config: home.join("config"), data: home.join("data"), run: home.join("run") }
    }

    pub fn cards(&self) -> PathBuf {
        self.config.join("cards.json")
    }

    pub fn projects(&self) -> PathBuf {
        self.config.join("projects.json")
    }

    pub fn socket(&self) -> PathBuf {
        self.run.join("daemon.sock")
    }

    pub fn lock(&self) -> PathBuf {
        self.run.join("daemon.lock")
    }

    pub fn project(&self, name: &str) -> PathBuf {
        self.data.join("projects").join(name)
    }

    /// What the daemon had to say.
    pub fn daemon_log(&self) -> PathBuf {
        self.data.join("daemon.log")
    }

    pub fn events(&self, project: &str) -> PathBuf {
        self.project(project).join("events.jsonl")
    }

    /// What a card remembers of a chat: its own one, or the one with everyone.
    pub fn conversation(&self, project: &str, card: &str, everyone: bool) -> PathBuf {
        self.project(project).join(if everyone { "conversations/everyone" } else { "conversations" }).join(format!("{card}.json"))
    }

    /// A card's private home folder inside the sandbox.
    pub fn sandbox_home(&self, project: &str, card: &str, everyone: bool) -> PathBuf {
        self.project(project).join(if everyone { "homes/everyone" } else { "homes" }).join(card)
    }
}
