//! Claude Code and Codex, played by shell scripts that print what the real ones print.

use bobs_agents::{Claude, Codex, End, Host, Turn};
use bobs_proto::{EndState, Stop, Subscription, What};
use std::fs;
use std::os::unix::fs::PermissionsExt;
use std::path::PathBuf;
use std::sync::Mutex;
use std::sync::atomic::{AtomicU32, Ordering};
use std::time::{Duration, Instant};

struct Fixture {
    top: PathBuf,
    settings: Subscription,
    events: Mutex<Vec<What>>,
    session: Mutex<Option<String>>,
    stop: Stop,
    stop_at: Option<&'static str>,
}

impl Host for Fixture {
    fn event(&self, what: What) {
        if let (What::Text { text }, Some(at)) = (&what, self.stop_at)
            && text.contains(at)
        {
            self.stop.stop();
        }
        self.events.lock().unwrap().push(what);
    }

    fn messages(&self) -> Vec<String> {
        Vec::new()
    }

    fn session(&self, id: &str) {
        *self.session.lock().unwrap() = Some(id.into());
    }
}

impl Drop for Fixture {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.top);
    }
}

impl Fixture {
    /// The script finds its arguments in `args` and what it was told in `input`.
    fn new(script: &str) -> Self {
        static COUNT: AtomicU32 = AtomicU32::new(0);
        let top = std::env::temp_dir().join(format!("bobs-programs-{}-{}", std::process::id(), COUNT.fetch_add(1, Ordering::Relaxed)));
        fs::create_dir_all(&top).unwrap();
        let program = top.join("agent");
        fs::write(&program, format!("#!/bin/bash\nprintf '%s\\n' \"$@\" > args\ncat > input\n{script}\n")).unwrap();
        fs::set_permissions(&program, fs::Permissions::from_mode(0o755)).unwrap();
        let settings = Subscription { model: None, program: Some(program.to_str().unwrap().into()) };
        Fixture { top, settings, events: Mutex::default(), session: Mutex::default(), stop: Stop::new(), stop_at: None }
    }

    fn claude(&self, changes: bool, session: Option<&str>) -> End {
        let turn = Turn { about: "You are claude.".into(), ask: "do it".into(), changes, ..Turn::default() };
        Claude { settings: &self.settings, project: &self.top, time: Duration::from_secs(20) }.run(&turn, session, self, &self.stop)
    }

    fn codex(&self, changes: bool, session: Option<&str>) -> End {
        let turn = Turn { about: "You are codex.".into(), ask: "do it".into(), changes, ..Turn::default() };
        Codex { settings: &self.settings, project: &self.top, time: Duration::from_secs(20) }.run(&turn, session, self, &self.stop)
    }

    fn file(&self, name: &str) -> String {
        fs::read_to_string(self.top.join(name)).unwrap()
    }

    /// Whether these arguments were given right after each other.
    fn args(&self, want: &str) -> bool {
        self.file("args").contains(&(want.replace(' ', "\n") + "\n"))
    }
}

const CLAUDE: &str = r#"cat <<'X'
{"type":"system","subtype":"init","session_id":"s-1"}
{"type":"stream_event","event":{"type":"message_start"},"parent_tool_use_id":null}
{"type":"stream_event","event":{"type":"content_block_delta","index":0,"delta":{"type":"thinking_delta","thinking":"hm"}},"parent_tool_use_id":null}
{"type":"stream_event","event":{"type":"content_block_delta","index":0,"delta":{"type":"text_delta","text":"Looking."}},"parent_tool_use_id":null}
{"type":"assistant","message":{"content":[{"type":"tool_use","id":"t1","name":"Bash","input":{"command":"cat a.txt","description":"x"}}]},"parent_tool_use_id":null}
{"type":"stream_event","event":{"type":"message_delta","delta":{},"usage":{"input_tokens":2,"cache_read_input_tokens":100,"output_tokens":7}},"parent_tool_use_id":null}
not json
{"type":"assistant","message":{"content":[{"type":"tool_use","id":"sub","name":"Bash","input":{"command":"secret helper"}}]},"parent_tool_use_id":"t0"}
{"type":"user","message":{"content":[{"tool_use_id":"t1","type":"tool_result","content":"hello","is_error":false}]},"parent_tool_use_id":null}
{"type":"result","subtype":"success","is_error":false,"result":"All good.","session_id":"s-1"}
X"#;

#[test]
fn claude_codes_report_becomes_events() {
    let f = Fixture::new(CLAUDE);
    assert_eq!(f.claude(true, None), End { state: EndState::Done, text: "All good.".into() });
    let events = f.events.lock().unwrap();
    let want = [
        What::Thinking { text: "hm".into() },
        What::Text { text: "Looking.".into() },
        What::ToolStarted { call: "t1".into(), name: "Bash".into(), detail: "cat a.txt".into() },
    ];
    assert_eq!(events[..3], want);
    assert!(matches!(events[3], What::Usage { prompt: 102, completion: 7, .. }));
    assert_eq!(
        events[4..],
        [What::ToolOutput { call: "t1".into(), text: "hello".into() }, What::ToolEnded { call: "t1".into(), ok: true }]
    );
    assert_eq!(f.session.lock().unwrap().as_deref(), Some("s-1"));
    assert_eq!(f.file("input"), "do it");
    assert!(f.args("--permission-mode acceptEdits") && !f.file("args").contains("--resume"));
}

