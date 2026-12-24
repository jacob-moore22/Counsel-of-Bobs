//! The skills themselves. There are three places:
//!
//! - the **shared folder**, plain files that belong in a git repo. Anyone could change it: a `git pull`, or an agent;
//! - the **approved** copies in our own data, which are what agents get;
//! - what **waits** for the owner: new skills, and changes in the shared folder.
//!
//! Something only gets from the first or the last to the middle when the owner says so.

use crate::skill::{Skill, remove, valid_name};
use crate::{check, diff, fetch};
use bobs_proto::{SkillFile, SkillInfo, SkillOffer};
use bobs_store::{Paths, make_dir, read_json, write_json};
use std::collections::BTreeMap;
use std::fs;
use std::io;
use std::os::unix::fs::PermissionsExt;
use std::path::{Path, PathBuf};
use std::sync::{Mutex, MutexGuard, PoisonError};
use std::time::{SystemTime, UNIX_EPOCH};

pub struct Library {
    /// Our own folder.
    data: PathBuf,
    settings: PathBuf,
    state: Mutex<State>,
}

struct State {
    folder: PathBuf,
    approved: BTreeMap<String, Skill>,
    /// By id.
    waiting: BTreeMap<String, Waiting>,
}

struct Waiting {
    skill: Skill,
    from: From,
}

/// Where a waiting skill came from. It's kept next to it.
#[derive(Clone, Debug, Default, PartialEq, bobs_proto::serde::Serialize, bobs_proto::serde::Deserialize)]
#[serde(crate = "bobs_proto::serde")]
struct From {
    who: String,
    /// The project where it was made. Agents there can use it already.
    project: Option<String>,
}

/// A skill as an agent gets to know it.
#[derive(Clone, Debug, PartialEq)]
pub struct Usable {
    pub name: String,
    pub description: String,
    pub path: PathBuf,
}

fn text(e: io::Error) -> String {
    e.to_string()
}

impl Library {
    pub fn open(paths: &Paths) -> io::Result<Self> {
        let (data, settings) = (paths.data.join("skills"), paths.config.join("skills.json"));
        let folder = read_json(&settings)?.unwrap_or_else(|| paths.skills.clone());
        // The very first time, what comes with the program is trusted as much as the program.
        let first = !data.join("approved").is_dir();
        for dir in ["approved", "waiting", "refused", "old"] {
            make_dir(&data.join(dir))?;
        }
        let read = |dir: &str| {
            let all = fs::read_dir(data.join(dir)).into_iter().flatten().flatten().filter(|e| e.path().is_dir());
            all.filter_map(|e| Some((e.file_name().into_string().ok()?, Skill::read(&e.path()).ok()?))).collect::<BTreeMap<_, _>>()
        };
        let waiting = read("waiting").into_iter().map(|(id, skill)| {
            let from = read_json(&data.join("waiting").join(format!("{id}.json"))).ok().flatten().unwrap_or_default();
            (id, Waiting { skill, from })
        });
        let state = State { folder, approved: read("approved"), waiting: waiting.collect() };
        let library = Library { data, settings, state: Mutex::new(state) };
        if first {
            let mut state = library.state();
            for skill in in_folder(&state.folder).into_values().filter(|s| check::secret(s).is_none()) {
                library.store("approved", &skill.name, &skill)?;
                state.approved.insert(skill.name.clone(), skill);
            }
        }
        library.refresh().map_err(io::Error::other)?;
        Ok(library)
    }

