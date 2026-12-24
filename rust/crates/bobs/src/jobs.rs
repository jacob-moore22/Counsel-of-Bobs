//! The commands for jobs and for a project's memory.

use crate::client::Client;
use crate::commands::Given;
use bobs_proto::{Job, JobId, JobState, MemoryChange, MemoryEntry, MemoryKind, Reply, Request, StepKind, StepState, printable};
use bobs_store::Paths;
use std::collections::BTreeMap;
use std::process::ExitCode;

const STRANGE: &str = "the daemon gave a strange answer";

pub fn list(paths: Paths, arguments: &[String]) -> Result<(), String> {
    let given = Given::read(arguments, &["project"], &[])?;
    given.no_more(0)?;
    let client = Client::start(paths)?;
    let project = given.project(&client)?;
    for job in all(&client, &project)?.iter().rev() {
        println!("{}  {}  [{}]", job.id, printable(&job.title), state(job));
    }
    Ok(())
}

pub fn run(paths: Paths, arguments: &[String]) -> Result<ExitCode, String> {
    let given = Given::read(arguments, &["project"], &["detach"])?;
    let (what, rest) = given.rest.split_first().ok_or("do what? Try `bobs help`")?;
    let client = Client::start(paths)?;
    let project = given.project(&client)?;
    let number = || -> Result<JobId, String> {
        let n = rest.first().ok_or("which job? `bobs jobs` lists them")?;
        n.parse().map_err(|_| format!("{n} isn't a job's number"))
    };
    let request = match what.as_str() {
        "new" => Request::StartJob { project: project.clone(), text: rest.join(" ") },
        "resume" | "answer" => Request::ResumeJob { project: project.clone(), job: number()?, answer: rest[1..].join(" ") },
        "stop" => {
            client.ask(&Request::StopJob { project, job: number()? })?;
            println!("stopping");
            return Ok(ExitCode::SUCCESS);
        }
        "show" => {
            show(&ask(&client, &Request::Job { project, job: number()? })?);
            return Ok(ExitCode::SUCCESS);
        }
        "watch" => return watch(&client, &project, number()?),
        _ => return Err(format!("there's no `job {what}`. Try `bobs help`")),
    };
    let job = ask(&client, &request)?;
    println!("job {}: {}", job.id, printable(&job.title));
    if given.flag("detach") { Ok(ExitCode::SUCCESS) } else { watch(&client, &project, job.id) }
}

fn ask(client: &Client, request: &Request) -> Result<Job, String> {
    if let Reply::Job { job } = client.ask(request)? { Ok(job) } else { Err(STRANGE.into()) }
}

fn all(client: &Client, project: &str) -> Result<Vec<Job>, String> {
    let all = crate::commands::overview(client)?.projects.into_iter().find(|p| p.project.name == project);
    all.map(|p| p.jobs).ok_or(format!("there's no project called {project}"))
}

fn state(job: &Job) -> String {
    let done = job.steps.iter().filter(|s| s.state == StepState::Done).count();
    match job.state {
        JobState::Planning => "planning".into(),
        JobState::Working => format!("working, {done} of {} steps done", job.steps.len()),
        JobState::NeedsYou => "needs you".into(),
        JobState::Stopped if job.note.is_empty() => "stopped".into(),
        JobState::Stopped => format!("stopped: {}", printable(&job.note)),
        JobState::Done => "done".into(),
    }
}

fn show(job: &Job) {
    println!("job {}: {}  [{}]\n\n{}", job.id, printable(&job.title), state(job), printable(&job.asked));
    for s in &job.steps {
        let who = s.card.as_ref().map_or(String::new(), |c| format!(", {c}"));
        let runs = s.runs.iter().map(ToString::to_string).collect::<Vec<_>>().join(", ");
        let runs = if runs.is_empty() { String::new() } else { format!(", run {runs}") };
        println!("\n=== {}: {}  [{}{who}{runs}]", s.id, printable(&s.title), step_state(s.state));
        for text in [&s.task, &s.report].into_iter().filter(|t| !t.is_empty()) {
            println!("\n{}", printable(text));
        }
    }
}

