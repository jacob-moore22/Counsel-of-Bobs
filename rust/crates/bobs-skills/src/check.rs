//! Looks for what shouldn't be shared. It finds the usual kinds of keys, not every secret there could be.

use crate::skill::Skill;
use bobs_proto::printable;
use std::net::Ipv4Addr;

/// How a key starts, and how many characters at least come after that.
const KEYS: &[(&str, usize)] = &[
    ("sk-", 20),
    ("sk_live_", 16),
    ("ghp_", 30),
    ("gho_", 30),
    ("ghs_", 30),
    ("github_pat_", 30),
    ("glpat-", 16),
    ("xoxb-", 16),
    ("xoxp-", 16),
    ("AKIA", 16),
    ("AIza", 30),
    ("hf_", 30),
    ("tskey-", 16),
    ("eyJhbGciOi", 30),
];

fn words(text: &str) -> impl Iterator<Item = &str> {
    text.split(|c: char| !(c.is_ascii_alphanumeric() || "_-.@+".contains(c))).filter(|w| !w.is_empty())
}

/// Where there seems to be a key or a password. Such a skill isn't kept.
pub fn secret(skill: &Skill) -> Option<String> {
    for file in &skill.files {
        let text = String::from_utf8_lossy(&file.data);
        let private = text.lines().any(|l| l.contains("-----BEGIN") && l.contains("PRIVATE KEY"));
        let is_key = |w: &str| {
            let after = KEYS.iter().find_map(|(start, least)| w.strip_prefix(start).filter(|rest| rest.len() >= *least));
            // Words such as sk-learn-something-something have no digits.
            after.is_some_and(|rest| rest.bytes().filter(u8::is_ascii_digit).count() >= 2)
        };
        if private || words(&text).any(is_key) {
            return Some(format!("{} seems to have a key or password in it", file.path));
        }
    }
    None
}

/// Whether its licence seems to forbid passing on copies.
pub fn limited(skill: &Skill) -> bool {
    let files = skill.files.iter().filter(|f| f.path.to_lowercase().starts_with("licen")).filter_map(|f| f.text());
    let text = skill.licence.iter().map(String::as_str).chain(files).collect::<Vec<_>>().join("\n").to_lowercase();
    let free = ["permission is hereby granted", "redistribution and use", "apache license"].iter().any(|t| text.contains(t));
    text.contains("proprietary") || text.contains("all rights reserved") && !free
}

/// What the owner should look at before sharing it.
pub fn warnings(skill: &Skill) -> Vec<String> {
    let mut out = Vec::new();
    if limited(skill) {
        out.push("its licence may not let you share copies, so don't put it in a public repo".into());
    }
    let home = std::env::home_dir().map(|h| h.display().to_string()).filter(|h| h.len() > 1);
    for file in &skill.files {
        let Some(text) = file.text() else { continue };
        let mut found = Vec::new();
        if text
            .trim_start_matches('\u{feff}')
            .chars()
            .any(|c| !matches!(c, '\r' | '\u{c}') && printable(c.encode_utf8(&mut [0; 4])).is_empty())
        {
            found.push("invisible characters, which can hide instructions,");
        }
        if home.as_ref().is_some_and(|h| text.contains(h.as_str())) {
            found.push("a path in your home folder");
        }
        let mail = |w: &str| {
            let (name, place) = w.split_once('@')?;
            let (host, end) = place.trim_end_matches('.').rsplit_once('.')?;
            let example = host.starts_with("example") || end == "invalid" || end == "example";
            (!name.is_empty() && end.len() >= 2 && end.bytes().all(|b| b.is_ascii_alphabetic()) && !example).then_some(())
        };
        if words(text).any(|w| mail(w).is_some()) {
            found.push("an email address");
        }
        let address = |w: &str| w.trim_end_matches('.').parse::<Ipv4Addr>().is_ok_and(|a| !a.is_loopback() && !a.is_unspecified());
        if words(text).any(address) {
            found.push("an IP address");
        }
        let assigned = text.lines().any(|l| {
            let l = l.to_lowercase();
            let Some((key, value)) = l.split_once(['=', ':']) else { return false };
            let value = value.trim();
            let quoted = value.starts_with(['"', '\'']) && value.len() > 9;
            quoted
                && !value.contains(['<', '$', '{'])
                && ["password", "passwd", "secret", "api_key", "apikey", "token"].iter().any(|k| key.contains(k))
        });
        if assigned {
            found.push("something that's called a password or key");
        }
        if !found.is_empty() {
            out.push(format!("{} has {}", file.path, found.join(" and ")));
        }
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::skill::File;

    fn with(text: &str) -> Skill {
        let file = File { path: "SKILL.md".into(), data: text.into(), runnable: false };
        Skill { name: "x".into(), description: "x".into(), licence: None, files: vec![file] }
    }

    #[test]
    fn keys_are_found_and_ordinary_text_is_not() {
        // Put together here, so that this file has nothing in it that looks like a key.
        let digits = "a1b2c3d4e5f6g7h8i9j0k1l2m3n4o5p6";
        for start in ["sk-proj-", "ghp_", "github_pat_", "hf_"] {
            assert!(secret(&with(&format!("export KEY=\"{start}{digits}\""))).is_some(), "{start}");
        }
        assert!(secret(&with(&format!("-----BEGIN {} KEY-----", "OPENSSH PRIVATE"))).is_some());
        for fine in ["use sk-learn-contrib-packages-for-this", "sk-... goes here", "AKIA is how they start", "ghp_<your token>"] {
            assert_eq!(secret(&with(fine)), None, "{fine}");
        }
    }

    #[test]
    fn personal_things_get_a_warning() {
        let home = std::env::home_dir().unwrap();
        for (text, want) in [
            (format!("cd {}/x", home.display()), "home folder"),
            ("mail sam@some-firm.org.".into(), "email"),
            ("ssh 192.168.1.20".into(), "IP address"),
            ("Be nice.\u{e0041}\u{200b}".into(), "invisible"),
            ("db_password = 'hunter2hunter2'".into(), "password"),
        ] {
            let got = warnings(&with(&text));
            assert!(got.len() == 1 && got[0].contains(want), "{text}: {got:?}");
        }
        let fine = "Write to you@example.com, use 127.0.0.1, version 1.2.3, @decorator, password: \"${PASSWORD}\"";
        assert_eq!(warnings(&with(fine)), Vec::<String>::new());
        let licensed = |text: &str| Skill { licence: Some(text.into()), ..with("x") };
        assert!(limited(&licensed("Proprietary. LICENSE.txt has complete terms")) && limited(&licensed("(c) X. All rights reserved.")));
        assert!(!limited(&licensed("MIT")) && !limited(&licensed("All rights reserved. Redistribution and use in source...")));
    }
}