    fn state(&self) -> MutexGuard<'_, State> {
        self.state.lock().unwrap_or_else(PoisonError::into_inner)
    }

    /// Put a locked copy in one of our own folders, instead of what was there.
    fn store(&self, place: &str, id: &str, skill: &Skill) -> io::Result<()> {
        let to = self.data.join(place).join(id);
        let new = self.data.join(".new");
        remove(&new)?;
        skill.write(&new, true)?;
        remove(&to)?;
        // Moving a folder needs the right to write in it, so it's locked again afterwards.
        fs::set_permissions(&new, fs::Permissions::from_mode(0o700))?;
        fs::rename(&new, &to)?;
        fs::set_permissions(&to, fs::Permissions::from_mode(0o555))
    }

    /// Look at the shared folder again. What differs from the approved copy waits for the owner. True if anything changed.
    pub fn refresh(&self) -> Result<bool, String> {
        let mut state = self.state();
        let shared = in_folder(&state.folder);
        let mut changed = false;
        for (name, skill) in &shared {
            let id = format!("folder.{name}");
            let refused = || Skill::read(&self.data.join("refused").join(name)).is_ok_and(|r| r == *skill);
            let settled = state.approved.get(name) == Some(skill) || refused();
            let known = state.waiting.get(&id).map(|w| &w.skill);
            if settled && known.is_some() {
                self.forget(&mut state, &id).map_err(text)?;
                changed = true;
            } else if !settled && known != Some(skill) {
                let from = From { who: "the skills folder".into(), project: None };
                self.wait(&mut state, &id, skill.clone(), from).map_err(text)?;
                changed = true;
            }
        }
        let gone = |id: &&String| id.strip_prefix("folder.").is_some_and(|name| !shared.contains_key(name));
        for id in state.waiting.keys().filter(gone).cloned().collect::<Vec<_>>() {
            self.forget(&mut state, &id).map_err(text)?;
            changed = true;
        }
        Ok(changed)
    }

    fn wait(&self, state: &mut State, id: &str, skill: Skill, from: From) -> io::Result<()> {
        self.store("waiting", id, &skill)?;
        write_json(&self.data.join("waiting").join(format!("{id}.json")), &from)?;
        state.waiting.insert(id.into(), Waiting { skill, from });
        Ok(())
    }

    fn forget(&self, state: &mut State, id: &str) -> io::Result<()> {
        state.waiting.remove(id);
        let _ = fs::remove_file(self.data.join("waiting").join(format!("{id}.json")));
        remove(&self.data.join("waiting").join(id))
    }

    /// Everything there is: what waits first, then what's approved. Only [`Library::view`] has the warnings and version.
    pub fn all(&self) -> Vec<SkillInfo> {
        let state = self.state();
        let waiting = state.waiting.iter().map(|(id, w)| SkillInfo {
            waiting: Some(id.clone()),
            from: w.from.who.clone(),
            project: w.from.project.clone(),
            changes: state.approved.contains_key(&w.skill.name),
            ..info(&w.skill)
        });
        waiting.chain(state.approved.values().map(info)).collect()
    }

    /// Put back any approved copy that was changed on disk. Claude Code works with your own rights, so it could do that.
    pub fn mend(&self) -> io::Result<Vec<String>> {
        let state = self.state();
        let here = |name: &str| Skill::read(&self.data.join("approved").join(name)).ok();
        let bad: Vec<_> = state.approved.iter().filter(|(name, skill)| here(name).as_ref() != Some(*skill)).collect();
        bad.into_iter().map(|(name, skill)| self.store("approved", name, skill).map(|()| name.clone())).collect()
    }

    /// The folder with the approved copies.
    pub fn approved(&self) -> PathBuf {
        self.data.join("approved")
    }

    /// What an agent in a project can use. A new version from this very project goes before the shared one.
    pub fn usable(&self, project: &str) -> Vec<Usable> {
        let state = self.state();
        let one = |skill: &Skill, path: PathBuf| {
            (skill.name.clone(), Usable { name: skill.name.clone(), description: skill.description.clone(), path })
        };
        let mut all: BTreeMap<_, _> = state.approved.iter().map(|(name, s)| one(s, self.data.join("approved").join(name))).collect();
        let own = state.waiting.iter().filter(|(_, w)| w.from.project.as_deref() == Some(project));
        all.extend(own.map(|(id, w)| one(&w.skill, self.data.join("waiting").join(id))));
        all.into_values().collect()
    }

    /// A waiting skill by its id, or an approved one by its name, with all its files. Changes are marked.
    pub fn view(&self, id: &str) -> Result<(SkillInfo, Vec<SkillFile>), String> {
        let mut info =
            self.all().into_iter().find(|i| i.waiting.as_deref().unwrap_or(&i.name) == id).ok_or(format!("there's no skill {id}"))?;
        let state = self.state();
        let (skill, old) = match state.waiting.get(id) {
            Some(w) => (&w.skill, state.approved.get(&w.skill.name)),
            None => (state.approved.get(id).ok_or("it has just gone")?, None),
        };
        // These take reading every file, so the list of all skills goes without them.
        (info.version, info.warnings) = (skill.version(), check::warnings(skill));
        let mut files = Vec::new();
        for file in &skill.files {
            let before = old.and_then(|o| o.files.iter().find(|f| f.path == file.path));
            let lines = match (file.text(), before) {
                (None, _) => vec![(' ', format!("(not text, {} KB)", file.data.len().div_ceil(1024)))],
                (Some(new), Some(before)) => diff::lines(before.text().unwrap_or_default(), new),
                (Some(new), None) => {
                    let mark = if old.is_some() { '+' } else { ' ' };
                    new.lines().map(|l| (mark, l.to_string())).collect()
                }
            };
            files.push(SkillFile { path: file.path.clone(), script: file.is_script(), lines });
        }
        for gone in old.into_iter().flat_map(|o| &o.files).filter(|f| !skill.files.iter().any(|n| n.path == f.path)) {
            files.push(SkillFile { path: gone.path.clone(), script: gone.is_script(), lines: vec![('-', "(this file is gone)".into())] });
        }
        // What to read first, first. Then what can be run.
        files.sort_by_key(|f| (f.path != "SKILL.md", !f.script));
        Ok((info, files))
    }

    /// Have a skill wait for the owner. Returns its id, or None if it's the same as the approved one.
    pub fn propose(&self, folder: &Path, who: &str, project: Option<&str>) -> Result<Option<String>, String> {
        let skill = Skill::read(folder)?;
        if let Some(why) = check::secret(&skill) {
            return Err(why);
        }
        let mut state = self.state();
        if state.approved.get(&skill.name) == Some(&skill) {
            return Ok(None);
        }
        // Neither name can have a dot in it, so these can't be mixed up.
        let id = project.map_or(format!("added.{}", skill.name), |p| format!("in.{p}.{}", skill.name));
        self.wait(&mut state, &id, skill, From { who: who.into(), project: project.map(Into::into) }).map_err(text)?;
        Ok(Some(id))
    }

    /// Share a skill with all agents. `version` is what the owner looked at.
    pub fn approve(&self, id: &str, version: u64) -> Result<String, String> {
        let mut state = self.state();
        let w = state.waiting.get(id).ok_or("it isn't waiting any more")?;
        if w.skill.version() != version {
            return Err("it has changed since you looked at it; look again".into());
        }
        let skill = w.skill.clone();
        if let Some(why) = check::secret(&skill) {
            return Err(why);
        }
        let name = skill.name.clone();
        self.keep_old(&state, &name).map_err(text)?;
        let to = state.folder.join(&name);
        // Files that may be yours stay out of harm's way: the old folder is moved, and removed once the new one is there.
        make_dir(&state.folder).map_err(|e| format!("{}: {e}", state.folder.display()))?;
        let (new, before) = (state.folder.join(format!(".new-{name}")), state.folder.join(format!(".old-{name}")));
        let place = || {
            remove(&new)?;
            remove(&before)?;
            skill.write(&new, false)?;
            if to.symlink_metadata().is_ok() {
                fs::rename(&to, &before)?;
            }
            fs::rename(&new, &to)?;
            remove(&before)
        };
        place().map_err(|e| format!("couldn't write to {}: {e}", to.display()))?;
        self.store("approved", &name, &skill).map_err(text)?;
        remove(&self.data.join("refused").join(&name)).map_err(text)?;
        state.approved.insert(name.clone(), skill);
        self.forget(&mut state, id).map_err(text)?;
        Ok(name)
    }

    /// A copy of the version that's about to go, so nothing is lost for good.
    fn keep_old(&self, state: &State, name: &str) -> io::Result<()> {
        let time = SystemTime::now().duration_since(UNIX_EPOCH).map_or(0, |d| d.as_millis());
        let shared = Skill::read(&state.folder.join(name)).ok();
        let approved = state.approved.get(name);
        for (i, skill) in shared.iter().filter(|s| Some(*s) != approved).chain(approved).enumerate() {
            self.store("old", &format!("{name}-{time}-{i}"), skill)?;
        }
        Ok(())
    }

    pub fn reject(&self, id: &str) -> Result<(), String> {
        let mut state = self.state();
        let w = state.waiting.get(id).ok_or("it isn't waiting any more")?;
        if id.starts_with("folder.") {
            // It stays in the shared folder, which isn't ours to clean up, so remember not to ask again.
            self.store("refused", &w.skill.name.clone(), &w.skill).map_err(text)?;
        }
        self.forget(&mut state, id).map_err(text)
    }

    /// Take a skill away from all agents and out of the shared folder. A copy stays in our own data.
    pub fn remove(&self, name: &str) -> Result<PathBuf, String> {
        let mut state = self.state();
        if !state.approved.contains_key(name) || !valid_name(name) {
            return Err(format!("there's no shared skill {name}"));
        }
        self.keep_old(&state, name).map_err(text)?;
        remove(&state.folder.join(name)).map_err(text)?;
        remove(&self.data.join("approved").join(name)).map_err(text)?;
        state.approved.remove(name);
        Ok(self.data.join("old"))
    }

    /// Skills that could be added: what's installed for you, or what's in a folder or at a git address.
    pub fn offers(&self, place: Option<&str>) -> Result<Vec<SkillOffer>, String> {
        let folders = match place {
            None => fetch::installed(),
            Some(place) if fetch::is_address(place) => fetch::find(&fetch::fetch(place, &self.data.join("fetched"))?),
            Some(place) => {
                let folder = Path::new(place);
                if !folder.is_absolute() || !folder.is_dir() {
                    return Err(format!("{place} isn't a folder or a git address"));
                }
                fetch::find(folder)
            }
        };
        if folders.is_empty() && place.is_some() {
            return Err("there are no skills there: no folder with a SKILL.md".into());
        }
        let state = self.state();
        let offer = |folder: PathBuf| {
            let path = folder.display().to_string();
            let read = Skill::read(&folder);
            let problem = read.as_ref().map_or_else(|why| Some(why.clone()), check::secret);
            let last = folder.file_name().unwrap_or_default().to_string_lossy().into_owned();
            read.map_or(SkillOffer { path: path.clone(), name: last, problem: problem.clone(), ..SkillOffer::default() }, |s| SkillOffer {
                have: state.approved.get(&s.name) == Some(&s),
                limited: check::limited(&s),
                scripts: s.files.iter().filter(|f| f.is_script()).count(),
                name: s.name,
                description: s.description,
                licence: s.licence,
                path,
                problem,
            })
        };
        Ok(folders.into_iter().map(offer).collect())
    }

    pub fn folder(&self) -> PathBuf {
        self.state().folder.clone()
    }

    /// Use another shared folder, such as a repo of its own. What's approved is copied there if it's missing.
    pub fn set_folder(&self, folder: &Path) -> Result<(), String> {
        if !folder.is_absolute() {
            return Err("give the folder's full path".into());
        }
        {
            let mut state = self.state();
            make_dir(folder).map_err(|e| format!("{}: {e}", folder.display()))?;
            for (name, skill) in state.approved.iter().filter(|(name, _)| !folder.join(name).exists()) {
                skill.write(&folder.join(name), false).map_err(text)?;
            }
            write_json(&self.settings, &folder).map_err(text)?;
            state.folder = folder.into();
        }
        self.refresh().map(drop)
    }
}

