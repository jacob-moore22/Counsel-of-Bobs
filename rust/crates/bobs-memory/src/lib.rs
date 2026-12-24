//! What the agents of a project know together: small notes, kept as plain files in the project's own `.bobs/memory`.
//!
//! The files are the truth and are read afresh each time, so they can be edited, put in git or taken along by hand.
//! Agents never write them; the daemon does that for them, which is how two of them can't overwrite each other.

use bobs_proto::{MemoryEntry, MemoryKind, has_secret, printable};
use bobs_store::write_whole;
use std::collections::{BTreeMap, BTreeSet};
use std::fs;
use std::io;
use std::path::{Path, PathBuf};
use std::time::{SystemTime, UNIX_EPOCH};

/// How long one note can be, in bytes. A note that needs more is a document, and belongs in the project.
pub const LONGEST: usize = 1_000;
const MOST_FILES: usize = 2_000;

pub struct Memory {
    project: PathBuf,
}

#[derive(Debug, PartialEq)]
pub enum Added {
    New(String),
    /// Something that says the same is there already.
    Known(String),
}

fn text(e: io::Error) -> String {
    e.to_string()
}

impl Memory {
    pub fn new(project: &Path) -> Self {
        Memory { project: project.into() }
    }

    /// The folder, unless something there is a link: that could lead anywhere.
    fn folder(&self) -> Result<PathBuf, String> {
        let ours = self.project.join(".bobs");
        let folder = ours.join("memory");
        let link = [&ours, &folder, &folder.join("retired")].into_iter().find(|p| p.is_symlink()).cloned();
        link.map_or(Ok(folder), |link| Err(format!("{} is a link, so bobs doesn't use it", link.display())))
    }

    /// Every note: pinned ones first, then the newest, then the retired ones. Files that aren't notes are left out.
    pub fn all(&self) -> Result<Vec<MemoryEntry>, String> {
        let folder = self.folder()?;
        let mut all = Vec::new();
        for (folder, retired) in [(folder.clone(), false), (folder.join("retired"), true)] {
            for entry in fs::read_dir(folder).into_iter().flatten().flatten().take(MOST_FILES) {
                let name = entry.file_name().to_string_lossy().strip_suffix(".md").unwrap_or_default().to_string();
                let small = entry.metadata().is_ok_and(|m| m.is_file() && m.len() < 64 << 10);
                if !valid(&name) || !small {
                    continue;
                }
                let found = fs::read_to_string(entry.path()).ok().and_then(|t| parse(&name, &t));
                all.extend(found.map(|mut e| {
                    e.retired = if retired { Some(e.retired.unwrap_or_default()) } else { None };
                    e
                }));
            }
        }
        all.sort_by(|a, b| (a.retired.is_some(), !a.pinned, &b.date, &a.name).cmp(&(b.retired.is_some(), !b.pinned, &a.date, &b.name)));
        Ok(all)
    }

    fn get(&self, name: &str) -> Result<MemoryEntry, String> {
        self.all()?.into_iter().find(|e| e.name == name).ok_or_else(|| format!("there's no note called {name}"))
    }

    fn file(&self, entry: &MemoryEntry) -> Result<PathBuf, String> {
        let folder = self.folder()?;
        let folder = if entry.retired.is_some() { folder.join("retired") } else { folder };
        Ok(folder.join(format!("{}.md", entry.name)))
    }

    fn write(&self, entry: &MemoryEntry) -> Result<(), String> {
        write_whole(&self.file(entry)?, show(entry).as_bytes()).map_err(text)
    }

    pub fn add(&self, kind: MemoryKind, note: &str, by: &str, from: &str) -> Result<Added, String> {
        let note = check(note)?;
        let all = self.all()?;
        if let Some(same) = all.iter().find(|e| e.retired.is_none() && same(&e.text, &note)) {
            return Ok(Added::Known(same.name.clone()));
        }
        let base = slug(&note);
        let free = |n: &String| !all.iter().any(|e| e.name == *n);
        let name = [base.clone()].into_iter().chain((2..).map(|i| format!("{base}-{i}"))).find(free).unwrap_or(base);
        let (by, from) = (one_line(by), one_line(from));
        self.write(&MemoryEntry { name: name.clone(), kind, text: note, by, from, date: today(), pinned: false, retired: None })?;
        Ok(Added::New(name))
    }

