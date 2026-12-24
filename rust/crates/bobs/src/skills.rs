//! The commands for skills.

use crate::client::Client;
use crate::commands::{Given, here, overview};
use bobs_proto::{Reply, Request, SkillFile, SkillInfo, SkillOffer, printable};
use bobs_store::Paths;
use std::io::{self, IsTerminal, Write};
use std::path::Path;

const STRANGE: &str = "the daemon gave a strange answer";

pub fn list(paths: Paths) -> Result<(), String> {
    let client = Client::start(paths)?;
    client.ask(&Request::Skills)?;
    let all = overview(&client)?;
    let project = here(&all.projects).and_then(|name| all.projects.into_iter().find(|p| p.project.name == name)).map(|p| p.project);
    for s in all.skills {
        let on = project.as_ref().filter(|p| p.uses(&s.name, s.waiting.is_some() && s.project.as_ref() == Some(&p.name)));
        let on = on.map_or(String::new(), |p| format!("  (on in {})", p.name));
        let state = match &s.waiting {
            None => String::new(),
            Some(_) => format!("  (waits for you, from {}{})", s.from, if s.changes { ", changes the shared one" } else { "" }),
        };
        println!("{}{state}{on}\n    {}", s.name, one_line(&s.description));
    }
    println!("\nThey're in {}. `bobs skill show NAME` shows one.", folder(&client, None)?);
    Ok(())
}

pub fn run(paths: Paths, arguments: &[String]) -> Result<(), String> {
    let (what, rest) = arguments.split_first().ok_or("do what? Try `bobs help`")?;
    let client = Client::start(paths)?;
    client.ask(&Request::Skills)?;
    match (what.as_str(), rest) {
        ("add", [place, names @ ..]) => add(&client, place, names)?,
        ("show", [name]) => {
            let (skill, files) = view(&client, &find(&client, name, false)?)?;
            show(&skill, &files);
        }
        ("approve", [name]) => {
            let id = find(&client, name, true)?;
            let (skill, files) = view(&client, &id)?;
            show(&skill, &files);
            // An agent that can run commands could run this one too, so it takes a person at a terminal.
            if !io::stdin().is_terminal() {
                return Err("only you can approve a skill, so run this in a terminal yourself, or press s on the board".into());
            }
            print!("\nShare {} with all your projects? [y/N] ", skill.name);
            let _ = io::stdout().flush();
            let mut answer = String::new();
            io::stdin().read_line(&mut answer).map_err(|e| e.to_string())?;
            if !answer.trim().eq_ignore_ascii_case("y") {
                return Err("not approved; it still waits".into());
            }
            client.ask(&Request::ApproveSkill { id, version: skill.version })?;
            println!("shared {0}. In a project's folder, `bobs skill on {0}` has its agents use it", skill.name);
        }
        ("reject", [name]) => {
            client.ask(&Request::RejectSkill { id: find(&client, name, true)? })?;
            println!("rejected {name}");
        }
        ("on" | "off", rest) => {
            let given = Given::read(rest, &["project"], &[])?;
            if given.rest.is_empty() {
                return Err("which skills?".into());
            }
            let project = given.project(&client)?;
            client.ask(&Request::SwitchSkills { project: project.clone(), names: given.rest, on: what == "on" })?;
            println!("switched {what} in {project}");
        }
        ("remove", [name]) => {
            client.ask(&Request::RemoveSkill { name: name.clone() })?;
            println!("removed {name}; a copy stays in bobs' own data");
        }
        ("folder", []) => println!("{}", folder(&client, None)?),
        ("folder", [path]) => {
            let path = std::path::absolute(path).map_err(|e| format!("{path}: {e}"))?;
            client.ask(&Request::SkillFolder { folder: Some(path.to_str().ok_or("the folder's name isn't valid text")?.into()) })?;
            println!("the shared skills are now in {}; the old folder is still there", folder(&client, None)?);
        }
        _ => return Err("that isn't how it goes. Try `bobs help`".into()),
    }
    Ok(())
}