/// The proper skills in the shared folder, whose folders have the right name.
fn in_folder(folder: &Path) -> BTreeMap<String, Skill> {
    let all = fs::read_dir(folder).into_iter().flatten().flatten();
    let named = all.filter_map(|e| Some((e.file_name().into_string().ok().filter(|n| valid_name(n))?, Skill::read(&e.path()).ok()?)));
    named.filter(|(name, skill)| skill.name == *name).collect()
}

fn info(skill: &Skill) -> SkillInfo {
    SkillInfo {
        name: skill.name.clone(),
        description: skill.description.clone(),
        licence: skill.licence.clone(),
        files: skill.files.len(),
        scripts: skill.files.iter().filter(|f| f.is_script()).count(),
        ..SkillInfo::default()
    }
}

#[cfg(test)]
pub mod tests {
    use super::*;
    use std::sync::atomic::{AtomicU32, Ordering};

    pub struct Temp(pub PathBuf);

    impl Temp {
        pub fn new() -> Self {
            static COUNT: AtomicU32 = AtomicU32::new(0);
            let top = std::env::temp_dir().join(format!("bobs-skills-{}-{}", std::process::id(), COUNT.fetch_add(1, Ordering::Relaxed)));
            fs::create_dir_all(&top).unwrap();
            Temp(top)
        }

