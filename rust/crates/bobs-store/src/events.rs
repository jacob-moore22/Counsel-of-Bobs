use crate::make_dir;
use bobs_proto::{Event, JobId, RunId, What, json};
use std::collections::BTreeMap;
use std::fs::{File, OpenOptions};
use std::io::{self, BufRead, BufReader, Write};
use std::os::unix::fs::{FileExt, OpenOptionsExt};
use std::path::Path;
use std::time::{SystemTime, UNIX_EPOCH};

/// A project's events: one line of JSON each, only ever added to.
///
/// The file is the record; the index in memory only says where each event is. A crash can leave half a line at the end,
/// which is dropped when the file is opened again.
pub struct EventLog {
    file: File,
    index: Vec<Entry>,
    next_seq: u64,
    end: u64,
    damaged: usize,
}

struct Entry {
    seq: u64,
    run: RunId,
    at: u64,
    len: usize,
}

impl EventLog {
    /// `each` gets every event that's stored, so whoever opens the log can work out where things stand.
    pub fn open(path: &Path, mut each: impl FnMut(&Event)) -> io::Result<Self> {
        make_dir(path.parent().ok_or(io::ErrorKind::InvalidInput)?)?;
        let file = OpenOptions::new().read(true).append(true).create(true).mode(0o600).open(path)?;
        let mut log = EventLog { file, index: Vec::new(), next_seq: 1, end: 0, damaged: 0 };
        let mut reader = BufReader::new(log.file.try_clone()?);
        let mut line = Vec::new();
        loop {
            line.clear();
            if reader.read_until(b'\n', &mut line)? == 0 {
                break;
            }
            if line.last() != Some(&b'\n') {
                log.file.set_len(log.end)?;
                break;
            }
            let (at, len) = (log.end, line.len());
            log.end += len as u64;
            // Numbers must keep going up, or "everything after this one" would miss some.
            match json::from_slice::<Event>(&line) {
                Ok(e) if e.seq >= log.next_seq => {
                    log.next_seq = e.seq + 1;
                    each(&e);
                    log.index.push(Entry { seq: e.seq, run: e.run, at, len });
                }
                _ => log.damaged += 1,
            }
        }
        Ok(log)
    }

    /// Lines that couldn't be read and were left alone.
    pub fn damaged(&self) -> usize {
        self.damaged
    }

    pub fn last_seq(&self) -> u64 {
        self.next_seq - 1
    }

    /// Give something that happened its number and time, and store it if its kind is kept.
    pub fn add(&mut self, run: RunId, agent: &str, everyone: bool, what: What) -> io::Result<Event> {
        self.add_for(run, agent, everyone, None, what)
    }

    /// The same, for a job.
    pub fn add_for(&mut self, run: RunId, agent: &str, everyone: bool, job: Option<JobId>, what: What) -> io::Result<Event> {
        let time = SystemTime::now().duration_since(UNIX_EPOCH).map_or(0, |d| d.as_millis() as u64);
        let event = Event { seq: self.next_seq, time, run, agent: agent.to_string(), everyone, job, what };
        if event.what.is_stored() {
            let mut line = json::to_vec(&event)?;
            line.push(b'\n');
            if let Err(e) = self.file.write_all(&line) {
                let _ = self.file.set_len(self.end); // half a line would spoil the next one
                return Err(e);
            }
            self.index.push(Entry { seq: event.seq, run, at: self.end, len: line.len() });
            self.end += line.len() as u64;
            if matches!(event.what, What::Asked { .. } | What::Ended { .. }) {
                self.file.sync_data()?;
            }
        }
        self.next_seq += 1;
        Ok(event)
    }

    /// Up to `limit` stored events after `after` and up to `last`, of one run or of all.
    pub fn read(&self, after: u64, last: u64, run: Option<RunId>, limit: usize) -> io::Result<Vec<Event>> {
        let from = self.index.partition_point(|e| e.seq <= after);
        self.index[from..]
            .iter()
            .take_while(|e| e.seq <= last)
            .filter(|e| run.is_none_or(|r| r == e.run))
            .take(limit)
            .map(|e| {
                let mut line = vec![0; e.len];
                self.file.read_exact_at(&mut line, e.at)?;
                Ok(json::from_slice(&line)?)
            })
            .collect()
    }