    pub fn edit(&self, name: &str, note: &str) -> Result<(), String> {
        self.write(&MemoryEntry { text: check(note)?, ..self.get(name)? })
    }

    pub fn pin(&self, name: &str, pinned: bool) -> Result<(), String> {
        self.write(&MemoryEntry { pinned, ..self.get(name)? })
    }

    /// Agents don't get it any more. The file moves to `retired`, so it can come back.
    pub fn retire(&self, name: &str, why: &str) -> Result<(), String> {
        self.change(name, Some(one_line(why)))
    }

    pub fn restore(&self, name: &str) -> Result<(), String> {
        self.change(name, None)
    }

    fn change(&self, name: &str, retired: Option<String>) -> Result<(), String> {
        let old = self.get(name)?;
        if old.retired.is_some() == retired.is_some() {
            return Ok(());
        }
        let new = MemoryEntry { pinned: old.pinned && retired.is_none(), retired, ..old.clone() };
        self.write(&new)?;
        fs::remove_file(self.file(&old)?).map_err(text)
    }
}

/// The notes that go with a piece of work: pinned ones, then those that share the most telling words with it.
/// If all of them fit in `room` bytes, that's what it gets.
pub fn relevant<'a>(all: &'a [MemoryEntry], work: &str, room: usize) -> Vec<&'a MemoryEntry> {
    let live: Vec<_> = all.iter().filter(|e| e.retired.is_none()).collect();
    let sets: Vec<BTreeSet<String>> = live.iter().map(|e| words(&e.text)).collect();
    let mut common: BTreeMap<&str, usize> = BTreeMap::new();
    sets.iter().flatten().for_each(|w| *common.entry(w).or_default() += 1);
    let wanted = words(work);
    // A word that few notes have says more than one that most have.
    let score = |set: &BTreeSet<String>| set.intersection(&wanted).map(|w| 1000 * live.len() / common[w.as_str()].pow(2)).sum::<usize>();
    let mut order: Vec<_> = live.iter().zip(&sets).map(|(e, set)| (!e.pinned, usize::MAX - score(set), *e)).collect();
    order.sort_by_key(|(unpinned, score, _)| (*unpinned, *score)); // equal ones stay newest first
    let all_fit = live.iter().map(|e| e.text.len() + 40).sum::<usize>() <= room;
    let mut left = room;
    let fits = |(unpinned, score, e): &(bool, usize, &'a MemoryEntry)| {
        let size = e.text.len() + 40;
        let take = size <= left && (all_fit || !unpinned || *score < usize::MAX);
        left -= if take { size } else { 0 };
        take.then_some(*e)
    };
    order.iter().filter_map(fits).collect()
}

/// The words of a text that say what it's about.
fn words(text: &str) -> BTreeSet<String> {
    const EMPTY: &[&str] = &[
        "the", "and", "for", "that", "this", "with", "from", "are", "was", "has", "have", "not", "but", "you", "your", "all", "can", "use",
        "when", "then", "than", "its", "it's", "into", "only", "one", "must", "should", "will", "don't", "there", "what", "which", "they",
    ];
    let split = text.split(|c: char| !(c.is_alphanumeric() || c == '\'')).map(str::to_lowercase);
    let word = |w: String| w.strip_suffix('s').filter(|w| w.len() > 3 && !w.ends_with('s')).map_or(w.clone(), Into::into);
    split.filter(|w| w.chars().count() > 2 && !EMPTY.contains(&w.as_str())).map(word).collect()
}

/// Whether two notes say the same: almost all their words are the same, and so are all their numbers.
fn same(a: &str, b: &str) -> bool {
    let numbers = |t: &str| t.split(|c: char| !c.is_ascii_digit()).filter(|n| !n.is_empty()).map(String::from).collect::<BTreeSet<_>>();
    let no = |t: &str| {
        t.split_whitespace()
            .any(|w| matches!(w.to_lowercase().trim_matches(|c: char| !c.is_alphanumeric()), "not" | "never" | "don't" | "no"))
    };
    let (x, y) = (words(a), words(b));
    let shared = x.intersection(&y).count();
    a == b || numbers(a) == numbers(b) && no(a) == no(b) && shared > 0 && shared * 100 >= x.union(&y).count() * 85
}

