use crate::place::{Active, Place, Watching};
use crate::work;
use bobs_models::OpenAiServer;
use bobs_proto::{Card, CardKind, EndState, Project, RunId, Running, Stop, What, valid_name};
use bobs_store::{Paths, make_dir, read_json, write_json};
use std::collections::BTreeMap;
use std::io;
use std::path::Path;
use std::sync::{Arc, Mutex, MutexGuard, PoisonError};
use std::thread;
use std::time::{Duration, Instant};

pub struct Board {
    paths: Paths,
    state: Mutex<State>,
}

struct State {
    cards: Vec<Card>,
    projects: BTreeMap<String, Arc<Place>>,
    closing: bool,
}

pub struct Started {
    pub run: RunId,
    /// The card was already working and gets the message at its next move.
    pub joined: bool,
    pub watching: Option<Watching>,
}

impl Board {
    pub fn open(paths: Paths) -> io::Result<Self> {
        for dir in [&paths.config, &paths.data, &paths.run] {
            make_dir(dir)?;
        }
        let cards = read_json(&paths.cards())?.unwrap_or_default();
        let mut projects = BTreeMap::new();
        for project in read_json::<Vec<Project>>(&paths.projects())?.unwrap_or_default() {
            if !valid_name(&project.name) {
                return Err(io::Error::other(format!("{} has a project with a bad name", paths.projects().display())));
            }
            projects.insert(project.name.clone(), Arc::new(Place::open(project, &paths)?));
        }
        Ok(Board { paths, state: Mutex::new(State { cards, projects, closing: false }) })
    }

