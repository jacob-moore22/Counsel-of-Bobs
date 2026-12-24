//! The whole program: the real `bobs`, its daemon and the sandbox, with a pretend model server.

use bobs_http::{Limits, Request, Responder, Server};
use bobs_proto::json::{self, Value, json};
use std::fs;
use std::io::{BufRead, BufReader};
use std::path::PathBuf;
use std::process::{Command, Output, Stdio};
use std::sync::atomic::{AtomicU32, Ordering};
use std::time::{Duration, Instant};

struct Fixture {
    top: PathBuf,
    _server: Server,
}

impl Fixture {
    /// `answer` gets the text of the last message, and what it returns is streamed.
    fn new(answer: impl Fn(&str, Responder) + Send + Sync + 'static) -> Self {
        static COUNT: AtomicU32 = AtomicU32::new(0);
        let top = std::env::temp_dir().join(format!("bobs-system-{}-{}", std::process::id(), COUNT.fetch_add(1, Ordering::Relaxed)));
        fs::create_dir_all(top.join("shop/src")).unwrap();
        let server = Server::start("127.0.0.1:0".parse().unwrap(), Limits::default(), move |r: Request, to| {
            if r.method == "GET" {
                return to.send(200, "application/json", br#"{"data":[{"id":"pretend","max_model_len":32000}]}"#).unwrap();
            }
            let body: Value = json::from_slice(&r.body).unwrap();
            answer(body["messages"].as_array().unwrap().last().unwrap()["content"].as_str().unwrap(), to);
        });
        let server = server.unwrap();
        let f = Fixture { top, _server: server };
        let url = format!("http://{}/v1", f._server.address());
        f.ok(&["card", "add", "qwen", "--url", &url]);
        f.ok(&["project", "add", "."]);
        f
    }

    fn command(&self, arguments: &[&str]) -> Command {
        let mut c = Command::new(env!("CARGO_BIN_EXE_bobs"));
        c.args(arguments).env("BOBS_HOME", self.top.join("home")).current_dir(self.top.join("shop"));
        c
    }

    fn run(&self, arguments: &[&str]) -> Output {
        self.command(arguments).output().unwrap()
    }

    fn ok(&self, arguments: &[&str]) -> String {
        let done = self.run(arguments);
        assert!(done.status.success(), "{arguments:?}: {done:?}");
        String::from_utf8(done.stdout).unwrap()
    }

    fn fails(&self, arguments: &[&str]) -> String {
        let done = self.run(arguments);
        assert!(!done.status.success(), "{arguments:?} should fail: {done:?}");
        String::from_utf8(done.stderr).unwrap() + &String::from_utf8(done.stdout).unwrap()
    }

    fn wait_until_idle(&self) {
        let end = Instant::now() + Duration::from_secs(5);
        while !self.ok(&["status"]).contains("nothing") {
            assert!(Instant::now() < end, "it never finished");
            std::thread::sleep(Duration::from_millis(10));
        }
    }
}

impl Drop for Fixture {
    fn drop(&mut self) {
        let _ = self.run(&["shutdown"]);
        let _ = fs::remove_dir_all(&self.top);
    }
}

fn stream(to: Responder, deltas: &[Value]) {
    let mut to = to.stream(200, "text/event-stream").unwrap();
    for delta in deltas {
        let _ = to.write(format!("data: {}\n\n", json!({"choices": [{"delta": delta}]})).as_bytes());
    }
    let _ = to.write(b"data: {\"choices\":[{\"delta\":{},\"finish_reason\":\"stop\"}]}\n\ndata: [DONE]\n\n");
    let _ = to.finish();
}

fn say(to: Responder, text: &str) {
    stream(to, &[json!({"content": text})]);
}

fn shell(to: Responder, command: &str) {
    let arguments = json!({"command": command}).to_string();
    stream(to, &[json!({"tool_calls": [{"index": 0, "id": "a", "function": {"name": "run_shell", "arguments": arguments}}]})]);
}

#[test]
fn a_card_changes_the_project_and_nothing_else() {
    let f = Fixture::new(|last, to| match last {
        "go" => shell(to, "echo made > src/new; echo bad > ../outside; echo ran"),
        output if output.contains("ran") => say(to, "All \x1b[31mdone."),
        other => say(to, &format!("got {other}")),
    });
    let shown = f.ok(&["send", "qwen", "go"]);
    assert!(shown.contains("* run_shell: echo made") && shown.contains("\nran\n"), "{shown}");
    assert!(shown.ends_with("All [31mdone.\n"), "control codes must not reach the terminal: {shown:?}");
    assert_eq!(fs::read_to_string(f.top.join("shop/src/new")).unwrap(), "made\n");
    assert!(!f.top.join("outside").exists());
    assert!(f.ok(&["watch", "--run", "1"]).contains("> qwen (run 1): go"));
    assert!(f.ok(&["send", "qwen", "more"]).contains("got more"));
    assert!(f.fails(&["watch", "--run", "9"]).contains("no such run"));
}

#[test]
fn output_shows_up_while_the_command_still_runs() {
    let f = Fixture::new(|last, to| if last == "go" { shell(to, "echo early; sleep 3; echo late") } else { say(to, "ok") });
    let mut child = f.command(&["send", "qwen", "go"]).stdout(Stdio::piped()).spawn().unwrap();
    let start = Instant::now();
    let mut lines = BufReader::new(child.stdout.take().unwrap()).lines().map(Result::unwrap);
    assert!(lines.any(|l| l == "early"));
    assert!(start.elapsed() < Duration::from_secs(2), "it wasn't live");
    assert!(lines.any(|l| l == "late"));
    assert!(child.wait().unwrap().success());
}

#[test]
fn work_goes_on_without_a_watcher_and_can_be_stopped() {
    let f = Fixture::new(|last, to| match last {
        "short" => shell(to, "sleep 0.5; touch src/finished"),
        "long" => shell(to, "echo begun; sleep 30; touch src/never"),
        _ => say(to, "ok"),
    });
    let mut child = f.command(&["send", "qwen", "short"]).stdout(Stdio::piped()).spawn().unwrap();
    assert!(BufReader::new(child.stdout.take().unwrap()).lines().any(|l| l.unwrap().contains("run_shell")));
    child.kill().unwrap();
    child.wait().unwrap();
    f.wait_until_idle();
    assert!(f.top.join("shop/src/finished").exists());

    f.ok(&["send", "--detach", "qwen", "long"]);
    assert!(f.ok(&["status"]).contains("qwen is working"));
    let start = Instant::now();
    f.ok(&["stop"]);
    f.wait_until_idle();
    assert!(start.elapsed() < Duration::from_secs(3));
    assert!(f.fails(&["watch", "--run", "2"]).contains("Stopped."));
    assert!(!f.top.join("shop/src/never").exists());
}

#[test]
fn a_message_reaches_a_card_that_is_working() {
    let f = Fixture::new(|last, to| match last {
        "go" => shell(to, "sleep 1"),
        "and this" => say(to, "saw it"),
        _ => say(to, "missed it"),
    });
    f.ok(&["send", "--detach", "qwen", "go"]);
    let shown = f.ok(&["send", "qwen", "and", "this"]);
    assert!(shown.contains("saw it"), "{shown}");
    assert!(f.fails(&["watch", "--run", "2"]).contains("no such run"), "it should have joined the first run");
}

#[test]
fn a_killed_daemon_loses_nothing_that_was_stored() {
    let f = Fixture::new(|last, to| match last {
        "go" => shell(to, "echo begun; sleep 30; touch src/never"),
        last => say(to, &format!("got {last}")),
    });
    let mut child = f.command(&["send", "qwen", "go"]).stdout(Stdio::piped()).stderr(Stdio::null()).spawn().unwrap();
    assert!(BufReader::new(child.stdout.take().unwrap()).lines().any(|l| l.unwrap() == "begun"));
    let daemon = daemon_of(&f);
    assert!(Command::new("kill").args(["-9", &daemon.to_string()]).status().unwrap().success());
    assert!(!child.wait().unwrap().success());
    assert!(f.ok(&["send", "qwen", "back"]).contains("got back"));
    let shown = f.fails(&["watch", "--run", "1"]);
    assert!(shown.contains("begun") && shown.contains("closed while this was running"), "{shown}");
}

/// The process that has this test's daemon log open as its output.
fn daemon_of(f: &Fixture) -> u32 {
    let log = f.top.join("home/data/daemon.log").canonicalize().unwrap();
    let all = fs::read_dir("/proc").unwrap().flatten().filter_map(|p| p.file_name().to_str()?.parse::<u32>().ok());
    let mut ours = all.filter(|p| fs::read_link(format!("/proc/{p}/fd/2")).is_ok_and(|l| l == log));
    ours.next().expect("the daemon isn't there")
}

#[test]
fn doctor_finds_nothing_wrong_until_something_is() {
    let f = Fixture::new(|_, to| say(to, "ok"));
    let said = f.ok(&["doctor"]);
    assert!(said.contains("qwen: ok"), "{said}");
    let cards = f.top.join("home/config/cards.json");
    fs::write(&cards, fs::read_to_string(&cards).unwrap().replace("pretend", "gone")).unwrap();
    assert!(f.fails(&["doctor"]).contains("doesn't have gone"));
}

#[test]
fn folders_that_would_be_unsafe_are_refused() {
    let f = Fixture::new(|_, to| say(to, "ok"));
    let home = std::env::home_dir().unwrap();
    for (folder, why) in
        [(home.to_str().unwrap(), "home folder"), ("/", ""), ("..", "own files"), ("../home/data", "own files"), ("src", "overlaps")]
    {
        let said = f.fails(&["project", "add", folder, "x"]);
        assert!(said.contains(why), "{folder}: {said}");
    }
    assert!(f.fails(&["project", "add", "/usr", "../x"]).contains("a name must be"));
    assert!(f.fails(&["send", "nobody", "hi"]).contains("no card called nobody"));
    assert!(f.fails(&["send", "qwen", ""]).contains("empty"));
    assert_eq!(f.ok(&["projects"]).lines().count(), 1);
}
