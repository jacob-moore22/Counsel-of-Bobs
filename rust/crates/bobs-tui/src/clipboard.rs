//! What was copied elsewhere on the desktop. The terminal pastes by itself with Ctrl+Shift+V, but the board takes the
//! mouse and Ctrl+V, so for those it has to ask the desktop.

use std::io::Read;
use std::process::{Command, Stdio};

const MOST: u64 = 1 << 20;

/// `selected` is the text that was last selected with the mouse, which a middle click pastes.
pub fn read(selected: bool) -> Result<String, String> {
    let wayland = std::env::var_os("WAYLAND_DISPLAY").is_some();
    let which = if selected { "primary" } else { "clipboard" };
    let tools: [(bool, &str, Vec<&str>); 3] = [
        (wayland, "wl-paste", ["--no-newline", "--type", "text"].into_iter().chain(selected.then_some("--primary")).collect()),
        (true, "xclip", vec!["-o", "-selection", which]),
        (true, "xsel", vec!["-o", if selected { "-p" } else { "-b" }]),
    ];
    for (_, program, arguments) in tools.iter().filter(|(usable, ..)| *usable) {
        let started = Command::new(program).args(arguments).stdin(Stdio::null()).stdout(Stdio::piped()).stderr(Stdio::null()).spawn();
        let Ok(mut child) = started else { continue };
        let mut bytes = Vec::new();
        if let Some(out) = child.stdout.take() {
            let _ = out.take(MOST).read_to_end(&mut bytes);
        }
        let _ = child.wait();
        let text = String::from_utf8_lossy(&bytes).replace("\r\n", "\n").replace('\r', "\n");
        return if text.is_empty() { Err("There's no copied text to paste.".into()) } else { Ok(text) };
    }
    Err("Paste with Ctrl+Shift+V here. For Ctrl+V and the mouse, install wl-clipboard or xclip.".into())
}
