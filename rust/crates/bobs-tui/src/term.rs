//! The terminal itself.

use crate::app::Msg;
use crate::keys::Decoder;
use crate::screen::Screen;
use std::fs::File;
use std::io::{self, Read, Write};
use std::os::fd::AsRawFd;
use std::sync::mpsc::Sender;
use std::thread;

// The other screen, no cursor, marked pastes, and clicks and the wheel.
const BEGIN: &[u8] = b"\x1b[?1049h\x1b[?25l\x1b[?2004h\x1b[?1000h\x1b[?1006h\x1b[2J";
const FINISH: &[u8] = b"\x1b[0m\x1b[?1006l\x1b[?1000l\x1b[?2004l\x1b[?25h\x1b[?1049l";

pub struct Terminal {
    tty: File,
    before: libc::termios,
    colors: bool,
}

impl Terminal {
    pub fn open() -> io::Result<Self> {
        let tty = File::options().read(true).write(true).open("/dev/tty")?;
        // SAFETY: termios is plain numbers, for which all zeros is a valid value, and tcgetattr only writes to it.
        let mut before: libc::termios = unsafe { std::mem::zeroed() };
        // SAFETY: the file is open and `before` lives until after the call.
        if unsafe { libc::tcgetattr(tty.as_raw_fd(), &raw mut before) } != 0 {
            return Err(io::Error::last_os_error());
        }
        let mut raw = before;
        // SAFETY: both calls only read or write `raw`, which is a valid termios.
        let done = unsafe {
            libc::cfmakeraw(&raw mut raw);
            libc::tcsetattr(tty.as_raw_fd(), libc::TCSANOW, &raw const raw)
        };
        if done != 0 {
            return Err(io::Error::last_os_error());
        }
        let var = |name| std::env::var(name).unwrap_or_default();
        let colors = var("TERM").contains("256") || !var("COLORTERM").is_empty();
        let mut terminal = Terminal { tty, before, colors };
        terminal.tty.write_all(BEGIN)?;
        Ok(terminal)
    }

    pub fn size(&self) -> (usize, usize) {
        size(&self.tty)
    }

    /// Send keys and new sizes from a thread of its own.
    pub fn listen(&self, tell: Sender<Msg>) -> io::Result<()> {
        let mut tty = self.tty.try_clone()?;
        thread::spawn(move || {
            let (mut decoder, mut known, mut buffer) = (Decoder::default(), size(&tty), [0; 4096]);
            loop {
                let mut wait = libc::pollfd { fd: tty.as_raw_fd(), events: libc::POLLIN, revents: 0 };
                // SAFETY: `wait` is one valid pollfd and lives until after the call.
                let ready = unsafe { libc::poll(&raw mut wait, 1, if decoder.is_waiting() { 40 } else { 150 }) };
                let now = size(&tty);
                if now != known {
                    known = now;
                    if tell.send(Msg::Size(now.0, now.1)).is_err() {
                        return;
                    }
                }
                let keys = if ready > 0 {
                    match tty.read(&mut buffer) {
                        Ok(0) | Err(_) => return drop(tell.send(Msg::TerminalGone)),
                        Ok(n) => decoder.add(&buffer[..n]),
                    }
                } else {
                    decoder.flush()
                };
                for key in keys {
                    if tell.send(Msg::Key(key)).is_err() {
                        return;
                    }
                }
            }
        });
        Ok(())
    }

    pub fn show(&mut self, screen: &mut Screen) -> io::Result<()> {
        let out = screen.changes(self.colors);
        if out.is_empty() { Ok(()) } else { self.tty.write_all(out.as_bytes()) }
    }
}

impl Drop for Terminal {
    fn drop(&mut self) {
        let _ = self.tty.write_all(FINISH);
        // SAFETY: `before` is what tcgetattr gave us for this same terminal.
        unsafe { libc::tcsetattr(self.tty.as_raw_fd(), libc::TCSANOW, &raw const self.before) };
    }
}

fn size(tty: &File) -> (usize, usize) {
    let mut size = libc::winsize { ws_row: 0, ws_col: 0, ws_xpixel: 0, ws_ypixel: 0 };
    // SAFETY: TIOCGWINSZ writes one winsize, and `size` lives until after the call.
    unsafe { libc::ioctl(tty.as_raw_fd(), libc::TIOCGWINSZ, &raw mut size) };
    if size.ws_col == 0 || size.ws_row == 0 { (80, 24) } else { (size.ws_col.into(), size.ws_row.into()) }
}

/// A time on the owner's clock.
pub struct Local {
    pub month: &'static str,
    pub weekday: &'static str,
    pub day: i32,
    pub hour: i32,
    pub minute: i32,
    pub second: i32,
}

impl Local {
    /// From milliseconds since 1970.
    pub fn new(millis: u64) -> Self {
        let seconds = libc::time_t::try_from(millis / 1000).unwrap_or(0);
        // SAFETY: tm is numbers and a pointer, for which all zeros is a valid value, and localtime_r only fills it in.
        let tm = unsafe {
            let mut tm: libc::tm = std::mem::zeroed();
            libc::localtime_r(&raw const seconds, &raw mut tm);
            tm
        };
        let pick = |names: &[&'static str], i: i32| usize::try_from(i).ok().and_then(|i| names.get(i)).copied().unwrap_or("?");
        Local {
            month: pick(&["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"], tm.tm_mon),
            weekday: pick(&["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"], tm.tm_wday),
            day: tm.tm_mday,
            hour: tm.tm_hour,
            minute: tm.tm_min,
            second: tm.tm_sec,
        }
    }

    fn twelve(&self) -> (i32, &'static str) {
        ((self.hour + 11) % 12 + 1, if self.hour < 12 { "AM" } else { "PM" })
    }

    pub fn clock(&self) -> String {
        let (hour, half) = self.twelve();
        format!("{hour}:{:02} {half}", self.minute)
    }

    pub fn full(&self) -> String {
        let (hour, half) = self.twelve();
        format!("{} {} {}  {hour}:{:02}:{:02} {half}", self.weekday, self.month, self.day, self.minute, self.second)
    }
}
