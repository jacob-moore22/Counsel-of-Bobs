//! Talks to the daemon, and starts it when it isn't running.

use crate::{daemon, service};
use bobs_http::read_line;
use bobs_proto::{PROTOCOL, Reply, Request, json};
use bobs_store::{Paths, connect, make_dir};
use std::fs::OpenOptions;
use std::io::{BufReader, ErrorKind, Write};
use std::os::unix::fs::OpenOptionsExt;
use std::os::unix::net::UnixStream;
use std::os::unix::process::CommandExt;
use std::process::{Command, Stdio};
use std::thread;
use std::time::{Duration, Instant};

const MAX_REPLY: usize = 64 << 20;

#[derive(Clone)]
pub struct Client {
    paths: Paths,
}

/// The daemon that's there now.
struct Running {
    protocol: u64,
    build: String,
    idle: bool,
}

/// The answers to one request, as they come.
pub struct Replies(BufReader<UnixStream>);

impl Iterator for Replies {
    type Item = Result<Reply, String>;

    fn next(&mut self) -> Option<Self::Item> {
        let line = read_line(&mut self.0, MAX_REPLY).map_err(|e| format!("lost the daemon: {e}")).transpose()?;
        Some(line.and_then(|l| json::from_slice(&l).map_err(|e| format!("didn't understand the daemon: {e}"))).and_then(|r| match r {
            Reply::Error { message } => Err(message),
            other => Ok(other),
        }))
    }
}

impl Client {
    /// Connect, starting the daemon first if need be. A daemon from an older build is replaced if it's idle.
    pub fn start(paths: Paths) -> Result<Self, String> {
        let client = Client { paths };
        let mut again = false;
        if let Some(found) = client.status()? {
            if found.build == daemon::build() {
                return Ok(client);
            }
            if !found.idle && found.protocol != u64::from(PROTOCOL) {
                return Err("an older daemon is still working, and this version can't talk to it. Try again when it's done, \
                            or stop its work with `bobs shutdown`"
                    .into());
            }
            if !found.idle {
                eprintln!("(The daemon is from another build of bobs, and still working. It's replaced once it's idle.)");
                return Ok(client);
            }
            client.ask(&Request::Shutdown)?;
            again = true;
        }
        let log = client.paths.daemon_log();
        let spawn = || {
            make_dir(&client.paths.data)?;
            let out = OpenOptions::new().append(true).create(true).mode(0o600).open(&log)?;
            // A process group of its own, so Ctrl-C here doesn't reach it.
            Command::new(std::env::current_exe()?)
                .arg("daemon")
                .current_dir("/")
                .process_group(0)
                .stdin(Stdio::null())
                .stdout(out.try_clone()?)
                .stderr(out)
                .spawn()
        };
        if !service::start(again) {
            spawn().map_err(|e| format!("couldn't start the daemon: {e}"))?;
        }
        let end = Instant::now() + Duration::from_secs(5);
        while Instant::now() < end {
            if client.status()?.is_some() {
                return Ok(client);
            }
            thread::sleep(Duration::from_millis(5));
        }
        Err(format!("the daemon didn't start; {} says why", log.display()))
    }

    /// Connect only if the daemon is there.
    pub fn existing(paths: Paths) -> Result<Option<Self>, String> {
        let client = Client { paths };
        match connect(&client.paths.socket()) {
            Err(e) if matches!(e.kind(), ErrorKind::NotFound | ErrorKind::ConnectionRefused) => Ok(None),
            Err(e) => Err(format!("couldn't reach the daemon: {e}")),
            Ok(_) => Ok(Some(client)),
        }
    }

    /// What's running, if anything is. It can be any version, so this reads no more of the answer than it needs.
    fn status(&self) -> Result<Option<Running>, String> {
        match connect(&self.paths.socket()) {
            Err(e) if matches!(e.kind(), ErrorKind::NotFound | ErrorKind::ConnectionRefused) => return Ok(None),
            Err(e) => return Err(format!("couldn't reach the daemon: {e}")),
            Ok(_) => {}
        }
        let Replies(mut answer) = self.stream(&Request::Status)?;
        let line = read_line(&mut answer, MAX_REPLY).map_err(|e| format!("lost the daemon: {e}"))?.unwrap_or_default();
        let status: json::Value = json::from_slice(&line).unwrap_or_default();
        let (Some(protocol), Some(running)) = (status["protocol"].as_u64(), status["running"].as_array()) else {
            return Err("the daemon gave an answer that makes no sense. `bobs shutdown` stops it".into());
        };
        Ok(Some(Running { protocol, build: status["build"].as_str().unwrap_or_default().into(), idle: running.is_empty() }))
    }

    pub fn stream(&self, request: &Request) -> Result<Replies, String> {
        let send = || {
            let mut stream = connect(&self.paths.socket())?;
            stream.set_read_timeout(Some(Duration::from_secs(60)))?; // it says `Alive` far more often than that
            let mut line = json::to_vec(request)?;
            line.push(b'\n');
            stream.write_all(&line)?;
            Ok::<_, std::io::Error>(stream)
        };
        Ok(Replies(BufReader::new(send().map_err(|e| format!("couldn't reach the daemon: {e}"))?)))
    }

    /// A request with one answer.
    pub fn ask(&self, request: &Request) -> Result<Reply, String> {
        self.stream(request)?.next().unwrap_or_else(|| Err("the daemon hung up without an answer".into()))
    }
}