fn step_state(state: StepState) -> &'static str {
    match state {
        StepState::Todo => "to do",
        StepState::Running => "working",
        StepState::Waiting => "waits for your answer",
        StepState::Failed => "failed",
        StepState::Done => "done",
    }
}

/// Say what happens in a job until nothing does.
fn watch(client: &Client, project: &str, id: JobId) -> Result<ExitCode, String> {
    let mut seen: BTreeMap<String, (StepState, Option<String>)> = BTreeMap::new();
    for reply in client.stream(&Request::Overview { follow: true })? {
        let Reply::Overview(overview) = reply? else { continue };
        let Some(state) = overview.projects.iter().find(|p| p.project.name == project) else { return Err("the project is gone".into()) };
        let Some(job) = state.jobs.iter().find(|j| j.id == id) else { return Err(format!("there's no job {id}")) };
        for s in &job.steps {
            let now = (s.state, s.card.clone());
            if s.state != StepState::Todo && seen.get(&s.id) != Some(&now) {
                let who = s.card.as_deref().unwrap_or("nobody");
                println!("{:<8} {}: {who}, {}", s.id, printable(&s.title), step_state(s.state));
                seen.insert(s.id.clone(), now);
            }
        }
        // Something can still be working next to a step that waits for you.
        if job.is_active() || job.steps.iter().any(|s| s.state == StepState::Running) {
            continue;
        }
        return Ok(match job.state {
            JobState::Done => {
                let job = ask(client, &Request::Job { project: project.into(), job: id })?;
                let report = job.steps.iter().find(|s| s.kind == StepKind::Finish).map(|s| s.report.as_str());
                println!("\n{}", printable(report.unwrap_or_default()));
                ExitCode::SUCCESS
            }
            JobState::NeedsYou => {
                println!("\n{}\n\nGo on with: bobs job answer {id} YOUR ANSWER", printable(&job.note));
                ExitCode::from(2)
            }
            _ => {
                println!("\n{}. `bobs job resume {id}` goes on with it.", self::state(job));
                ExitCode::FAILURE
            }
        });
    }
    Err("the daemon stopped".into())
}

pub fn memory(paths: Paths, arguments: &[String]) -> Result<(), String> {
    let given = Given::read(arguments, &["project", "kind"], &["all"])?;
    let client = Client::start(paths)?;
    let project = given.project(&client)?;
    let words: Vec<_> = given.rest.iter().map(String::as_str).collect();
    let change = match &words[..] {
        [] => None,
        ["add", text @ ..] if !text.is_empty() => {
            let kind = given.value("kind").unwrap_or("fact");
            let kind = MemoryKind::parse(kind).ok_or(format!("{kind} isn't a kind; there are fact, decision, convention and lesson"))?;
            Some(MemoryChange::Add { kind, text: text.join(" ") })
        }
        ["edit", name, text @ ..] if !text.is_empty() => Some(MemoryChange::Edit { name: (*name).into(), text: text.join(" ") }),
        ["pin", name] => Some(MemoryChange::Pin { name: (*name).into(), on: true }),
        ["unpin", name] => Some(MemoryChange::Pin { name: (*name).into(), on: false }),
        ["retire", name] => Some(MemoryChange::Retire { name: (*name).into() }),
        ["restore", name] => Some(MemoryChange::Restore { name: (*name).into() }),
        _ => return Err("that isn't how it goes. Try `bobs help`".into()),
    };
    let Reply::Memory { entries } = client.ask(&Request::Memory { project, change })? else { return Err(STRANGE.into()) };
    entries.iter().filter(|e| e.retired.is_none() || given.flag("all")).for_each(note);
    Ok(())
}

fn note(e: &MemoryEntry) {
    let pinned = if e.pinned { ", pinned" } else { "" };
    let retired = e.retired.as_ref().map_or(String::new(), |why| format!(", retired: {why}"));
    println!(
        "{}  [{}{pinned}, {}, from {} by {}{retired}]\n    {}",
        e.name,
        e.kind.name(),
        e.date,
        e.from,
        e.by,
        printable(&e.text).replace('\n', "\n    ")
    );
}
