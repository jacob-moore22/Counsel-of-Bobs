//! Append-only files for chats, jobs and events, with in-memory indexes. Everything is a plain file you can read.

mod events;
mod paths;
mod socket;

pub use events::EventLog;
pub use paths::Paths;
pub use socket::{connect, listen};

use bobs_proto::{json, serde};
use std::fs::{self, File, OpenOptions};
use std::io::{self, ErrorKind, Write};
use std::os::unix::fs::{DirBuilderExt, OpenOptionsExt};
use std::path::Path;
use std::sync::atomic::{AtomicU64, Ordering};

/// Make a folder, and any above it, that only the owner can open.
pub fn make_dir(path: &Path) -> io::Result<()> {
    fs::DirBuilder::new().recursive(true).mode(0o700).create(path)
}

/// Replace a whole file in one move, so nobody ever reads half of it. Only the owner can read it.
pub fn write_whole(path: &Path, data: &[u8]) -> io::Result<()> {
    static COUNT: AtomicU64 = AtomicU64::new(0);
    let dir = path.parent().ok_or(ErrorKind::InvalidInput)?;
    make_dir(dir)?;
    let tmp = dir.join(format!(".tmp-{}-{}", std::process::id(), COUNT.fetch_add(1, Ordering::Relaxed)));
    let done = (|| {
        let mut file = OpenOptions::new().write(true).create_new(true).mode(0o600).open(&tmp)?;
        file.write_all(data)?;
        file.sync_all()?;
        fs::rename(&tmp, path)?;
        File::open(dir)?.sync_all()
    })();
    if done.is_err() {
        let _ = fs::remove_file(&tmp);
    }
    done
}

/// Read a JSON file. `None` if it isn't there; a broken one is an error, so it's never quietly replaced.
pub fn read_json<T: serde::de::DeserializeOwned>(path: &Path) -> io::Result<Option<T>> {
    let data = match fs::read(path) {
        Ok(data) => data,
        Err(e) if e.kind() == ErrorKind::NotFound => return Ok(None),
        Err(e) => return Err(e),
    };
    json::from_slice(&data)
        .map(Some)
        .map_err(|e| io::Error::new(ErrorKind::InvalidData, format!("{} has a mistake in it: {e}", path.display())))
}

pub fn write_json<T: serde::Serialize>(path: &Path, value: &T) -> io::Result<()> {
    let mut data = json::to_vec_pretty(value)?;
    data.push(b'\n');
    write_whole(path, &data)
}

#[cfg(test)]
pub(crate) mod tests {
    use super::*;
    use std::os::unix::fs::PermissionsExt;
    use std::path::PathBuf;

    /// A folder of its own for one test, removed afterwards.
    pub struct Temp(pub PathBuf);

    impl Temp {
        pub fn new() -> Self {
            static COUNT: AtomicU64 = AtomicU64::new(0);
            let n = COUNT.fetch_add(1, Ordering::Relaxed);
            let dir = std::env::temp_dir().join(format!("bobs-store-{}-{n}", std::process::id()));
            make_dir(&dir).unwrap();
            Temp(dir)
        }
    }

    impl Drop for Temp {
        fn drop(&mut self) {
            let _ = fs::remove_dir_all(&self.0);
        }
    }

    #[test]
    fn files_are_private_and_replaced_whole() {
        let temp = Temp::new();
        let path = temp.0.join("deep/er/x.json");
        assert_eq!(read_json::<Vec<u32>>(&path).unwrap(), None);
        write_json(&path, &vec![1, 2]).unwrap();
        write_json(&path, &vec![3]).unwrap();
        assert_eq!(read_json::<Vec<u32>>(&path).unwrap(), Some(vec![3]));
        assert_eq!(fs::metadata(&path).unwrap().permissions().mode() & 0o777, 0o600);
        assert_eq!(fs::metadata(path.parent().unwrap()).unwrap().permissions().mode() & 0o777, 0o700);
        assert_eq!(fs::read_dir(path.parent().unwrap()).unwrap().count(), 1, "no temporary files stay behind");
    }

    #[test]
    fn a_broken_file_is_an_error_not_an_empty_one() {
        let temp = Temp::new();
        let path = temp.0.join("x.json");
        fs::write(&path, "[1, 2").unwrap();
        assert!(read_json::<Vec<u32>>(&path).unwrap_err().to_string().contains("mistake"));
    }
}
