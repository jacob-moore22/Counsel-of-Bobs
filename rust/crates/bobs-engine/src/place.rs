use crate::jobs::{Jobs, Part};
use crate::signal::Signal;
use bobs_proto::{EVERYONE, EndState, Event, JobId, Project, ProjectState, RunId, Running, Stop, What};
use bobs_store::{EventLog, Paths};
use std::collections::{BTreeMap, BTreeSet, VecDeque};
use std::io;
use std::sync::mpsc::{Receiver, SyncSender, sync_channel};
use std::sync::{Arc, Mutex, MutexGuard, PoisonError};

/// How far a watcher may fall behind before it's let go. It can ask again from the last event it got.
const BEHIND: usize = 10_000;
/// Messages of the Everyone chat that are kept at hand for the agents.
const REMEMBER: usize = 40;

/// A project that's open.
pub struct Place {
    open: Mutex<Open>,
}

pub struct Open {
    pub project: Project,
    pub log: EventLog,
    pub running: Vec<Active>,
    pub known: Known,
    pub jobs: Jobs,
    watchers: Vec<Watcher>,
    signal: Arc<Signal>,
}

pub struct Active {
    pub run: RunId,
    pub card: String,
    pub everyone: bool,
    /// Set if it works for a job. Then it belongs to no chat.
    pub part: Option<Part>,
    pub changes: bool,
    pub stop: Stop,
    /// Messages it hasn't seen yet.
    pub inbox: Vec<String>,
}

/// A message in the Everyone chat.
pub struct Said {
    pub seq: u64,
    pub who: String,
    pub text: String,
}

/// Where the chats stand, worked out from the events.
#[derive(Default)]
pub struct Known {
    said: VecDeque<Said>,
    /// The last event a card saw, for its own chat and for the Everyone chat.
    seen: BTreeMap<(String, bool), u64>,
    blocked: BTreeSet<(String, bool)>,
    last: u64,
}

struct Watcher {
    /// Empty is every run.
    runs: Vec<RunId>,
    to: SyncSender<Event>,
}

/// First read what's stored after `after` up to `last`, then take what's `live`. Nothing is missed or doubled.
pub struct Watching {
    /// Empty for everything in the project.
    pub runs: Vec<RunId>,
    pub after: u64,
    pub last: u64,
    /// Closed when the watcher fell too far behind.
    pub live: Receiver<Event>,
}

impl Known {
    fn note(&mut self, event: &Event) {
        self.last = event.time;
        if event.job.is_some() {
            return;
        }
        let key = (event.agent.clone(), event.everyone);
        match &event.what {
            // The team's own talk is in the lead's memory already, and isn't the owner's word.
            What::Asked { by: Some(_), .. } => {
                self.blocked.remove(&key);
            }
            What::Asked { text, repeat, by: None } => {
                self.seen.insert(key.clone(), event.seq);
                self.blocked.remove(&key);
                if event.everyone && !repeat {
                    self.say(event.seq, "your owner", text);
                }
            }
            What::Ended { state, text } => {
                if *state == EndState::Blocked {
                    self.blocked.insert(key);
                }
                if event.everyone && matches!(state, EndState::Done | EndState::Blocked) && text.trim() != "PASS" {
                    self.say(event.seq, &event.agent, text);
                }
            }
            What::Cleared if event.agent == EVERYONE => {
                self.said.clear();
                self.blocked.retain(|(_, everyone)| !everyone);
            }
            What::Cleared => {
                self.seen.remove(&key);
                self.blocked.remove(&key);
            }
            _ => {}
        }
    }

    fn say(&mut self, seq: u64, who: &str, text: &str) {
        self.said.push_back(Said { seq, who: who.into(), text: text.into() });
        if self.said.len() > REMEMBER {
            self.said.pop_front();
        }
    }

    /// What was said in the Everyone chat since the card last looked. In that chat itself, it knows its own words.
    pub fn news(&self, card: &str, everyone: bool) -> Vec<&Said> {
        let seen = self.seen.get(&(card.to_string(), everyone)).copied().unwrap_or(0);
        self.said.iter().filter(|s| s.seq > seen && !(everyone && s.who == card)).collect()
    }
}

/// What the processes of a run carry.
pub fn mark(paths: &Paths, project: &str, run: RunId) -> String {
    format!("{}#{run}", paths.project(project).display())
}

