use bobs_store::make_dir;
use std::fs;
use std::hash::{DefaultHasher, Hash, Hasher};
use std::io::Read;
use std::os::unix::fs::PermissionsExt;
use std::path::Path;

const MAX_FILES: usize = 500;
const MAX_SIZE: u64 = 20 << 20;
const MAX_TEXT: usize = 256 << 10;
const SCRIPTS: &[&str] = &["sh", "bash", "py", "js", "mjs", "ts", "rb", "pl", "ps1", "bat", "lua", "php"];

/// A whole skill, in memory. What's looked at, approved and stored is this, so nothing can change in between.
#[derive(Clone, Debug, PartialEq, Eq, Hash)]
pub struct Skill {
    pub name: String,
    pub description: String,
    pub licence: Option<String>,
    /// In order of their paths.
    pub files: Vec<File>,
}

#[derive(Clone, Debug, PartialEq, Eq, Hash)]
pub struct File {
    pub path: String,
    pub data: Vec<u8>,
    pub runnable: bool,
}

impl File {
    pub fn text(&self) -> Option<&str> {
        std::str::from_utf8(&self.data).ok().filter(|t| !t.contains('\0'))
    }

    /// Something that can be run, and not only read.
    pub fn is_script(&self) -> bool {
        let end = self.path.rsplit_once('.').map_or("", |(_, end)| end);
        self.runnable || self.data.starts_with(b"#!") || self.data.starts_with(b"\x7fELF") || SCRIPTS.contains(&end)
    }
}

/// 1-64 lowercase letters, digits and single hyphens, as in the format. Safe as a folder name.
pub fn valid_name(name: &str) -> bool {
    let ok = |part: &str| !part.is_empty() && part.bytes().all(|b| b.is_ascii_lowercase() || b.is_ascii_digit());
    name.len() <= 64 && name.split('-').all(ok)
}

impl Skill {
    pub fn read(folder: &Path) -> Result<Self, String> {
        if !folder.join("SKILL.md").is_file() {
            return Err("it has no SKILL.md".into());
        }
        let (mut files, mut size) = (Vec::new(), 0);
        read_files(folder, "", &mut files, &mut size)?;
        files.sort_by(|a, b| a.path.cmp(&b.path));
        let main = files.iter().find(|f| f.path == "SKILL.md").ok_or("it has no SKILL.md")?;
        let text = main.text().filter(|t| t.len() <= MAX_TEXT).ok_or("its SKILL.md isn't text, or is too long")?;
        let head = front_matter(text).ok_or("its SKILL.md doesn't start with a name and description between --- lines")?;
        let get = |key: &str| head.iter().find(|(k, _)| k == key).map(|(_, v)| v.trim().to_string()).filter(|v| !v.is_empty());
        let name = get("name").ok_or("its SKILL.md has no name")?;
        if !valid_name(&name) {
            return Err("its name must be 1-64 lowercase letters, digits and single hyphens".into());
        }
        let description = get("description").ok_or("its SKILL.md has no description, so agents can't tell when to use it")?;
        let file = files.iter().find(|f| f.path.to_lowercase().starts_with("licen") && !f.path.contains('/'));
        let first = |f: &File| f.text().and_then(|t| t.lines().find(|l| !l.trim().is_empty())).map(|l| l.trim().to_string());
        let licence = match (get("license"), file.and_then(first)) {
            // "Complete terms in LICENSE.txt" says nothing by itself.
            (Some(short), Some(title)) if short.contains("LICEN") => Some(format!("{title} ({short})")),
            (short, title) => short.or(title),
        };
        Ok(Skill { name, description, licence, files })
    }

    /// Write it to a folder that isn't there yet. With `locked`, its files can't be changed by accident.
    pub fn write(&self, folder: &Path, locked: bool) -> std::io::Result<()> {
        let mode = |path: &Path, mode: u32| fs::set_permissions(path, fs::Permissions::from_mode(mode));
        make_dir(folder)?;
        for file in &self.files {
            let path = folder.join(&file.path);
            path.parent().map_or(Ok(()), make_dir)?;
            fs::write(&path, &file.data)?;
            let run = if file.runnable { 0o111 } else { 0 };
            mode(&path, if locked { 0o444 | run } else { 0o644 | run })?;
        }
        for dir in folders(folder)? {
            mode(&dir, if locked { 0o555 } else { 0o755 })?;
        }
        Ok(())
    }

    /// Tells one content from another.
    pub fn version(&self) -> u64 {
        let mut hasher = DefaultHasher::new();
        self.hash(&mut hasher);
        hasher.finish()
    }
}

fn folders(top: &Path) -> std::io::Result<Vec<std::path::PathBuf>> {
    let (mut all, mut at) = (vec![top.to_path_buf()], 0);
    while at < all.len() {
        for entry in fs::read_dir(&all[at])? {
            let entry = entry?;
            if entry.file_type()?.is_dir() {
                all.push(entry.path());
            }
        }
        at += 1;
    }
    Ok(all)
}

/// Remove a skill's folder, locked or not.
pub fn remove(folder: &Path) -> std::io::Result<()> {
    if folder.symlink_metadata().is_err() {
        return Ok(());
    }
    for dir in folders(folder)? {
        fs::set_permissions(&dir, fs::Permissions::from_mode(0o700))?;
    }
    fs::remove_dir_all(folder)
}

