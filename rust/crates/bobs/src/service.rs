//! Has systemd start the daemon when you log in, and again if it crashes, so jobs go on without anyone opening bobs.

use crate::client::Client;
use bobs_proto::{Reply, Request};
use bobs_store::{Paths, make_dir, write_whole};
use std::env;
use std::fs;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};

const NAME: &str = "bobs.service";

/// Where the service is described. None with `BOBS_HOME`: a setup for trying things out has no business there.
fn file() -> Option<PathBuf> {
    if env::var_os("BOBS_HOME").is_some() {
        return None;
    }
    let config = env::var_os("XDG_CONFIG_HOME").map(PathBuf::from).filter(|p| p.is_absolute());
    Some(config.or_else(|| Some(PathBuf::from(env::var_os("HOME")?).join(".config")))?.join("systemd/user").join(NAME))
}

fn program() -> Result<PathBuf, String> {
    let path = env::current_exe().map_err(|e| e.to_string())?;
    // It says this if a new build has replaced the running one. The new one is at the same place.
    Ok(path.to_str().and_then(|p| p.strip_suffix(" (deleted)")).map_or(path.clone(), PathBuf::from))
}

/// A value as systemd reads it.
fn quoted(text: &str) -> String {
    format!("\"{}\"", text.replace('\\', "\\\\").replace('"', "\\\"").replace('%', "%%"))
}

fn start_line(program: &Path) -> String {
    // A $ would start a variable here, but not in Environment=.
    format!("ExecStart={} daemon", quoted(&program.display().to_string()).replace('$', "$$"))
}

fn describe(program: &Path, log: &Path, variables: &[(&str, String)]) -> String {
    let variables: String = variables.iter().map(|(name, value)| format!("Environment={}\n", quoted(&format!("{name}={value}")))).collect();
    format!(
        "# Made by `bobs service on`. `bobs service off` removes it.\n\
         [Unit]\nDescription=bobs, AI agents that work on your projects\nStartLimitIntervalSec=60\nStartLimitBurst=5\n\n\
         [Service]\n{}\n{variables}WorkingDirectory=/\nStandardOutput=append:{log}\nStandardError=append:{log}\n\
         Restart=on-failure\nRestartSec=1\n\n[Install]\nWantedBy=default.target\n",
        start_line(program),
        log = log.display().to_string().replace('%', "%%"),
    )
}

fn systemctl(arguments: &[&str]) -> Result<(), String> {
    let done = Command::new("systemctl").arg("--user").args(arguments).stdin(Stdio::null()).output();
    let done = done.map_err(|e| format!("couldn't run systemctl: {e}"))?;
    if done.status.success() { Ok(()) } else { Err(String::from_utf8_lossy(&done.stderr).trim().to_string()) }
}

/// Whether the service is there and starts this program.
pub fn is_ours() -> bool {
    let text = file().and_then(|f| fs::read_to_string(f).ok()).unwrap_or_default();
    program().is_ok_and(|p| text.lines().any(|l| l == start_line(&p)))
}

/// Start the daemon as the service, if it's set up. `again` if one has just said goodbye and may not be gone yet.
pub fn start(again: bool) -> bool {
    is_ours() && systemctl(&[if again { "restart" } else { "start" }, NAME]).is_ok()
}

fn is_idle(client: &Client) -> Result<bool, String> {
    Ok(matches!(client.ask(&Request::Status)?, Reply::Status { running, .. } if running.is_empty()))
}

pub fn on(paths: &Paths) -> Result<(), String> {
    let file = file().ok_or("not with BOBS_HOME set: only your real setup can start by itself")?;
    if file.exists() && !is_ours() {
        let text = fs::read_to_string(&file).unwrap_or_default();
        let other = text.lines().find_map(|l| l.strip_prefix("ExecStart=")).unwrap_or("something else");
        return Err(format!("{} starts {other}. Remove that first, with that copy's `bobs service off`", file.display()));
    }
    make_dir(&paths.data).map_err(|e| e.to_string())?;
    // The agents need the programs that you have, and systemd has a much shorter PATH.
    let keep = ["PATH", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "CLAUDE_CONFIG_DIR", "CODEX_HOME"];
    let variables: Vec<_> = keep.into_iter().filter_map(|n| Some((n, env::var(n).ok()?))).filter(|(_, v)| !v.contains('\n')).collect();
    let text = describe(&program()?, &paths.daemon_log(), &variables);
    if let Some(folder) = file.parent() {
        fs::create_dir_all(folder).map_err(|e| format!("{}: {e}", folder.display()))?;
    }
    write_whole(&file, text.as_bytes()).map_err(|e| format!("{}: {e}", file.display()))?;
    if let Err(why) = systemctl(&["daemon-reload"]).and_then(|()| systemctl(&["enable", NAME])) {
        let _ = fs::remove_file(&file);
        return Err(format!("systemd didn't accept it: {why}"));
    }
    println!("bobs starts when you log in from now on, and again if it crashes.");
    if let Some(client) = Client::existing(paths.clone())? {
        if !is_idle(&client)? {
            println!("The one that runs now is working, so the service takes over the next time.");
            return Ok(());
        }
        client.ask(&Request::Shutdown)?;
        start(true);
    }
    Client::start(paths.clone()).map(drop)
}

pub fn off() -> Result<(), String> {
    let file = file().ok_or("not with BOBS_HOME set")?;
    if !file.exists() {
        println!("It wasn't on.");
        return Ok(());
    }
    if !is_ours() {
        return Err(format!("{} belongs to another copy of bobs", file.display()));
    }
    let disabled = systemctl(&["disable", NAME]);
    fs::remove_file(&file).map_err(|e| e.to_string())?;
    disabled.and_then(|()| systemctl(&["daemon-reload"]))?;
    println!("bobs doesn't start by itself any more. What runs now goes on.");
    Ok(())
}

pub fn show() {
    println!("{}", if is_ours() { "on: bobs starts when you log in" } else { "off: bobs starts when you use it" });
}

#[test]
fn the_service_survives_odd_names() {
    let text = describe(Path::new("/a b/100%/$x/bobs"), Path::new("/logs/50%.log"), &[("PATH", "/bin:/a\"b".into())]);
    assert!(text.contains("\nExecStart=\"/a b/100%%/$$x/bobs\" daemon\n"), "{text}");
    assert!(text.contains("\nEnvironment=\"PATH=/bin:/a\\\"b\"\n") && text.contains("append:/logs/50%%.log\n"));
}
