//! Keeps the crates separate and the list of outside libraries short.
//! If one of these fails, the change needs a decision, not just an edit here.

use std::collections::{BTreeMap, BTreeSet};
use std::fs;
use std::path::Path;

/// What each crate may depend on. `bobs` wires everything together, so it may use any of our own crates.
const MAY_USE: &[(&str, &[&str])] = &[
    ("bobs-proto", &["serde", "serde_json"]),
    ("bobs-store", &["bobs-proto"]),
    ("bobs-http", &[]),
    ("bobs-memory", &["bobs-proto", "bobs-store"]),
    ("bobs-sandbox", &["bobs-proto", "libc"]),
    ("bobs-models", &["bobs-proto", "bobs-http"]),
    (
        "bobs-agents",
        &["bobs-proto", "bobs-models", "bobs-sandbox", "libc"],
    ),
    (
        "bobs-engine",
        &[
            "bobs-proto",
            "bobs-store",
            "bobs-memory",
            "bobs-models",
            "bobs-sandbox",
            "bobs-agents",
        ],
    ),
    ("bobs-ledger", &["bobs-proto", "ed25519-dalek", "sha2"]),
    (
        "bobs-net",
        &["bobs-proto", "bobs-http", "bobs-models", "bobs-ledger"],
    ),
    ("bobs-tui", &["bobs-proto", "libc"]),
];

/// Every outside package in Cargo.lock, including the ones the approved libraries bring along.
const PACKAGES: &str = include_str!("approved-packages.txt");

fn root() -> &'static Path {
    Path::new(concat!(env!("CARGO_MANIFEST_DIR"), "/../.."))
}

/// Names under any dependencies table, including dev, build and per-platform ones.
fn dependencies(manifest: &str) -> BTreeSet<String> {
    let mut found = BTreeSet::new();
    let mut inside = false;
    for line in manifest.lines().map(str::trim) {
        if let Some(table) = line.strip_prefix('[') {
            let table = table.trim_end_matches(']');
            inside = table.ends_with("dependencies");
            if let Some((_, name)) = table.split_once("dependencies.") {
                found.insert(name.to_string());
            }
        } else if inside && !line.is_empty() && !line.starts_with('#') {
            let name = line.split(['.', '=', ' ']).next().unwrap_or_default();
            found.insert(name.trim_matches('"').to_string());
        }
    }
    found
}

/// Broken rules, as text.
fn problems(manifests: &BTreeMap<String, String>) -> Vec<String> {
    let rules: BTreeMap<_, _> = MAY_USE.iter().copied().collect();
    let mut out = Vec::new();
    for (name, text) in manifests {
        for dep in dependencies(text) {
            let ok = match rules.get(name.as_str()) {
                Some(allowed) => allowed.contains(&dep.as_str()),
                None => name == "bobs" && rules.contains_key(dep.as_str()),
            };
            if !ok {
                out.push(format!("{name} may not use {dep}"));
            }
        }
    }
    out
}

fn manifests() -> BTreeMap<String, String> {
    fs::read_dir(root().join("crates"))
        .unwrap()
        .map(|e| e.unwrap())
        .map(|e| {
            let text = fs::read_to_string(e.path().join("Cargo.toml")).unwrap();
            (e.file_name().into_string().unwrap(), text)
        })
        .collect()
}

#[test]
fn crates_only_use_what_they_may() {
    let all = manifests();
    assert_eq!(all.len(), MAY_USE.len() + 1, "a crate has no rule");
    assert_eq!(problems(&all), Vec::<String>::new());
}

#[test]
fn a_forbidden_dependency_is_noticed() {
    for table in [
        "[dependencies]\ntokio = \"1\"",
        "[dev-dependencies]\ntokio.workspace = true",
        "[target.'cfg(unix)'.dependencies]\ntokio = \"1\"",
        "[dependencies.tokio]\nversion = \"1\"",
    ] {
        let all = BTreeMap::from([("bobs-store".to_string(), table.to_string())]);
        assert_eq!(problems(&all), ["bobs-store may not use tokio"], "{table}");
    }
}

#[test]
fn no_new_outside_packages() {
    let lock = fs::read_to_string(root().join("Cargo.lock")).unwrap();
    let used: BTreeSet<&str> = lock
        .split("[[package]]")
        .filter(|p| p.contains("\nsource = "))
        .filter_map(|p| p.split("name = \"").nth(1)?.split('"').next())
        .collect();
    let approved: BTreeSet<&str> = PACKAGES.lines().filter(|l| !l.is_empty()).collect();
    assert!(!used.is_empty(), "couldn't read Cargo.lock");
    assert_eq!(used, approved, "the outside packages changed");
}
