//! The background program that owns all state. Clients reach it over a Unix socket in a folder only the owner can open.

use bobs_engine::{Board, Watching};
use bobs_http::read_line;
use bobs_proto::{PROTOCOL, Reply, Request, What, json};
use bobs_store::{Paths, listen, make_dir};
use std::fs::{self, File, Permissions};
use std::io::{self, BufReader, Write};
use std::os::unix::fs::PermissionsExt;
use std::os::unix::net::{UnixListener, UnixStream};
use std::sync::Arc;
use std::sync::mpsc::RecvTimeoutError;
use std::thread;
use std::time::Duration;

const MAX_REQUEST: usize = 8 << 20;

pub fn run(paths: &Paths) -> Result<(), String> {
    let start = || -> io::Result<(File, UnixListener, Arc<Board>)> {
        make_dir(&paths.run)?;
        fs::set_permissions(&paths.run, Permissions::from_mode(0o700))?;
        let lock = File::create(paths.lock())?;
        lock.try_lock().map_err(|_| io::Error::other("it's already running"))?;
        let board = Arc::new(Board::open(paths.clone())?);
        // We hold the lock, so a socket that's still there is left from a crash.
        let _ = fs::remove_file(paths.socket());
        Ok((lock, listen(&paths.socket())?, board))
    };
    let (_lock, listener, board) = start().map_err(|e| format!("the daemon can't start: {e}"))?;
    for stream in listener.incoming() {
        let Ok(stream) = stream else {
            thread::sleep(Duration::from_millis(50)); // such as too many open files
            continue;
        };
        let (board, socket) = (board.clone(), paths.socket());
        let _ = thread::Builder::new().name("client".into()).spawn(move || {
            if serve(&board, &stream).unwrap_or(false) {
                board.close();
                let _ = fs::remove_file(socket);
                let _ = send(&stream, &Reply::Ok);
                std::process::exit(0);
            }
        });
    }
    Ok(())
}

fn send(mut to: &UnixStream, reply: &Reply) -> io::Result<()> {
    let mut line = json::to_vec(reply)?;
    line.push(b'\n');
    to.write_all(&line)
}

/// Answer one request. True if it was to shut down. An error means the client has gone, which stops nothing.
fn serve(board: &Board, stream: &UnixStream) -> io::Result<bool> {
    stream.set_read_timeout(Some(Duration::from_secs(10)))?;
    stream.set_write_timeout(Some(Duration::from_secs(10)))?;
    let request = match read_line(&mut BufReader::new(stream), MAX_REQUEST) {
        Ok(Some(line)) => json::from_slice(&line).map_err(|e| format!("bobs didn't understand that request: {e}")),
        Ok(None) => return Ok(false),
        Err(e) => Err(e.to_string()),
    };
    let ok = |done: Result<(), String>| done.map(|()| Reply::Ok);
    let reply = match request {
        Err(why) => Err(why),
        Ok(Request::Shutdown) => return Ok(true),
        Ok(Request::Status) => {
            Ok(Reply::Status { protocol: PROTOCOL, version: env!("CARGO_PKG_VERSION").into(), running: board.running() })
        }
        Ok(Request::Projects) => Ok(Reply::Projects { projects: board.projects() }),
        Ok(Request::Cards) => Ok(Reply::Cards { cards: board.cards() }),
        Ok(Request::AddProject { project }) => ok(board.add_project(project)),
        Ok(Request::AddCard { card }) => ok(board.add_card(card)),
        Ok(Request::Stop { project }) => ok(board.stop(&project)),
        Ok(Request::Send { project, card, text, fresh, follow }) => match board.send(&project, &card, &text, fresh, follow) {
            Ok(started) => {
                send(stream, &Reply::Started { run: started.run, joined: started.joined })?;
                return started.watching.map_or(Ok(()), |w| pass_on(board, &project, w, stream)).map(|()| false);
            }
            Err(why) => Err(why),
        },
        Ok(Request::Watch { project, run, after }) => match board.watch(&project, run, after) {
            Ok(watching) => return pass_on(board, &project, watching, stream).map(|()| false),
            Err(why) => Err(why),
        },
    };
    send(stream, &reply.unwrap_or_else(|message| Reply::Error { message }))?;
    Ok(false)
}

/// Send events until the run ends, or for as long as the client is there.
fn pass_on(board: &Board, project: &str, watching: Watching, stream: &UnixStream) -> io::Result<()> {
    let Watching { run, mut after, last, live, going } = watching;
    loop {
        let events = match board.stored(project, after, last, run) {
            Ok(events) => events,
            Err(message) => return send(stream, &Reply::Error { message }),
        };
        let Some(newest) = events.last() else { break };
        after = newest.seq;
        for event in events {
            send(stream, &Reply::Event { event })?;
        }
    }
    if !going {
        return Ok(());
    }
    loop {
        match live.recv_timeout(Duration::from_secs(15)) {
            Ok(event) => {
                let over = run.is_some() && matches!(event.what, What::Ended { .. });
                send(stream, &Reply::Event { event })?;
                if over {
                    return Ok(());
                }
            }
            Err(RecvTimeoutError::Timeout) => send(stream, &Reply::Alive)?,
            Err(RecvTimeoutError::Disconnected) => {
                let message = "this window couldn't keep up; the work goes on, so watch again".into();
                return send(stream, &Reply::Error { message });
            }
        }
    }
}
