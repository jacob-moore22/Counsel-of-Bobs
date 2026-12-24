use bobs_proto::{EndState, Event, Project, RunId, Running, Stop, What};
use bobs_store::{EventLog, Paths};
use std::io;
use std::sync::mpsc::{Receiver, SyncSender, sync_channel};
use std::sync::{Mutex, MutexGuard, PoisonError};

/// How far a watcher may fall behind before it's let go. It can ask again from the last event it got.
const BEHIND: usize = 10_000;

/// A project that's open.
pub struct Place {
    pub project: Project,
    open: Mutex<Open>,
}

pub struct Open {
    pub log: EventLog,
    pub running: Option<Active>,
    watchers: Vec<Watcher>,
}

pub struct Active {
    pub run: RunId,
    pub card: String,
    pub stop: Stop,
    /// Messages it hasn't seen yet.
    pub inbox: Vec<String>,
}

struct Watcher {
    run: Option<RunId>,
    to: SyncSender<Event>,
}

/// First read what's stored after `after` up to `last`, then take what's `live`. Nothing is missed or doubled.
pub struct Watching {
    pub run: Option<RunId>,
    pub after: u64,
    pub last: u64,
    /// Closed when the watcher fell too far behind.
    pub live: Receiver<Event>,
    /// Whether anything can still come.
    pub going: bool,
}

impl Place {
    pub fn open(project: Project, paths: &Paths) -> io::Result<Self> {
        let mut log = EventLog::open(&paths.events(&project.name))?;
        for (run, agent) in log.unfinished()? {
            log.add(run, &agent, What::Ended { state: EndState::Error, text: "bobs was closed while this was running".into() })?;
        }
        Ok(Place { project, open: Mutex::new(Open { log, running: None, watchers: Vec::new() }) })
    }

    pub fn lock(&self) -> MutexGuard<'_, Open> {
        self.open.lock().unwrap_or_else(PoisonError::into_inner)
    }

    pub fn running(&self) -> Option<Running> {
        let open = self.lock();
        open.running.as_ref().map(|a| Running { project: self.project.name.clone(), agent: a.card.clone(), run: a.run })
    }
}

impl Open {
    /// Store an event and pass it on.
    pub fn add(&mut self, run: RunId, agent: &str, what: What) -> io::Result<()> {
        let event = self.log.add(run, agent, what)?;
        self.watchers.retain(|w| w.run.is_some_and(|r| r != run) || w.to.try_send(event.clone()).is_ok());
        Ok(())
    }

    pub fn end(&mut self, state: EndState, text: &str) {
        if let Some(active) = self.running.take() {
            if let Err(e) = self.add(active.run, &active.card, What::Ended { state, text: text.into() }) {
                eprintln!("couldn't store the end of run {}: {e}", active.run);
            }
            // Watchers of this run have everything they'll ever get.
            self.watchers.retain(|w| w.run != Some(active.run));
        }
    }

    pub fn watch(&mut self, run: Option<RunId>, after: Option<u64>) -> Watching {
        let (to, live) = sync_channel(BEHIND);
        let going = run.is_none() || self.running.as_ref().map(|a| a.run) == run;
        if going {
            self.watchers.push(Watcher { run, to });
        }
        let last = self.log.last_seq();
        Watching { run, after: after.unwrap_or(last), last, live, going }
    }
}