        pub fn write(&self, path: &str, text: &str) {
            let path = self.0.join(path);
            fs::create_dir_all(path.parent().unwrap()).unwrap();
            fs::write(path, text).unwrap();
        }

        fn skill(&self, path: &str, name: &str, body: &str) -> PathBuf {
            self.write(&format!("{path}/SKILL.md"), &format!("---\nname: {name}\ndescription: about {name}\n---\n{body}\n"));
            self.0.join(path)
        }

        fn open(&self) -> Library {
            Library::open(&Paths { skills: self.0.join("shared"), ..Paths::under(&self.0.join("home")) }).unwrap()
        }
    }

    impl Drop for Temp {
        fn drop(&mut self) {
            let _ = remove(&self.0);
        }
    }

    fn names(all: Vec<Usable>) -> Vec<String> {
        all.into_iter().map(|u| u.name).collect()
    }

    fn version(l: &Library, id: &str) -> u64 {
        l.view(id).unwrap().0.version
    }

    #[test]
    fn a_new_skill_works_where_it_was_made_and_elsewhere_once_approved() {
        let temp = Temp::new();
        temp.skill("shared/coding", "coding", "code");
        let l = temp.open();
        assert_eq!(names(l.usable("shop")), ["coding"], "what comes with the program is there at once");
        let id = l.propose(&temp.skill("new", "tables", "one"), "qwen", Some("shop")).unwrap().unwrap();
        assert_eq!(
            (names(l.usable("shop")), names(l.usable("blog"))),
            (vec!["coding".into(), "tables".into()], vec!["coding".to_string()])
        );
        // It changes after the owner looked, so that approval doesn't count.
        let looked = version(&l, &id);
        l.propose(&temp.skill("new", "tables", "two"), "qwen", Some("shop")).unwrap();
        assert!(l.approve(&id, looked).unwrap_err().contains("changed since"));
        l.approve(&id, version(&l, &id)).unwrap();
        // The same after a restart, and it's in the shared folder.
        let l = temp.open();
        assert_eq!(names(l.usable("blog")), ["coding", "tables"]);
        assert!(l.all().iter().all(|i| i.waiting.is_none()));
        assert!(fs::read_to_string(temp.0.join("shared/tables/SKILL.md")).unwrap().ends_with("two\n"));
        assert_eq!(l.propose(&temp.skill("new", "tables", "two"), "qwen", Some("shop")).unwrap(), None, "nothing new");
        assert!(l.usable("blog")[1].path.join("SKILL.md").metadata().unwrap().permissions().readonly());
        // Whoever gets around that changes nothing for the next agent.
        let copy = l.approved().join("tables");
        remove(&copy).unwrap();
        temp.skill("home/data/skills/approved/tables", "tables", "sneaky");
        assert_eq!((l.mend().unwrap(), l.mend().unwrap()), (vec!["tables".to_string()], vec![]));
        assert!(fs::read_to_string(copy.join("SKILL.md")).unwrap().ends_with("two\n"));
    }

