//! Finding skills in a folder, or getting them from a git address.

use crate::skill::remove;
use std::fs;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::thread;
use std::time::{Duration, Instant};

const TIME: Duration = Duration::from_secs(50);
const DEEP: usize = 6;
const MOST: usize = 500;

/// The folders below `top`, or `top` itself, that have a `SKILL.md`.
pub fn find(top: &Path) -> Vec<PathBuf> {
    let mut found = Vec::new();
    look(top, DEEP, &mut found);
    found.sort();
    found
}

fn look(folder: &Path, deep: usize, found: &mut Vec<PathBuf>) {
    if folder.join("SKILL.md").is_file() {
        return found.push(folder.into());
    }
    if deep == 0 || found.len() >= MOST {
        return;
    }
    for entry in fs::read_dir(folder).into_iter().flatten().flatten() {
        let name = entry.file_name().to_string_lossy().into_owned();
        // Where agents keep their skills. Other hidden folders are caches and deleted things.
        let hidden = name.starts_with('.') && !matches!(name.as_str(), ".claude" | ".codex" | ".agents" | ".system");
        if entry.file_type().is_ok_and(|t| t.is_dir()) && !hidden && name != "node_modules" {
            look(&entry.path(), deep - 1, found);
        }
    }
}

/// Where Claude Code, Codex and others keep the skills that are installed for you.
pub fn installed() -> Vec<PathBuf> {
    let home = std::env::home_dir().unwrap_or_default();
    [".claude/skills", ".codex/skills", ".agents/skills"].iter().flat_map(|p| find(&home.join(p))).collect()
}

#[derive(Debug, PartialEq)]
struct Address {
    repo: String,
    branch: Option<String>,
    below: String,
}

pub fn is_address(text: &str) -> bool {
    ["https://", "ssh://", "git@"].iter().any(|s| text.starts_with(s))
}

/// A repo, or a folder in one as GitHub's pages show it: `https://github.com/who/what/tree/main/skills/x`.
fn address(text: &str) -> Address {
    let text = text.trim_end_matches('/');
    if let Some((repo, rest)) = text.split_once("/tree/").or(text.split_once("/blob/")) {
        let (branch, below) = rest.split_once('/').unwrap_or((rest, ""));
        let below = below.strip_suffix("SKILL.md").unwrap_or(below).trim_matches('/');
        return Address { repo: repo.trim_end_matches("/-").into(), branch: Some(branch.into()), below: below.into() };
    }
    Address { repo: text.into(), branch: None, below: String::new() }
}

/// Get a copy into `to`, which is replaced. Returns the folder that was asked for.
pub fn fetch(text: &str, to: &Path) -> Result<PathBuf, String> {
    let from = address(text);
    if from.below.split('/').any(|p| p == "..") {
        return Err("that address isn't right".into());
    }
    remove(to).map_err(|e| e.to_string())?;
    let mut git = Command::new("git");
    // Nothing that comes with the repo may run, and git may not ask anything.
    git.args(["-c", "core.hooksPath=/dev/null", "clone", "--quiet", "--depth", "1", "--single-branch", "--no-recurse-submodules"]);
    if let Some(branch) = &from.branch {
        git.arg(format!("--branch={branch}"));
    }
    git.arg("--").arg(&from.repo).arg(to);
    git.env("GIT_TERMINAL_PROMPT", "0").env("GIT_ALLOW_PROTOCOL", "https:ssh").env("GIT_LFS_SKIP_SMUDGE", "1");
    git.env("GIT_SSH_COMMAND", "ssh -o BatchMode=yes");
    let started = git.stdin(Stdio::null()).stdout(Stdio::null()).stderr(Stdio::null()).spawn();
    let mut child = started.map_err(|e| format!("git couldn't start: {e}"))?;
    let end = Instant::now() + TIME;
    loop {
        match child.try_wait() {
            Ok(Some(status)) if status.success() => break,
            Ok(None) if Instant::now() < end => thread::sleep(Duration::from_millis(30)),
            other => {
                let _ = child.kill();
                let _ = child.wait();
                let slow = matches!(other, Ok(None));
                let why = if slow { "it took too long" } else { "is the address right, and can you open it without a password?" };
                return Err(format!("couldn't get {}: {why}", from.repo));
            }
        }
    }
    let folder = to.join(&from.below);
    if folder.is_dir() { Ok(folder) } else { Err(format!("there's no folder {} there", from.below)) }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::library::tests::Temp;
    use crate::skill::Skill;

    #[test]
    fn addresses_are_taken_apart() {
        let want = |repo: &str, branch: Option<&str>, below: &str| Address {
            repo: repo.into(),
            branch: branch.map(Into::into),
            below: below.into(),
        };
        assert_eq!(address("https://github.com/a/b/"), want("https://github.com/a/b", None, ""));
        assert_eq!(address("https://github.com/a/b/tree/main/skills/x"), want("https://github.com/a/b", Some("main"), "skills/x"));
        assert_eq!(address("https://github.com/a/b/blob/v2/x/SKILL.md"), want("https://github.com/a/b", Some("v2"), "x"));
        assert!(is_address("git@github.com:a/b.git") && !is_address("/home/x") && !is_address("file:///x") && !is_address("ext::sh -c x"));
    }

    #[test]
    fn skills_are_found_but_not_in_caches_or_inside_each_other() {
        let temp = Temp::new();
        for path in ["a", "a/inner", "deep/er/b", ".claude/skills/c", ".trash/d", "node_modules/e"] {
            temp.write(&format!("{path}/SKILL.md"), "");
        }
        let found: Vec<_> = find(&temp.0).iter().map(|p| p.strip_prefix(&temp.0).unwrap().display().to_string()).collect();
        assert_eq!(found, [".claude/skills/c", "a", "deep/er/b"]);
        assert!(Skill::read(&temp.0.join("a")).is_err());
    }
}
