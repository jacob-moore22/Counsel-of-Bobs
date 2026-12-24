//! Unix sockets at any path. The system only takes about 100 bytes, which a long home folder can exceed, so these go
//! through an open folder instead: `/proc/self/fd/7/daemon.sock`.

use std::fs::File;
use std::io;
use std::os::fd::AsRawFd;
use std::os::unix::net::{UnixListener, UnixStream};
use std::path::{Path, PathBuf};

fn short(path: &Path) -> io::Result<(File, PathBuf)> {
    let (dir, name) = path.parent().zip(path.file_name()).ok_or(io::ErrorKind::InvalidInput)?;
    let dir = File::open(dir)?;
    let short = Path::new("/proc/self/fd").join(dir.as_raw_fd().to_string()).join(name);
    Ok((dir, short)) // the folder must stay open while the path is used
}

pub fn listen(path: &Path) -> io::Result<UnixListener> {
    let (_open, path) = short(path)?;
    UnixListener::bind(path)
}

pub fn connect(path: &Path) -> io::Result<UnixStream> {
    let (_open, path) = short(path)?;
    UnixStream::connect(path)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::make_dir;
    use crate::tests::Temp;

    #[test]
    fn long_paths_work() {
        let temp = Temp::new();
        let path = temp.0.join("x".repeat(150)).join("s");
        assert_eq!(connect(&path).unwrap_err().kind(), io::ErrorKind::NotFound);
        make_dir(path.parent().unwrap()).unwrap();
        assert_eq!(connect(&path).unwrap_err().kind(), io::ErrorKind::NotFound);
        let listener = listen(&path).unwrap();
        connect(&path).unwrap();
        drop(listener);
        assert_eq!(connect(&path).unwrap_err().kind(), io::ErrorKind::ConnectionRefused);
    }
}