fn check(note: &str) -> Result<String, String> {
    let note = printable(note).trim().to_string();
    if note.is_empty() {
        return Err("the note is empty".into());
    }
    if note.len() > LONGEST {
        return Err(format!("a note can have {LONGEST} characters at most; put more than that in a file in the project"));
    }
    if has_secret(&note) {
        return Err("it seems to have a key or password in it".into());
    }
    Ok(note)
}

fn valid(name: &str) -> bool {
    !name.is_empty() && name.len() <= 80 && name.bytes().all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || b == b'-')
}

/// A file name from the first words.
fn slug(note: &str) -> String {
    let clean: String = note.to_lowercase().chars().map(|c| if c.is_ascii_alphanumeric() { c } else { ' ' }).collect();
    let mut name = String::new();
    for word in clean.split_whitespace().filter(|w| !matches!(*w, "the" | "a" | "an")) {
        if name.len() + word.len() > 40 {
            break;
        }
        name = if name.is_empty() { word.into() } else { format!("{name}-{word}") };
    }
    if name.is_empty() { "note".into() } else { name }
}

fn one_line(text: &str) -> String {
    printable(text).split_whitespace().collect::<Vec<_>>().join(" ")
}

fn show(e: &MemoryEntry) -> String {
    let retired = e.retired.as_ref().map_or(String::new(), |why| format!("retired: {why}\n"));
    let pinned = if e.pinned { "pinned: true\n" } else { "" };
    format!("---\nkind: {}\nby: {}\nfrom: {}\ndate: {}\n{pinned}{retired}---\n{}\n", e.kind.name(), e.by, e.from, e.date, e.text)
}

/// A note from its file. Everything but the text can be missing, so one that you wrote yourself works too.
fn parse(name: &str, file: &str) -> Option<MemoryEntry> {
    let file = file.trim_start_matches('\u{feff}').replace("\r\n", "\n");
    let (head, body) = file.strip_prefix("---\n").and_then(|f| f.split_once("\n---")).unwrap_or(("", &file));
    let get = |key: &str| head.lines().filter_map(|l| l.split_once(':')).find(|(k, _)| k.trim() == key).map(|(_, v)| v.trim().to_string());
    let text = printable(body).trim().to_string();
    (!text.is_empty()).then(|| MemoryEntry {
        name: name.into(),
        kind: get("kind").and_then(|k| MemoryKind::parse(&k)).unwrap_or(MemoryKind::Fact),
        text,
        by: get("by").unwrap_or("you".into()),
        from: get("from").unwrap_or_default(),
        date: get("date").unwrap_or_default(),
        pinned: get("pinned").as_deref() == Some("true"),
        retired: get("retired"),
    })
}

fn today() -> String {
    date(SystemTime::now().duration_since(UNIX_EPOCH).map_or(0, |d| d.as_secs()) / 86_400)
}

