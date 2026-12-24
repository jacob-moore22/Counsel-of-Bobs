//! What all agents are told about you.

use bobs_proto::{has_secret, printable};
use bobs_store::{Paths, write_whole};
use std::fs;
use std::io::ErrorKind;

/// It goes along with every message, so it has to be short.
const LONGEST: usize = 1_000;

pub fn run(paths: &Paths, words: &[String]) -> Result<(), String> {
    match words {
        [] => {
            let text = fs::read_to_string(paths.about_you()).unwrap_or_default();
            println!("{}", if text.trim().is_empty() { "nothing yet" } else { text.trim() });
        }
        [flag] if flag == "--clear" => match fs::remove_file(paths.about_you()) {
            Err(e) if e.kind() != ErrorKind::NotFound => return Err(e.to_string()),
            _ => println!("ok"),
        },
        words => {
            write(paths, &words.join(" "))?;
            println!("ok");
        }
    }
    Ok(())
}

pub fn write(paths: &Paths, text: &str) -> Result<(), String> {
    let text = printable(text).trim().to_string();
    if text.is_empty() || text.len() > LONGEST {
        return Err(format!("say it in 1 to {LONGEST} characters"));
    }
    if has_secret(&text) {
        return Err("it seems to have a key or password in it".into());
    }
    write_whole(&paths.about_you(), format!("{text}\n").as_bytes()).map_err(|e| e.to_string())
}
