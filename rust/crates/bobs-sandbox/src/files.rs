//! Finding the files in a project that need special care.

use std::fs;
use std::io;
use std::path::{Path, PathBuf};

const SKIP: &[&str] = &["node_modules", ".venv", "__pycache__"];
const MAX_FILES: usize = 50_000;

/// Every `.git` in the project, because it can hold more than one repo.
pub fn git_folders(project: &Path) -> io::Result<Vec<PathBuf>> {
    let mut found = Vec::new();
    walk(project, &mut |path, name, _| {
        let git = name == ".git";
        if git {
            found.push(path.to_path_buf());
        }
        Ok(!git)
    })?;
    found.sort();
    Ok(found)
}

/// Files that usually hold secrets.
pub fn secrets(project: &Path) -> io::Result<Vec<PathBuf>> {
    let (mut found, mut seen) = (Vec::new(), 0);
    walk(project, &mut |path, name, is_dir| {
        seen += 1;
        if seen > MAX_FILES {
            return Err(io::Error::other("the project has too many files to check them all for secrets"));
        }
        let in_git = path.components().any(|c| c.as_os_str() == ".git");
        if !is_dir && (is_secret(name) || in_git && name == "config") {
            found.push(path.to_path_buf());
        }
        Ok(true)
    })?;
    Ok(found)
}

fn is_secret(name: &str) -> bool {
    let name = name.to_ascii_lowercase();
    matches!(name.as_str(), ".env" | ".netrc" | ".npmrc" | ".pypirc" | "credentials.json")
        || [".env.", "id_rsa", "id_ed25519", "id_ecdsa"].iter().any(|s| name.starts_with(s))
        || [".pem", ".key", ".p12", ".kdbx"].iter().any(|s| name.ends_with(s))
}

/// Visit everything without following links. `visit` says whether to go into a folder.
fn walk(dir: &Path, visit: &mut dyn FnMut(&Path, &str, bool) -> io::Result<bool>) -> io::Result<()> {
    for entry in fs::read_dir(dir)? {
        let entry = entry?;
        let kind = entry.file_type()?;
        if kind.is_symlink() {
            continue;
        }
        let (path, name) = (entry.path(), entry.file_name());
        let name = name.to_string_lossy();
        let into = visit(&path, &name, kind.is_dir())?;
        if kind.is_dir() && into && !SKIP.contains(&&*name) {
            match walk(&path, visit) {
                Err(e) if e.kind() == io::ErrorKind::PermissionDenied || e.kind() == io::ErrorKind::NotFound => {}
                other => other?,
            }
        }
    }
    Ok(())
}