#[test]
fn looking_only_means_no_tools_that_change_things() {
    let f = Fixture::new(CLAUDE);
    f.claude(false, Some("s-0"));
    assert!(f.args("--tools Read,Glob,Grep") && f.args("--resume s-0"));
    assert!(!f.file("args").contains("Bash") && !f.file("args").contains("acceptEdits"));
    let f = Fixture::new("echo '{\"type\":\"item.completed\",\"item\":{\"type\":\"agent_message\",\"text\":\"ok\"}}'");
    f.codex(false, None);
    assert!(f.args("sandbox_mode=\"read-only\"") && !f.file("args").contains("workspace-write"));
}

#[test]
fn a_session_that_is_gone_starts_over() {
    let gone = r#"if grep -q resume args; then echo '{"type":"result","subtype":"error_during_execution","is_error":true,"errors":["No conversation found with session ID: s-0"]}'; exit 1; fi"#;
    let f = Fixture::new(&format!("{gone}\n{CLAUDE}"));
    assert_eq!(f.claude(true, Some("s-0")).text, "All good.");
    assert!(f.events.lock().unwrap().iter().any(|w| matches!(w, What::Note { text } if text.contains("starts over"))));
}

#[test]
fn failures_say_why() {
    let f =
        Fixture::new(r#"echo '{"type":"result","subtype":"success","is_error":true,"result":"You have hit your usage limit"}'; exit 1"#);
    assert_eq!(f.claude(true, None), End { state: EndState::Error, text: "You have hit your usage limit".into() });
    let f = Fixture::new("echo 'please sign in' >&2; exit 3");
    let end = f.claude(true, None);
    assert!(end.state == EndState::Error && end.text.contains("please sign in"), "{end:?}");
    let f = Fixture::new(r#"echo '{"type":"turn.failed","error":{"message":"no credits"}}'; exit 1"#);
    assert_eq!(f.codex(true, None).text, "no credits");
    let mut f = Fixture::new("");
    f.settings.program = Some("/nowhere/claude".into());
    assert!(f.claude(true, None).text.contains("isn't there"));
}

#[test]
fn codexs_report_becomes_events() {
    let f = Fixture::new(
        r#"cat <<'X'
{"type":"thread.started","thread_id":"th-1"}
{"type":"turn.started"}
{"type":"item.completed","item":{"id":"0","type":"agent_message","text":"I'll look."}}
{"type":"item.started","item":{"id":"1","type":"command_execution","command":"/bin/bash -lc 'cat a.txt'","status":"in_progress"}}
{"type":"item.completed","item":{"id":"1","type":"command_execution","command":"/bin/bash -lc 'cat a.txt'","aggregated_output":"hello\n","exit_code":1,"status":"failed"}}
{"type":"item.completed","item":{"id":"2","type":"file_change","changes":[{"path":"a.txt","kind":"update"}],"status":"completed"}}
{"type":"item.completed","item":{"id":"3","type":"agent_message","text":"**BLOCKED:** which one?"}}
{"type":"turn.completed","usage":{"input_tokens":10,"output_tokens":5}}
X"#,
    );
    let end = f.codex(true, Some("th-0"));
    assert_eq!(end, End { state: EndState::Blocked, text: "**BLOCKED:** which one?".into() });
    let events = f.events.lock().unwrap();
    assert_eq!(events[1], What::ToolStarted { call: "1".into(), name: "shell".into(), detail: "cat a.txt".into() });
    assert_eq!(events[3], What::ToolEnded { call: "1".into(), ok: false });
    assert_eq!(events[4], What::ToolStarted { call: "2".into(), name: "edit".into(), detail: "a.txt".into() });
    assert!(f.args("exec resume") && f.args("th-0 -"));
    assert!(f.file("input").starts_with("You are codex."));
    assert_eq!(f.session.lock().unwrap().as_deref(), Some("th-1"));
}

#[test]
fn stopping_ends_the_agent_and_what_it_started() {
    let say = r#"echo '{"type":"stream_event","event":{"type":"content_block_delta","delta":{"text":"now"}}}'"#;
    // This one ignores being asked nicely.
    let mut f = Fixture::new(&format!("trap '' TERM\n(while sleep 0.1; do echo x >> tick; done) &\n{say}\nwhile true; do sleep 1; done"));
    f.stop_at = Some("now");
    let start = Instant::now();
    assert_eq!(f.claude(true, None).state, EndState::Stopped);
    assert!(start.elapsed() < Duration::from_secs(6));
    std::thread::sleep(Duration::from_millis(200));
    let size = || fs::metadata(f.top.join("tick")).map_or(0, |m| m.len());
    let before = size();
    std::thread::sleep(Duration::from_millis(400));
    assert_eq!(size(), before, "something is still running");
}

#[test]
fn something_left_running_does_not_hold_it_up() {
    let f = Fixture::new(&format!("{CLAUDE}\nsleep 15 &"));
    let start = Instant::now();
    assert_eq!(f.claude(true, None).state, EndState::Done);
    assert!(start.elapsed() < Duration::from_secs(5));
}

#[test]
fn shared_skills_cannot_be_edited_and_new_ones_have_a_place() {
    let folder = |name: &str| Some(PathBuf::from("/data").join(name));
    for changes in [true, false] {
        let f = Fixture::new(CLAUDE);
        let turn = Turn { changes, skills: folder("skills"), new_skills: folder("a \"b\""), ..Turn::default() };
        Claude { settings: &f.settings, project: &f.top, time: Duration::from_secs(20) }.run(&turn, None, &f, &f.stop);
        assert!(f.file("args").contains("--disallowedTools\nEdit(//data/skills/**)\n"));
        Codex { settings: &f.settings, project: &f.top, time: Duration::from_secs(20) }.run(&turn, None, &f, &f.stop);
        let place = r#"sandbox_workspace_write.writable_roots=["/data/a \"b\""]"#;
        assert_eq!(f.file("args").contains(place), changes);
    }
}
