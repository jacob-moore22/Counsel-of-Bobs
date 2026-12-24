use crate::Sandbox;
use bobs_proto::Stop;
use std::collections::VecDeque;
use std::ffi::OsStr;
use std::io::{self, Read, Write};
use std::process::{Command, Stdio};
use std::sync::mpsc::{SyncSender, sync_channel};
use std::thread;
use std::time::{Duration, Instant};

#[derive(Clone, Copy, Debug)]
pub struct Limits {
    pub time: Duration,
    /// How much output to keep: the first half and the last half of it. The rest is dropped as it comes.
    pub keep: usize,
}

#[derive(Debug, PartialEq, Eq)]
pub struct Outcome {
    /// `None` if a signal ended it, which includes stopping it.
    pub code: Option<i32>,
    pub start: Vec<u8>,
    /// The end of the output, if some in between was dropped.
    pub rest: Option<Vec<u8>>,
    pub timed_out: bool,
    pub stopped: bool,
}

impl Outcome {
    pub fn ok(&self) -> bool {
        self.code == Some(0) && !self.timed_out && !self.stopped
    }

    pub fn text(&self) -> String {
        let start = String::from_utf8_lossy(&self.start);
        match &self.rest {
            None => start.into_owned(),
            Some(rest) => format!("{start}\n...[cut: print less]...\n{}", String::from_utf8_lossy(rest)),
        }
    }
}

enum Heard {
    Output(Vec<u8>),
    /// Nothing holds the output open any more.
    Closed,
    Stop,
}

impl Sandbox {
    /// Run a program in the project's folder. Its output and errors arrive together, in order, at `output`.
    /// When it ends, anything it left running in the background ends too.
    pub fn run<S: AsRef<OsStr>>(
        &self,
        command: &[S],
        input: &[u8],
        limits: Limits,
        stop: &Stop,
        output: &mut dyn FnMut(&[u8]),
    ) -> io::Result<Outcome> {
        let end = Instant::now() + limits.time;
        let (reader, writer) = io::pipe()?;
        let mut process = Command::new(&self.bwrap);
        process.args(self.arguments()?).arg("--").args(command).env_clear().envs(self.environment());
        process.current_dir("/").stdin(Stdio::piped()).stdout(writer.try_clone()?).stderr(writer);
        let mut child = process.spawn()?;
        drop(process); // it holds our copies of the pipe, which would keep it open for ever

        let (tell, heard) = sync_channel(16);
        let for_stop = tell.clone();
        // On its own thread, because the channel may be full and whoever calls stop shouldn't have to wait.
        let _hook = stop.on_stop(move || drop(thread::spawn(move || for_stop.send(Heard::Stop))));
        thread::spawn(move || pump(reader, &tell));
        let (stdin, input) = (child.stdin.take(), input.to_vec());
        thread::spawn(move || stdin.map(|mut to| to.write_all(&input)));

        let mut kept = Kept::new(limits.keep);
        let (mut open, mut timed_out, mut stopped) = (true, false, false);
        let status = loop {
            let left = end.saturating_duration_since(Instant::now());
            if left.is_zero() || stopped {
                timed_out = !stopped;
                child.kill()?; // everything in the sandbox goes with it
                break child.wait()?;
            }
            // A program can close its output and carry on, so from then on ask whether it's still there.
            if !open && let Some(status) = child.try_wait()? {
                break status;
            }
            match heard.recv_timeout(if open { left } else { left.min(Duration::from_millis(5)) }) {
                Ok(Heard::Output(data)) => {
                    output(&data);
                    kept.add(&data);
                }
                Ok(Heard::Closed) => open = false,
                Ok(Heard::Stop) => stopped = true,
                Err(_) => {}
            }
        };
        let (start, rest) = kept.finish();
        Ok(Outcome { code: status.code(), start, rest, timed_out, stopped })
    }
}

fn pump(mut from: impl Read, to: &SyncSender<Heard>) {
    let mut buffer = [0; 8192];
    loop {
        match from.read(&mut buffer) {
            Err(e) if e.kind() == io::ErrorKind::Interrupted => {}
            Ok(0) | Err(_) => return drop(to.send(Heard::Closed)),
            Ok(n) if to.send(Heard::Output(buffer[..n].to_vec())).is_err() => return,
            Ok(_) => {}
        }
    }
}

/// The first and last part of some output.
struct Kept {
    half: usize,
    start: Vec<u8>,
    end: VecDeque<u8>,
    dropped: bool,
}

impl Kept {
    fn new(keep: usize) -> Self {
        Kept { half: keep / 2, start: Vec::new(), end: VecDeque::new(), dropped: false }
    }

    fn add(&mut self, data: &[u8]) {
        let (first, more) = data.split_at(data.len().min(self.half - self.start.len()));
        self.start.extend(first);
        self.end.extend(more);
        if self.end.len() > self.half {
            self.end.drain(..self.end.len() - self.half);
            self.dropped = true;
        }
    }

    fn finish(mut self) -> (Vec<u8>, Option<Vec<u8>>) {
        if self.dropped {
            return (self.start, Some(self.end.into()));
        }
        self.start.extend(self.end);
        (self.start, None)
    }
}

#[cfg(test)]
mod tests {
    use super::Kept;

    #[test]
    fn keeps_the_start_and_the_end() {
        for size in [1, 3, 100] {
            let mut kept = Kept::new(10);
            let data: Vec<u8> = (0..30).collect();
            data.chunks(size).for_each(|c| kept.add(c));
            assert_eq!(kept.finish(), ((0..5).collect(), Some((25..30).collect())));
        }
        let mut kept = Kept::new(10);
        kept.add(&[7; 10]);
        assert_eq!(kept.finish(), (vec![7; 10], None));
    }
}
