use crate::board::Member;
use crate::hand;
use crate::place::Place;
use bobs_agents::{Claude, Codex, End, Host, NativeLoop, Settings, Turn};
use bobs_models::{Message, OpenAiServer};
use bobs_proto::{Card, CardKind, EndState, ModelServer, Project, RunId, Stop, What};
use bobs_sandbox::{Rules, Sandbox};
use bobs_store::{Paths, read_json, write_json};
use std::collections::BTreeSet;
use std::panic::{AssertUnwindSafe, catch_unwind};
use std::path::{Path, PathBuf};
use std::sync::{Arc, Mutex};
use std::time::Duration;

const TIME: Duration = Duration::from_secs(120 * 60);
/// How often the lead can hand out work before it has to finish.
const ROUNDS: u32 = 10;
const MISTAKE: &str = "a mistake in bobs itself; the details are in daemon.log";

/// One run, from the first message to its end.
pub struct Job {
    pub place: Arc<Place>,
    pub project: Project,
    pub card: Card,
    pub run: RunId,
    pub everyone: bool,
    pub turn: Turn,
    pub fresh: bool,
    pub stop: Stop,
    pub paths: Paths,
    /// Who it can hand work to. Only the lead has any.
    pub helpers: Vec<Member>,
    /// Who has changed things for the lead in this run, so someone else reviews it if possible.
    pub worked: Mutex<BTreeSet<String>>,
}

impl Job {
    pub fn run(mut self) {
        let mut rounds = 0;
        loop {
            // Whatever goes wrong, the run must end, or the project would stay busy for ever.
            let mut end = catch_unwind(AssertUnwindSafe(|| self.once()))
                .unwrap_or_else(|_| Err(MISTAKE.into()))
                .unwrap_or_else(|why| End { state: EndState::Error, text: why });
            let hands = if self.helpers.is_empty() || end.state != EndState::Done { Vec::new() } else { hand::read(&end.text) };
            if !hands.is_empty() && !self.stop.is_stopped() {
                rounds += 1;
                if rounds > ROUNDS {
                    end = End { state: EndState::Error, text: format!("it handed out work {ROUNDS} times without finishing") };
                } else if let Ok(reports) = catch_unwind(AssertUnwindSafe(|| self.hand_out(hands))) {
                    if self.stop.is_stopped() {
                        end = End { state: EndState::Stopped, text: "stopped".into() };
                    } else {
                        self.turn.ask = reports;
                        for text in self.messages() {
                            self.turn.ask += &format!("\n\nMeanwhile, your owner wrote:\n\n{text}");
                        }
                        self.fresh = false;
                        continue;
                    }
                } else {
                    end = End { state: EndState::Error, text: MISTAKE.into() };
                }
            }
            let mut open = self.place.lock();
            // Looking and ending happen under one lock, so a message that just came in is either seen here or refused.
            let waiting = open.active(self.run).map(|a| std::mem::take(&mut a.inbox)).unwrap_or_default();
            if waiting.is_empty() {
                return open.end(self.run, end.state, &end.text);
            }
            if self.stop.is_stopped() || end.state == EndState::Error {
                let note = What::Note { text: "It ended before it read your last message.".into() };
                let _ = open.add(self.run, &self.card.name, self.everyone, note);
                return open.end(self.run, end.state, &end.text);
            }
            self.turn.ask = waiting.join("\n\n");
            self.fresh = false;
        }
    }

    fn once(&self) -> Result<End, String> {
        let file = self.paths.conversation(&self.project.name, &self.card.name, self.everyone);
        let host = Recorder { job: self, file };
        let folder = Path::new(&self.project.folder);
        if !folder.is_dir() {
            return Err(format!("the project's folder {} isn't there", folder.display()));
        }
        let session = || if self.fresh { None } else { read_json::<String>(&host.file).ok().flatten() };
        Ok(match &self.card.kind {
            CardKind::ModelServer(server) => return self.native(server, &host, folder),
            CardKind::ClaudeCode(settings) => {
                Claude { settings, project: folder, time: TIME }.run(&self.turn, session().as_deref(), &host, &self.stop)
            }
            CardKind::Codex(settings) => {
                Codex { settings, project: folder, time: TIME }.run(&self.turn, session().as_deref(), &host, &self.stop)
            }
        })
    }

    fn native(&self, server: &ModelServer, host: &Recorder, folder: &Path) -> Result<End, String> {
        let conversation: Vec<Message> =
            if self.fresh { Vec::new() } else { read_json(&host.file).map_err(|e| e.to_string())?.unwrap_or_default() };
        let model = OpenAiServer::new(server).map_err(|e| e.to_string())?;
        let private = self.paths.sandbox_home(&self.project.name, &self.card.name, self.everyone);
        let rules = Rules { frozen: !self.turn.changes, ..Rules::default() };
        let sandbox = Sandbox::new(folder, &private, rules).map_err(|e| format!("the sandbox can't start: {e}"))?;
        let settings = Settings {
            context: server.context,
            max_tokens: server.max_tokens,
            vision: server.vision,
            run_time: TIME,
            ..Settings::default()
        };
        let end = NativeLoop { model: &model, sandbox: &sandbox, settings }.run(&self.turn, conversation, host, &self.stop);
        if self.turn.changes {
            match sandbox.new_git_folders() {
                Ok(new) => new.iter().for_each(|p| {
                    let text = format!("It made a new git repo, {}. Look at its hooks and config before you use git there.", p.display());
                    host.event(What::Note { text });
                }),
                Err(e) => host.event(What::Note { text: format!("Couldn't check for new git repos: {e}") }),
            }
        }
        Ok(end)
    }
}

impl Job {
    /// An agent whose work can't be recorded shouldn't be working.
    fn give_up(&self, what: &str, why: &std::io::Error) {
        eprintln!("run {} of {} stopped: couldn't store {what}: {why}", self.run, self.project.name);
        self.stop.stop();
    }

    pub fn event(&self, what: What) {
        let added = self.place.lock().add(self.run, &self.card.name, self.everyone, what);
        if let Err(e) = added {
            self.give_up("an event", &e);
        }
    }

    fn messages(&self) -> Vec<String> {
        self.place.lock().active(self.run).map(|a| std::mem::take(&mut a.inbox)).unwrap_or_default()
    }
}

struct Recorder<'a> {
    job: &'a Job,
    /// Where the agent's memory of this chat is kept.
    file: PathBuf,
}

impl Host for Recorder<'_> {
    fn event(&self, what: What) {
        self.job.event(what);
    }

    fn messages(&self) -> Vec<String> {
        self.job.messages()
    }

    fn save(&self, conversation: &[Message]) {
        if let Err(e) = write_json(&self.file, &conversation) {
            self.job.give_up("the conversation", &e);
        }
    }

    fn session(&self, id: &str) {
        if let Err(e) = write_json(&self.file, &id) {
            self.job.give_up("the session", &e);
        }
    }
}
