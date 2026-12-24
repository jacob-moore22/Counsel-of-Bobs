//! Finds the usual kinds of keys in a text, so they aren't kept or shared. It doesn't find every secret there could be.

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

pub fn has_secret(text: &str) -> bool {
    let private = text.lines().any(|l| l.contains("-----BEGIN") && l.contains("PRIVATE KEY"));
    let is_key = |w: &str| {
        let after = KEYS.iter().find_map(|(start, least)| w.strip_prefix(start).filter(|rest| rest.len() >= *least));
        // Words such as sk-learn-something-something have no digits.
        after.is_some_and(|rest| rest.bytes().filter(u8::is_ascii_digit).count() >= 2)
    };
    private || text.split(|c: char| !(c.is_ascii_alphanumeric() || "_-.@+".contains(c))).any(is_key)
}

#[test]
fn keys_are_found_and_ordinary_text_is_not() {
    // Put together here, so that this file has nothing in it that looks like a key.
    let digits = "a1b2c3d4e5f6g7h8i9j0k1l2m3n4o5p6";
    for start in ["sk-proj-", "ghp_", "github_pat_", "hf_"] {
        assert!(has_secret(&format!("export KEY=\"{start}{digits}\"")), "{start}");
    }
    assert!(has_secret(&format!("-----BEGIN {} KEY-----", "OPENSSH PRIVATE")));
    for fine in ["use sk-learn-contrib-packages-for-this", "sk-... goes here", "AKIA is how they start", "ghp_<your token>"] {
        assert!(!has_secret(fine), "{fine}");
    }
}
