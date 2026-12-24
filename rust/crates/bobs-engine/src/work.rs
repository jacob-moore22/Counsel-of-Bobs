use crate::place::Place;
use bobs_agents::{End, Host, NativeLoop, Settings};
use bobs_models::{Message, OpenAiServer};
use bobs_proto::{Card, CardKind, EndState, RunId, Stop, What};
use bobs_sandbox::{Rules, Sandbox};
use bobs_store::{Paths, read_json, write_json};
use std::panic::{AssertUnwindSafe, catch_unwind};
use std::path::{Path, PathBuf};
use std::sync::Arc;

/// One run, from the first message to its end.
pub struct Job {
    pub place: Arc<Place>,
    pub card: Card,
    pub run: RunId,
    pub ask: String,
    pub fresh: bool,
    pub stop: Stop,
    pub paths: Paths,
}

impl Job {
    pub fn run(mut self) {
        loop {
            // Whatever goes wrong, the run must end, or the project would stay busy for ever.
            let end = catch_unwind(AssertUnwindSafe(|| self.once()))
                .unwrap_or_else(|_| Err("a mistake in bobs itself; the details are in daemon.log".into()))
                .unwrap_or_else(|why| End { state: EndState::Error, text: why });
            let mut open = self.place.lock();
            // Looking and ending happen under one lock, so a message that just came in is either seen here or refused.
            let waiting = open.running.as_mut().map(|a| std::mem::take(&mut a.inbox)).unwrap_or_default();
            if waiting.is_empty() {
                return open.end(end.state, &end.text);
            }
            if self.stop.is_stopped() || end.state == EndState::Error {
                let note = What::Note { text: "It ended before it read your last message.".into() };
                let _ = open.add(self.run, &self.card.name, note);
                return open.end(end.state, &end.text);
            }
            self.ask = waiting.join("\n\n");
            self.fresh = false;
        }
    }

    fn once(&self) -> Result<End, String> {
        let CardKind::ModelServer(server) = &self.card.kind;
        let (project, card) = (&self.place.project, &self.card.name);
        let host = Recorder { job: self, conversation: self.paths.conversation(&project.name, card) };
        let conversation: Vec<Message> =
            if self.fresh { Vec::new() } else { read_json(&host.conversation).map_err(|e| e.to_string())?.unwrap_or_default() };
        let model = OpenAiServer::new(server).map_err(|e| e.to_string())?;
        let private = self.paths.sandbox_home(&project.name, card);
        let sandbox =
            Sandbox::new(Path::new(&project.folder), &private, Rules::default()).map_err(|e| format!("the sandbox can't start: {e}"))?;
        let settings = Settings { context: server.context, max_tokens: server.max_tokens, vision: server.vision, ..Settings::default() };
        let agent = NativeLoop { name: card, model: &model, sandbox: &sandbox, settings };
        let end = agent.run(conversation, &self.ask, &host, &self.stop);
        match sandbox.new_git_folders() {
            Ok(new) => new.iter().for_each(|p| {
                let text = format!("It made a new git repo, {}. Look at its hooks and config before you use git there.", p.display());
                host.event(What::Note { text });
            }),
            Err(e) => host.event(What::Note { text: format!("Couldn't check for new git repos: {e}") }),
        }
        Ok(end)
    }
}

struct Recorder<'a> {
    job: &'a Job,
    conversation: PathBuf,
}

impl Recorder<'_> {
    /// An agent whose work can't be recorded shouldn't be working.
    fn give_up(&self, what: &str, why: &std::io::Error) {
        eprintln!("run {} of {} stopped: couldn't store {what}: {why}", self.job.run, self.job.place.project.name);
        self.job.stop.stop();
    }
}

impl Host for Recorder<'_> {
    fn event(&self, what: What) {
        let added = self.job.place.lock().add(self.job.run, &self.job.card.name, what);
        if let Err(e) = added {
            self.give_up("an event", &e);
        }
    }

    fn messages(&self) -> Vec<String> {
        self.job.place.lock().running.as_mut().map(|a| std::mem::take(&mut a.inbox)).unwrap_or_default()
    }

    fn save(&self, conversation: &[Message]) {
        if let Err(e) = write_json(&self.conversation, &conversation) {
            self.give_up("the conversation", &e);
        }
    }
}