    fn state(&self) -> MutexGuard<'_, State> {
        self.state.lock().unwrap_or_else(PoisonError::into_inner)
    }

    fn place(&self, project: &str) -> Result<Arc<Place>, String> {
        self.state().projects.get(project).cloned().ok_or_else(|| format!("there's no project called {project}"))
    }

    pub fn projects(&self) -> Vec<Project> {
        self.state().projects.values().map(|p| p.project.clone()).collect()
    }

    pub fn cards(&self) -> Vec<Card> {
        self.state().cards.clone()
    }

    pub fn running(&self) -> Vec<Running> {
        self.state().projects.values().filter_map(|p| p.running()).collect()
    }

    pub fn add_project(&self, mut project: Project) -> Result<(), String> {
        check_name(&project.name)?;
        let folder = Path::new(&project.folder);
        if !folder.is_absolute() {
            return Err("the project's folder must be a full path".into());
        }
        let folder = folder.canonicalize().map_err(|e| format!("{}: {e}", project.folder))?;
        if !folder.is_dir() {
            return Err(format!("{} isn't a folder", folder.display()));
        }
        // Agents can change everything in a project, so it must not hold our own files or your whole home folder.
        let ours = [&self.paths.config, &self.paths.data, &self.paths.run].into_iter().filter_map(|p| p.canonicalize().ok());
        for p in ours {
            if overlap(&p, &folder) {
                return Err(format!("{} holds this program's own files, so it can't be a project", folder.display()));
            }
        }
        if std::env::home_dir().and_then(|h| h.canonicalize().ok()).is_some_and(|h| h.starts_with(&folder)) {
            return Err("your whole home folder can't be a project; choose a folder inside it".into());
        }
        project.folder = folder.to_str().ok_or("the folder's name isn't valid text")?.to_string();

        let mut state = self.state();
        if state.projects.contains_key(&project.name) {
            return Err(format!("there's already a project called {}", project.name));
        }
        if let Some(other) = state.projects.values().find(|p| overlap(Path::new(&p.project.folder), &folder)) {
            return Err(format!("that folder overlaps with the project {}", other.project.name));
        }
        let place = Place::open(project.clone(), &self.paths).map_err(|e| e.to_string())?;
        let all: Vec<_> = state.projects.values().map(|p| &p.project).chain([&project]).collect();
        write_json(&self.paths.projects(), &all).map_err(|e| e.to_string())?;
        state.projects.insert(project.name, Arc::new(place));
        Ok(())
    }

    pub fn add_card(&self, card: Card) -> Result<(), String> {
        check_name(&card.name)?;
        let CardKind::ModelServer(server) = &card.kind;
        OpenAiServer::new(server).map_err(|e| e.to_string())?;
        if server.max_tokens == 0 || server.max_tokens > server.context / 2 {
            return Err("max_tokens must be above 0 and at most half of the context".into());
        }
        let mut state = self.state();
        if state.cards.iter().any(|c| c.name == card.name) {
            return Err(format!("there's already a card called {}", card.name));
        }
        let all: Vec<_> = state.cards.iter().chain([&card]).collect();
        write_json(&self.paths.cards(), &all).map_err(|e| e.to_string())?;
        state.cards.push(card);
        Ok(())
    }

    /// Give a card something to do. If it's already working in this project, it gets the message at its next move.
    pub fn send(&self, project: &str, card: &str, text: &str, fresh: bool, follow: bool) -> Result<Started, String> {
        if text.trim().is_empty() {
            return Err("the message is empty".into());
        }
        // Held to the end, so nothing can start after `close` has looked.
        let state = self.state();
        if state.closing {
            return Err("it's shutting down".into());
        }
        let card = state.cards.iter().find(|c| c.name == card).cloned().ok_or_else(|| format!("there's no card called {card}"))?;
        let place = state.projects.get(project).cloned().ok_or_else(|| format!("there's no project called {project}"))?;
        let mut open = place.lock();
        let asked = What::Asked { text: text.into() };
        if let Some(active) = &open.running {
            if active.card != card.name {
                return Err(format!("{} is working in {project}; only one at a time can change a project", active.card));
            }
            if active.stop.is_stopped() {
                return Err(format!("{} is just stopping; try again in a moment", card.name));
            }
            if fresh {
                return Err(format!("{} is still working; stop it before starting over", card.name));
            }
            let run = active.run;
            let watching = follow.then(|| open.watch(Some(run), None));
            open.add(run, &card.name, asked).map_err(|e| e.to_string())?;
            if let Some(active) = &mut open.running {
                active.inbox.push(text.into());
            }
            return Ok(Started { run, joined: true, watching });
        }
        let (run, stop) = (open.log.next_run(), Stop::new());
        open.running = Some(Active { run, card: card.name.clone(), stop: stop.clone(), inbox: Vec::new() });
        let watching = follow.then(|| open.watch(Some(run), None));
        let job = work::Job { place: place.clone(), card: card.clone(), run, ask: text.into(), fresh, stop, paths: self.paths.clone() };
        let started = open.add(run, &card.name, asked).and_then(|()| thread::Builder::new().name("run".into()).spawn(move || job.run()));
        if let Err(e) = started {
            open.end(EndState::Error, "it couldn't start");
            return Err(format!("it couldn't start: {e}"));
        }
        Ok(Started { run, joined: false, watching })
    }

    pub fn watch(&self, project: &str, run: Option<RunId>, after: Option<u64>) -> Result<Watching, String> {
        let place = self.place(project)?;
        let mut open = place.lock();
        if run.is_some_and(|r| r == 0 || r >= open.log.next_run()) {
            return Err("there's no such run".into());
        }
        Ok(open.watch(run, after))
    }

    /// Stored events, for whoever is [`Watching`].
    pub fn stored(&self, project: &str, after: u64, last: u64, run: Option<RunId>) -> Result<Vec<bobs_proto::Event>, String> {
        self.place(project)?.lock().log.read(after, last, run, 500).map_err(|e| e.to_string())
    }

    /// Stop whatever works in this project. Its commands end at once.
    pub fn stop(&self, project: &str) -> Result<(), String> {
        let place = self.place(project)?;
        let stop = place.lock().running.as_ref().map(|a| a.stop.clone()).ok_or("nothing is working there")?;
        stop.stop();
        Ok(())
    }

    /// Stop everything and wait until it has.
    pub fn close(&self) {
        let places: Vec<_> = {
            let mut state = self.state();
            state.closing = true;
            state.projects.values().cloned().collect()
        };
        for place in &places {
            let stop = place.lock().running.as_ref().map(|a| a.stop.clone());
            if let Some(stop) = stop {
                stop.stop();
            }
        }
        let end = Instant::now() + Duration::from_secs(10);
        while places.iter().any(|p| p.running().is_some()) && Instant::now() < end {
            thread::sleep(Duration::from_millis(10));
        }
    }
}

fn overlap(a: &Path, b: &Path) -> bool {
    a.starts_with(b) || b.starts_with(a)
}

fn check_name(name: &str) -> Result<(), String> {
    if valid_name(name) {
        return Ok(());
    }
    Err("a name must be 1-32 lowercase letters, digits, - or _, and start with a letter".into())
}