fn one_line(text: &str) -> String {
    printable(text).replace('\n', " ")
}

fn all(client: &Client) -> Result<Vec<SkillInfo>, String> {
    Ok(overview(client)?.skills)
}

fn folder(client: &Client, folder: Option<String>) -> Result<String, String> {
    match client.ask(&Request::SkillFolder { folder })? {
        Reply::SkillFolder { folder } => Ok(printable(&folder)),
        _ => Err(STRANGE.into()),
    }
}

fn view(client: &Client, id: &str) -> Result<(SkillInfo, Vec<SkillFile>), String> {
    match client.ask(&Request::Skill { id: id.into() })? {
        Reply::Skill { skill, files } => Ok((skill, files)),
        _ => Err(STRANGE.into()),
    }
}

/// The id of a skill by its name. If one waits, that's the one that's meant.
fn find(client: &Client, name: &str, waiting: bool) -> Result<String, String> {
    let all = all(client)?;
    let ids: Vec<_> =
        all.iter().filter(|s| s.name == name || s.waiting.as_deref() == Some(name)).filter_map(|s| s.waiting.clone()).collect();
    match &ids[..] {
        [id] => Ok(id.clone()),
        [] if !waiting && all.iter().any(|s| s.name == name) => Ok(name.into()),
        [] => Err(format!("there's no skill {name}{}", if waiting { " that waits for you" } else { "" })),
        _ => Err(format!("there are several; say which: {}", ids.join(", "))),
    }
}

fn show(skill: &SkillInfo, files: &[SkillFile]) {
    println!("{}: {}", skill.name, one_line(&skill.description));
    if let Some(licence) = &skill.licence {
        println!("Licence: {}", one_line(licence));
    }
    if skill.scripts > 0 {
        println!(
            "! It has {} script{}. Claude Code runs them with your permissions.",
            skill.scripts,
            if skill.scripts == 1 { "" } else { "s" }
        );
    }
    for warning in &skill.warnings {
        println!("! {}", one_line(warning));
    }
    for file in files {
        println!("\n=== {}{}", one_line(&file.path), if file.script { "  (script)" } else { "" });
        for (mark, line) in &file.lines {
            println!("{mark} {}", printable(line));
        }
    }
}

fn add(client: &Client, place: &str, names: &[String]) -> Result<(), String> {
    let local = Path::new(place).canonicalize().ok().and_then(|p| p.to_str().map(String::from));
    let place = if place == "installed" { None } else { Some(local.unwrap_or(place.into())) };
    let Reply::SkillOffers { offers } = client.ask(&Request::OfferSkills { place })? else { return Err(STRANGE.into()) };
    if names.is_empty() {
        offers.iter().for_each(offer);
        println!("\nAdd the names of the ones you want to that command. Each then waits for your approval.");
        return Ok(());
    }
    for name in names {
        let path = match offers.iter().filter(|o| o.name == *name).collect::<Vec<_>>()[..] {
            [] => return Err(format!("there's no skill {name} there")),
            [one] => one.path.clone(),
            _ => return Err(format!("there are several called {name} there; give the folder of the one you want")),
        };
        match client.ask(&Request::AddSkill { path })? {
            Reply::SkillAdded { id: Some(_) } => println!("{name} waits for you: `bobs skill approve {name}` shows it first"),
            _ => println!("{name} is shared already"),
        }
    }
    Ok(())
}

fn offer(o: &SkillOffer) {
    let mut about = Vec::new();
    about.extend(o.have.then(|| "shared already".to_string()));
    about.extend((o.scripts > 0).then(|| format!("{} scripts", o.scripts)));
    about.extend(o.licence.as_ref().map(|l| format!("licence: {}", one_line(l))));
    about.extend(o.limited.then(|| "may not be shared publicly".to_string()));
    about.extend(o.problem.as_ref().map(|p| format!("can't be added: {}", one_line(p))));
    println!("{}  [{}]\n    {}", one_line(&o.name), about.join("; "), one_line(&o.description));
}