/// The date so many days after the start of 1970, in UTC.
fn date(mut days: u64) -> String {
    let leap = |y: u64| y % 4 == 0 && (y % 100 != 0 || y % 400 == 0);
    let mut year = 1970;
    while days >= 365 + u64::from(leap(year)) {
        days -= 365 + u64::from(leap(year));
        year += 1;
    }
    let mut month = 1;
    for length in [31, 28 + u64::from(leap(year)), 31, 30, 31, 30, 31, 31, 30, 31, 30, 31] {
        if days < length {
            break;
        }
        days -= length;
        month += 1;
    }
    format!("{year}-{month:02}-{:02}", days + 1)
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::atomic::{AtomicU32, Ordering};

    struct Temp(PathBuf);

    impl Temp {
        fn new() -> Self {
            static COUNT: AtomicU32 = AtomicU32::new(0);
            let top = std::env::temp_dir().join(format!("bobs-memory-{}-{}", std::process::id(), COUNT.fetch_add(1, Ordering::Relaxed)));
            fs::create_dir_all(&top).unwrap();
            Temp(top)
        }
    }

    impl Drop for Temp {
        fn drop(&mut self) {
            let _ = fs::remove_dir_all(&self.0);
        }
    }

    fn texts(m: &Memory) -> Vec<String> {
        m.all().unwrap().into_iter().filter(|e| e.retired.is_none()).map(|e| e.text).collect()
    }

    #[test]
    fn notes_are_kept_changed_retired_and_brought_back() {
        let temp = Temp::new();
        let m = Memory::new(&temp.0);
        assert_eq!(m.all().unwrap(), []);
        let added = m.add(MemoryKind::Lesson, "The tests need `make db` first.\n---\nodd: yes", "qwen", "job 3").unwrap();
        let Added::New(name) = added else { panic!("{added:?}") };
        assert_eq!(name, "tests-need-make-db-first-odd-yes");
        let e = m.all().unwrap().remove(0);
        assert_eq!(
            (e.kind, e.by.as_str(), e.from.as_str(), e.text.as_str()),
            (MemoryKind::Lesson, "qwen", "job 3", "The tests need `make db` first.\n---\nodd: yes")
        );
        m.edit(&name, "Tests need make db.").unwrap();
        m.pin(&name, true).unwrap();
        assert!(m.all().unwrap()[0].pinned);
        m.retire(&name, "it's\nautomatic now").unwrap();
        let e = m.all().unwrap().remove(0);
        assert_eq!((e.retired.as_deref(), e.pinned), (Some("it's automatic now"), false));
        assert!(!temp.0.join(format!(".bobs/memory/{name}.md")).exists());
        m.restore(&name).unwrap();
        assert_eq!(texts(&m), ["Tests need make db."]);
        assert!(m.edit("../x", "y").is_err() && m.pin("none", true).is_err());
    }

    #[test]
    fn repeats_secrets_and_links_are_not_kept() {
        let temp = Temp::new();
        let m = Memory::new(&temp.0);
        m.add(MemoryKind::Fact, "Prices are stored in cents, as integers.", "qwen", "chat").unwrap();
        assert!(matches!(
            m.add(MemoryKind::Fact, "The prices are stored as integers, in cents", "codex", "chat").unwrap(),
            Added::Known(_)
        ));
        for other in ["Prices are never stored in cents, as integers.", "Prices are stored in cents, as integers of 64 bits."] {
            assert!(matches!(m.add(MemoryKind::Fact, other, "codex", "chat").unwrap(), Added::New(_)), "{other}");
        }
        assert!(m.add(MemoryKind::Fact, &format!("the key is ghp_{}", "a1b2c3d4".repeat(5)), "qwen", "chat").is_err());
        assert!(m.add(MemoryKind::Fact, &"x".repeat(LONGEST + 1), "qwen", "chat").is_err());
        let other = Temp::new();
        std::os::unix::fs::symlink(temp.0.join(".bobs"), other.0.join(".bobs")).unwrap();
        assert!(Memory::new(&other.0).add(MemoryKind::Fact, "x", "qwen", "chat").unwrap_err().contains("is a link"));
    }

    #[test]
    fn a_file_you_wrote_yourself_works() {
        let temp = Temp::new();
        fs::create_dir_all(temp.0.join(".bobs/memory")).unwrap();
        fs::write(temp.0.join(".bobs/memory/style.md"), "We use tabs.\n").unwrap();
        fs::write(temp.0.join(".bobs/memory/Not a note.txt"), "x").unwrap();
        let all = Memory::new(&temp.0).all().unwrap();
        assert_eq!((all.len(), all[0].text.as_str(), all[0].by.as_str()), (1, "We use tabs.", "you"));
    }

    #[test]
    fn the_notes_that_fit_the_work_come_along() {
        let note = |name: &str, text: &str, pinned| MemoryEntry {
            name: name.into(),
            kind: MemoryKind::Fact,
            text: text.into(),
            by: "qwen".into(),
            from: String::new(),
            date: "2026-12-24".into(),
            pinned,
            retired: None,
        };
        let mut all: Vec<_> =
            (0..50).map(|i| note(&format!("n{i}"), &format!("Module {i} handles subject{i} of the shop"), false)).collect();
        all.push(note("tax", "Invoices round the tax per line, and not over the total", false));
        all.push(note("style", "Answer in Dutch", true));
        let got: Vec<_> =
            relevant(&all, "Fix the rounding of tax on an invoice in the shop", 300).iter().map(|e| e.name.as_str()).collect();
        assert_eq!(got[..2], ["style", "tax"], "{got:?}");
        assert!(got.len() < 8);
        assert_eq!(relevant(&all[48..], "nothing alike", 3000).len(), 4, "a few always fit");
    }

    #[test]
    fn dates_are_right() {
        for (days, want) in [(0, "1970-01-01"), (59, "1970-03-01"), (11_016, "2000-02-29"), (20_811, "2026-12-24"), (20_818, "2026-12-31")]
        {
            assert_eq!(date(days), want);
        }
    }
}