impl Place {
    pub fn open(project: Project, paths: &Paths, signal: Arc<Signal>) -> io::Result<Self> {
        let mut known = Known::default();
        let mut log = EventLog::open(&paths.events(&project.name), |event| known.note(event))?;
        let unfinished = log.unfinished()?;
        bobs_agents::end_leftovers(&unfinished.iter().map(|e| mark(paths, &project.name, e.run)).collect::<Vec<_>>());
        for Event { run, agent, everyone, job, .. } in unfinished {
            let text = "bobs was closed while this was running".into();
            known.note(&log.add_for(run, &agent, everyone, job, What::Ended { state: EndState::Error, text })?);
        }
        let jobs = Jobs::open(paths.jobs(&project.name))?;
        Ok(Place { open: Mutex::new(Open { jobs, project, log, running: Vec::new(), known, watchers: Vec::new(), signal }) })
    }

    pub fn lock(&self) -> MutexGuard<'_, Open> {
        self.open.lock().unwrap_or_else(PoisonError::into_inner)
    }
}

impl Open {
    pub fn state(&self) -> ProjectState {
        let running = self.running.iter().map(|a| Running {
            project: self.project.name.clone(),
            agent: a.card.clone(),
            run: a.run,
            everyone: a.everyone,
            job: a.part.as_ref().map(|p| p.job),
            changes: a.changes,
        });
        let blocked = self.known.blocked.iter().map(|(card, everyone)| if *everyone { EVERYONE } else { card }.to_string());
        let blocked: BTreeSet<_> = blocked.collect();
        ProjectState {
            project: self.project.clone(),
            running: running.collect(),
            blocked: blocked.into_iter().collect(),
            jobs: self.jobs.list(),
            last: self.known.last,
        }
    }

    pub fn active(&mut self, run: RunId) -> Option<&mut Active> {
        self.running.iter_mut().find(|a| a.run == run)
    }

    pub fn busy(&mut self, card: &str, everyone: bool) -> Option<&mut Active> {
        self.running.iter_mut().find(|a| a.card == card && a.everyone == everyone && a.part.is_none())
    }

    /// Store an event and pass it on.
    pub fn add(&mut self, run: RunId, agent: &str, everyone: bool, what: What) -> io::Result<()> {
        let job = self.running.iter().find(|a| a.run == run).and_then(|a| a.part.as_ref()).map(|p| p.job);
        self.put(run, agent, everyone, job, what)
    }

    fn put(&mut self, run: RunId, agent: &str, everyone: bool, job: Option<JobId>, what: What) -> io::Result<()> {
        let event = self.log.add_for(run, agent, everyone, job, what)?;
        self.known.note(&event);
        self.watchers.retain(|w| !w.wants(run) || w.to.try_send(event.clone()).is_ok());
        Ok(())
    }

    pub fn end(&mut self, run: RunId, state: EndState, text: &str) {
        let Some(at) = self.running.iter().position(|a| a.run == run) else { return };
        let active = self.running.remove(at);
        let job = active.part.as_ref().map(|p| p.job);
        if let Err(e) = self.put(run, &active.card, active.everyone, job, What::Ended { state, text: text.into() }) {
            eprintln!("couldn't store the end of run {run}: {e}");
        }
        if let Some(part) = &active.part {
            self.jobs.ended(part, &active.card, state, text);
        }
        // Whoever only watched this has everything there will ever be.
        let running = &self.running;
        self.watchers.retain(|w| w.runs.is_empty() || w.runs.iter().any(|r| running.iter().any(|a| a.run == *r)));
        self.signal.raise();
    }

    /// Watch some runs, or everything if `runs` is empty.
    pub fn watch(&mut self, runs: Vec<RunId>, after: u64) -> Watching {
        let (to, live) = sync_channel(BEHIND);
        if runs.is_empty() || self.running.iter().any(|a| runs.contains(&a.run)) {
            self.watchers.push(Watcher { runs: runs.clone(), to });
        }
        Watching { runs, after, last: self.log.last_seq(), live }
    }
}

impl Watcher {
    fn wants(&self, run: RunId) -> bool {
        self.runs.is_empty() || self.runs.contains(&run)
    }
}