/// Links are refused, because they could bring in any file of yours.
fn read_files(folder: &Path, below: &str, files: &mut Vec<File>, size: &mut u64) -> Result<(), String> {
    for entry in fs::read_dir(folder).map_err(|e| e.to_string())? {
        let entry = entry.map_err(|e| e.to_string())?;
        let name = entry.file_name().into_string().map_err(|_| "a file's name isn't valid text")?;
        if name == ".git" || name == "__pycache__" || name == ".DS_Store" {
            continue;
        }
        let path = if below.is_empty() { name } else { format!("{below}/{name}") };
        if path.chars().any(char::is_control) {
            return Err("a file's name has a control character in it".into());
        }
        let kind = entry.file_type().map_err(|e| e.to_string())?;
        if kind.is_dir() {
            read_files(&entry.path(), &path, files, size)?;
        } else if kind.is_file() {
            let mut data = Vec::new();
            let file = fs::File::open(entry.path()).map_err(|e| format!("{path}: {e}"))?;
            let runnable = file.metadata().is_ok_and(|m| m.permissions().mode() & 0o111 != 0);
            file.take(MAX_SIZE + 1).read_to_end(&mut data).map_err(|e| format!("{path}: {e}"))?;
            *size += data.len() as u64;
            if *size > MAX_SIZE || files.len() >= MAX_FILES {
                return Err(format!("it's too big: at most {} MB and {MAX_FILES} files", MAX_SIZE >> 20));
            }
            files.push(File { path, data, runnable });
        } else {
            return Err(format!("{path} is a link or something else that isn't a file"));
        }
    }
    Ok(())
}

/// The keys at the top of a `SKILL.md`. It's a small part of YAML: plain and quoted text, and text over several lines.
fn front_matter(text: &str) -> Option<Vec<(String, String)>> {
    let mut lines = text.trim_start_matches('\u{feff}').lines();
    if lines.next()?.trim_end() != "---" {
        return None;
    }
    let mut out: Vec<(String, String)> = Vec::new();
    for line in lines {
        if line.trim_end() == "---" {
            for (_, value) in &mut out {
                *value = unquote(value.trim());
            }
            return Some(out);
        }
        if line.starts_with([' ', '\t']) {
            if let Some((_, value)) = out.last_mut() {
                value.push(' ');
                value.push_str(line.trim());
            }
        } else if let Some((key, value)) = line.split_once(':') {
            let value = value.trim();
            let block = matches!(value, "|" | ">" | "|-" | ">-" | "|+" | ">+");
            out.push((key.trim().to_lowercase(), if block { String::new() } else { value.into() }));
        }
    }
    None
}

fn unquote(value: &str) -> String {
    if let Some(inner) = value.strip_prefix('"').and_then(|v| v.strip_suffix('"')) {
        return inner.replace("\\\"", "\"").replace("\\\\", "\\");
    }
    value.strip_prefix('\'').and_then(|v| v.strip_suffix('\'')).map_or(value.into(), |v| v.replace("''", "'"))
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::library::tests::Temp;

    #[test]
    fn a_skill_is_read_and_written_whole() {
        let temp = Temp::new();
        let text = "---\nname: pdf-tools\ndescription: >\n  Work with \"PDF\" files:\n  split and join\nlicense: 'It''s free'\nmetadata:\n  x: y\n---\n# Hi\n";
        temp.write("a/SKILL.md", text);
        temp.write("a/scripts/deep/run", "#!/bin/sh\n");
        let skill = Skill::read(&temp.0.join("a")).unwrap();
        assert_eq!((skill.name.as_str(), skill.description.as_str()), ("pdf-tools", "Work with \"PDF\" files: split and join"));
        assert_eq!(skill.licence.as_deref(), Some("It's free"));
        assert_eq!(
            skill.files.iter().map(|f| (f.path.as_str(), f.is_script())).collect::<Vec<_>>(),
            [("SKILL.md", false), ("scripts/deep/run", true)]
        );
        let copy = temp.0.join("copy");
        skill.write(&copy, true).unwrap();
        assert_eq!(Skill::read(&copy).unwrap(), skill);
        assert!(fs::write(copy.join("SKILL.md"), "x").is_err() && fs::write(copy.join("scripts/new"), "x").is_err(), "it's locked");
        remove(&copy).unwrap();
        assert!(!copy.exists());
    }

    #[test]
    fn a_licence_that_only_points_to_a_file_gets_its_title() {
        let temp = Temp::new();
        temp.write("a/SKILL.md", "---\nname: a\ndescription: d\nlicense: Complete terms in LICENSE.txt\n---\n");
        temp.write("a/LICENSE.txt", "\n   Apache License\n Version 2.0\n");
        assert_eq!(Skill::read(&temp.0.join("a")).unwrap().licence.unwrap(), "Apache License (Complete terms in LICENSE.txt)");
    }

    #[test]
    fn what_is_not_a_proper_skill_is_refused() {
        let temp = Temp::new();
        let head = |name: &str| format!("---\nname: {name}\ndescription: d\n---\n");
        for (i, (text, want)) in [
            ("no front matter".to_string(), "doesn't start with"),
            ("---\nname: x\n".to_string(), "doesn't start with"),
            ("---\nname: x\n---\n".to_string(), "no description"),
            (head("../up"), "its name must"),
            (head("Big Name"), "its name must"),
            (head("a--b"), "its name must"),
        ]
        .into_iter()
        .enumerate()
        {
            temp.write(&format!("{i}/SKILL.md"), &text);
            let error = Skill::read(&temp.0.join(i.to_string())).unwrap_err();
            assert!(error.contains(want), "{text}: {error}");
        }
        temp.write("link/SKILL.md", &head("link"));
        std::os::unix::fs::symlink("/etc/passwd", temp.0.join("link/data")).unwrap();
        assert!(Skill::read(&temp.0.join("link")).unwrap_err().contains("link"));
        assert!(Skill::read(&temp.0).unwrap_err().contains("no SKILL.md"));
    }
}