    /// Where to start reading for the latest `count` stored events.
    pub fn before_latest(&self, count: usize) -> u64 {
        self.index.len().checked_sub(count + 1).map_or(0, |i| self.index[i].seq)
    }

    pub fn next_run(&self) -> RunId {
        self.index.iter().map(|e| e.run).max().unwrap_or(0) + 1
    }

    /// The last event of each run that never ended. After a restart, nobody is working on these any more.
    pub fn unfinished(&self) -> io::Result<Vec<Event>> {
        let last: BTreeMap<RunId, &Entry> = self.index.iter().filter(|e| e.run != 0).map(|e| (e.run, e)).collect();
        let mut out = Vec::new();
        for e in last.into_values() {
            let event = self.read(e.seq - 1, e.seq, None, 1)?.remove(0);
            if !matches!(event.what, What::Ended { .. }) {
                out.push(event);
            }
        }
        Ok(out)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::tests::Temp;
    use bobs_proto::EndState;
    use std::fs;

    fn open(path: &Path) -> EventLog {
        EventLog::open(path, |_| ()).unwrap()
    }

    fn text(t: &str) -> What {
        What::Text { text: t.into() }
    }

    fn all(log: &EventLog) -> Vec<u64> {
        log.read(0, u64::MAX, None, usize::MAX).unwrap().iter().map(|e| e.seq).collect()
    }

    #[test]
    fn events_come_back_after_reopening() {
        let temp = Temp::new();
        let path = temp.0.join("p/events.jsonl");
        let mut log = open(&path);
        log.add(1, "qwen", false, text("one")).unwrap();
        log.add(1, "qwen", false, What::Thinking { text: "hm".into() }).unwrap();
        log.add(2, "bob", false, text("two")).unwrap();
        for log in [&log, &open(&path)] {
            assert_eq!(all(log), [1, 3], "thinking gets a number but isn't stored");
            assert_eq!(log.read(1, 3, None, 9).unwrap()[0].what, text("two"));
            assert_eq!(log.read(0, 3, Some(1), 9).unwrap().len(), 1);
            assert_eq!(log.read(0, 2, None, 9).unwrap().len(), 1);
            assert_eq!(log.next_run(), 3);
            assert_eq!((log.before_latest(1), log.before_latest(2), log.before_latest(9)), (1, 0, 0));
        }
        assert!(!fs::read_to_string(&path).unwrap().contains("hm"));
    }

    #[test]
    fn a_crash_at_any_byte_loses_only_the_last_event() {
        let temp = Temp::new();
        let path = temp.0.join("events.jsonl");
        let mut log = open(&path);
        log.add(1, "qwen", false, text("first")).unwrap();
        let keep = fs::metadata(&path).unwrap().len() as usize;
        log.add(1, "qwen", false, text("sécond\nline")).unwrap();
        let full = fs::read(&path).unwrap();
        for cut in keep..full.len() {
            fs::write(&path, &full[..cut]).unwrap();
            let mut log = open(&path);
            assert_eq!(all(&log), [1], "cut at {cut}");
            log.add(1, "qwen", false, text("again")).unwrap();
            let log = open(&path);
            assert_eq!((all(&log), log.damaged()), (vec![1, 2], 0), "cut at {cut}");
        }
    }

    #[test]
    fn a_damaged_line_is_skipped_and_counted() {
        let temp = Temp::new();
        let path = temp.0.join("events.jsonl");
        let mut log = open(&path);
        log.add(1, "qwen", false, text("one")).unwrap();
        let line = fs::read(&path).unwrap();
        let mut data = line.clone();
        data.extend(b"\xff\x00garbage\n{}\n");
        data.extend(&line); // a repeated number is as useless as garbage
        fs::write(&path, data).unwrap();
        let mut log = open(&path);
        assert_eq!(log.damaged(), 3);
        log.add(1, "qwen", false, text("two")).unwrap();
        assert_eq!(all(&log), [1, 2]);
    }

    #[test]
    fn unfinished_runs_are_found() {
        let temp = Temp::new();
        let mut log = open(&temp.0.join("e"));
        log.add(1, "qwen", false, text("x")).unwrap();
        log.add(2, "bob", false, text("x")).unwrap();
        log.add(1, "qwen", false, What::Ended { state: EndState::Done, text: String::new() }).unwrap();
        assert_eq!(log.unfinished().unwrap().iter().map(|e| (e.run, e.agent.as_str())).collect::<Vec<_>>(), [(2, "bob")]);
    }
}
