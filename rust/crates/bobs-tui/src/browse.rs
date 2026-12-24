//! Choosing a folder.

use std::path::{Path, PathBuf};

#[derive(Default)]
pub struct Browser {
    pub at: PathBuf,
    /// The folders in it, and whether each is a git repo.
    pub folders: Vec<(String, bool)>,
    pub row: usize,
}

#[derive(Debug, PartialEq)]
pub enum Row<'a> {
    Use,
    Up,
    Folder(&'a str, bool),
}

impl Browser {
    pub fn open(at: &Path) -> Result<Self, String> {
        let all = std::fs::read_dir(at).map_err(|e| format!("{}: {e}", at.display()))?;
        let folder = |entry: std::fs::DirEntry| {
            let name = entry.file_name().into_string().ok().filter(|n| !n.starts_with('.'))?;
            let path = entry.path();
            path.is_dir().then(|| (name, path.join(".git").exists()))
        };
        let mut folders: Vec<_> = all.flatten().filter_map(folder).collect();
        folders.sort_by_key(|(name, _)| name.to_lowercase());
        Ok(Browser { at: at.into(), folders, row: 0 })
    }

    pub fn rows(&self) -> Vec<Row<'_>> {
        let up = self.at.parent().is_some().then_some(Row::Up);
        [Row::Use].into_iter().chain(up).chain(self.folders.iter().map(|(name, git)| Row::Folder(name, *git))).collect()
    }

    /// Go into the folder of a row, or up. False if the row is this folder itself.
    pub fn enter(&mut self) -> Result<bool, String> {
        let to = match self.rows().get(self.row) {
            Some(Row::Up) => return self.up().map(|()| true),
            Some(Row::Folder(name, _)) => self.at.join(name),
            _ => return Ok(false),
        };
        *self = Self::open(&to)?;
        Ok(true)
    }

    /// Go up, with the folder you came from highlighted.
    pub fn up(&mut self) -> Result<(), String> {
        let Some(parent) = self.at.parent() else { return Ok(()) };
        let mut new = Self::open(parent)?;
        let from = self.at.file_name().and_then(|n| n.to_str());
        new.row = new.rows().iter().position(|r| matches!(r, Row::Folder(name, _) if Some(*name) == from)).unwrap_or(0);
        *self = new;
        Ok(())
    }

    /// The next folder that starts with a letter.
    pub fn jump(&mut self, to: char) {
        let rows = self.rows();
        let starts = |r: &Row| matches!(r, Row::Folder(name, _) if name.to_lowercase().starts_with(to.to_ascii_lowercase()));
        let next = (1..=rows.len()).map(|i| (self.row + i) % rows.len()).find(|i| starts(&rows[*i]));
        self.row = next.unwrap_or(self.row);
    }
}