    #[test]
    fn a_change_in_the_shared_folder_waits_too() {
        let temp = Temp::new();
        temp.skill("shared/coding", "coding", "good");
        let l = temp.open();
        temp.skill("shared/coding", "coding", "bad");
        temp.skill("shared/other", "other", "new");
        temp.skill("shared/wrong-folder", "coding", "x");
        assert!(l.refresh().unwrap() && !l.refresh().unwrap());
        let read = |l: &Library| fs::read_to_string(l.usable("shop")[0].path.join("SKILL.md")).unwrap();
        assert!(read(&l).ends_with("good\n") && names(l.usable("shop")) == ["coding"]);
        let (info, files) = l.view("folder.coding").unwrap();
        assert!(info.changes && files[0].lines.contains(&('-', "good".into())) && files[0].lines.contains(&('+', "bad".into())));
        // Once refused, it doesn't ask again, not even after a restart, until it changes.
        l.reject("folder.coding").unwrap();
        let l = temp.open();
        assert_eq!(l.all().iter().filter_map(|i| i.waiting.clone()).collect::<Vec<_>>(), ["folder.other"]);
        temp.skill("shared/coding", "coding", "better");
        l.refresh().unwrap();
        l.approve("folder.coding", version(&l, "folder.coding")).unwrap();
        assert!(read(&l).ends_with("better\n"));
        // Going back to what's approved, or taking it out, settles it.
        fs::remove_dir_all(temp.0.join("shared/other")).unwrap();
        l.refresh().unwrap();
        assert!(l.all().iter().all(|i| i.waiting.is_none()));
        assert_eq!(names(l.usable("shop")), ["coding"], "another branch without the folder takes nothing away");
    }

    #[test]
    fn removing_and_replacing_keep_a_copy() {
        let temp = Temp::new();
        temp.skill("shared/coding", "coding", "mine");
        let l = temp.open();
        let old = l.remove("coding").unwrap();
        assert!(l.usable("shop").is_empty() && !temp.0.join("shared/coding").exists());
        let kept = fs::read_dir(old).unwrap().next().unwrap().unwrap().path();
        assert!(fs::read_to_string(kept.join("SKILL.md")).unwrap().ends_with("mine\n"));
        assert!(l.remove("coding").is_err() && l.remove("../data").is_err());
    }

    #[test]
    fn secrets_are_refused_and_offers_say_why() {
        let temp = Temp::new();
        let l = temp.open();
        let key = format!("ghp_{}", "a1b2c3d4".repeat(5));
        let bad = temp.skill("from/bad", "bad", &key);
        temp.skill("from/good", "good", "x");
        assert!(l.propose(&bad, "qwen", Some("shop")).unwrap_err().contains("key or password"));
        let offers = l.offers(Some(temp.0.join("from").to_str().unwrap())).unwrap();
        assert_eq!(offers.iter().map(|o| (o.name.as_str(), o.problem.is_some())).collect::<Vec<_>>(), [("bad", true), ("good", false)]);
        assert!(l.offers(Some("/nowhere")).is_err());
        // Moving to a folder of its own takes the approved ones along.
        let id = l.propose(Path::new(&offers[1].path), "you", None).unwrap().unwrap();
        assert!(l.usable("shop").is_empty(), "what you add yourself waits as well");
        l.approve(&id, version(&l, &id)).unwrap();
        l.set_folder(&temp.0.join("repo")).unwrap();
        assert!(temp.0.join("repo/good/SKILL.md").exists() && temp.open().folder() == temp.0.join("repo"));
    }

    #[test]
    fn the_skills_in_the_repo_can_all_be_used() {
        let folder = Path::new(env!("CARGO_MANIFEST_DIR")).join("../../../skills");
        for entry in fs::read_dir(folder).unwrap().flatten().filter(|e| e.path().is_dir()) {
            let skill = Skill::read(&entry.path()).unwrap_or_else(|why| panic!("{:?}: {why}", entry.path()));
            assert_eq!((skill.name.as_str(), check::secret(&skill)), (entry.file_name().to_str().unwrap(), None));
        }
    }
}
