//! The plain command line.

use crate::client::{Client, Replies};
use crate::show::Show;
use crate::{daemon, doctor};
use bobs_models::OpenAiServer;
use bobs_proto::{Card, CardKind, EndState, ModelServer, Project, Reply, Request, What, printable};
use bobs_store::Paths;
use std::path::Path;
use std::process::ExitCode;

const HELP: &str = "\
bobs - AI agents that work on your projects

  bobs project add FOLDER [NAME]     add a project
  bobs projects                      list them
  bobs card add NAME --url URL       add a model server, such as http://127.0.0.1:8001/v1
       [--model M] [--context N] [--max-tokens N] [--vision]
  bobs cards                         list them
  bobs send CARD MESSAGE...          give a card something to do, and watch
       [--project P] [--fresh] [--detach]
  bobs watch [--run N] [--all]       watch a project
       [--project P]
  bobs stop [--project P]            stop what's working there
  bobs status                        what's working now
  bobs doctor                        check that everything works
  bobs shutdown                      stop everything, and the daemon

Without --project, it's the project whose folder you're in. Ctrl-C only stops watching; the work goes on.
Put -- before a message that starts with --.";

type Done = Result<ExitCode, String>;

pub fn run(arguments: &[String]) -> Done {
    let paths = Paths::from_env()?;
    let (command, rest) = arguments.split_first().map_or(("help", &[][..]), |(c, r)| (c.as_str(), r));
    match (command, rest.first().map(String::as_str)) {
        ("help" | "--help" | "-h", _) => println!("{HELP}"),
        ("--version" | "version", _) => println!("bobs {}", env!("CARGO_PKG_VERSION")),
        ("daemon", None) => daemon::run(&paths)?,
        ("doctor", None) => return Ok(if doctor::run(&paths)? { ExitCode::SUCCESS } else { ExitCode::FAILURE }),
        ("project", Some("add")) => add_project(paths, &rest[1..])?,
        ("card", Some("add")) => add_card(paths, &rest[1..])?,
        ("projects", None) => {
            for p in projects(&Client::start(paths)?)? {
                println!("{}  {}", p.name, printable(&p.folder));
            }
        }
        ("cards", None) => {
            if let Reply::Cards { cards } = Client::start(paths)?.ask(&Request::Cards)? {
                for card in cards {
                    let CardKind::ModelServer(s) = &card.kind;
                    println!("{}  {} at {} ({} tokens of context)", card.name, printable(&s.model), printable(&s.url), s.context);
                }
            }
        }
        ("status", None) => status(paths)?,
        ("send", _) => return send(paths, rest),
        ("watch", _) => return watch(paths, rest),
        ("stop", _) => {
            let given = Given::read(rest, &["project"], &[])?;
            given.no_more(0)?;
            let client = Client::start(paths)?;
            let project = given.project(&client)?;
            client.ask(&Request::Stop { project })?;
            println!("stopping");
        }
        ("shutdown", None) => match Client::existing(paths)? {
            Some(client) => {
                client.ask(&Request::Shutdown)?;
                println!("stopped");
            }
            None => println!("it isn't running"),
        },
        _ => return Err(format!("no such command: {}. Try `bobs help`", arguments.join(" "))),
    }
    Ok(ExitCode::SUCCESS)
}

/// What came after a command: `--name value`, `--flag` and the rest.
struct Given {
    values: Vec<(String, String)>,
    flags: Vec<String>,
    rest: Vec<String>,
}

impl Given {
    fn read(arguments: &[String], values: &[&str], flags: &[&str]) -> Result<Self, String> {
        let mut given = Given { values: Vec::new(), flags: Vec::new(), rest: Vec::new() };
        let mut all = arguments.iter();
        while let Some(argument) = all.next() {
            match argument.strip_prefix("--") {
                Some("") => given.rest.extend(all.by_ref().cloned()),
                Some(name) if flags.contains(&name) => given.flags.push(name.into()),
                Some(name) if values.contains(&name) => {
                    given.values.push((name.into(), all.next().ok_or(format!("--{name} needs a value"))?.clone()));
                }
                Some(_) => return Err(format!("{argument} isn't an option here")),
                None => given.rest.push(argument.clone()),
            }
        }
        Ok(given)
    }

    fn flag(&self, name: &str) -> bool {
        self.flags.iter().any(|f| f == name)
    }

    fn value(&self, name: &str) -> Option<&str> {
        self.values.iter().find(|(n, _)| n == name).map(|(_, v)| v.as_str())
    }

    fn number(&self, name: &str) -> Result<Option<u64>, String> {
        self.value(name).map(|v| v.parse().map_err(|_| format!("--{name} must be a number"))).transpose()
    }

    fn no_more(&self, most: usize) -> Result<(), String> {
        self.rest.get(most).map_or(Ok(()), |extra| Err(format!("what's \"{extra}\" for? Try `bobs help`")))
    }

    /// The project that was named, or the one this folder is in.
    fn project(&self, client: &Client) -> Result<String, String> {
        if let Some(name) = self.value("project") {
            return Ok(name.into());
        }
        let here = std::env::current_dir().and_then(|d| d.canonicalize()).map_err(|e| e.to_string())?;
        let found = projects(client)?.into_iter().find(|p| here.starts_with(&p.folder));
        found.map(|p| p.name).ok_or("this folder isn't in a project; use --project, or `bobs project add .`".into())
    }
}

fn projects(client: &Client) -> Result<Vec<Project>, String> {
    match client.ask(&Request::Projects)? {
        Reply::Projects { projects } => Ok(projects),
        _ => Err("the daemon gave a strange answer".into()),
    }
}

fn add_project(paths: Paths, arguments: &[String]) -> Result<(), String> {
    let given = Given::read(arguments, &[], &[])?;
    given.no_more(2)?;
    let folder = given.rest.first().ok_or("which folder?")?;
    let folder = Path::new(folder).canonicalize().map_err(|e| format!("{folder}: {e}"))?;
    let name = match given.rest.get(1) {
        Some(name) => name.clone(),
        None => folder.file_name().unwrap_or_default().to_string_lossy().to_lowercase().replace([' ', '.'], "-"),
    };
    let project = Project { name, folder: folder.to_str().ok_or("the folder's name isn't valid text")?.into() };
    Client::start(paths)?.ask(&Request::AddProject { project: project.clone() })?;
    println!("added {}", project.name);
    Ok(())
}

fn add_card(paths: Paths, arguments: &[String]) -> Result<(), String> {
    let given = Given::read(arguments, &["url", "model", "context", "max-tokens"], &["vision"])?;
    given.no_more(1)?;
    let name = given.rest.first().ok_or("what's the card called?")?.clone();
    let url = given.value("url").ok_or("where's the server? Use --url")?.to_string();
    let models = OpenAiServer::models(&url).map_err(|e| e.to_string())?;
    let (model, real) = match (given.value("model"), models.as_slice()) {
        (None, [only]) => only.clone(),
        (Some(name), all) => all.iter().find(|(n, _)| n == name).cloned().ok_or(format!("the server doesn't have {name}"))?,
        (None, all) => {
            let names: Vec<_> = all.iter().map(|(n, _)| n.as_str()).collect();
            return Err(format!("choose one with --model: {}", names.join(", ")));
        }
    };
    let context = given.number("context")?.or(real).ok_or("the server doesn't say how much context it has; use --context")?;
    let max_tokens = given.number("max-tokens")?.unwrap_or(8000.min(context / 4));
    let server = ModelServer { url, model, context, vision: given.flag("vision"), max_tokens };
    println!("{name}: {} with {context} tokens of context", printable(&server.model));
    Client::start(paths)?.ask(&Request::AddCard { card: Card { name, kind: CardKind::ModelServer(server) } })?;
    Ok(())
}

fn status(paths: Paths) -> Result<(), String> {
    let Some(client) = Client::existing(paths)? else {
        println!("the daemon isn't running");
        return Ok(());
    };
    if let Reply::Status { running, .. } = client.ask(&Request::Status)? {
        if running.is_empty() {
            println!("nothing is working");
        }
        for r in running {
            println!("{}  {} is working (run {})", r.project, r.agent, r.run);
        }
    }
    Ok(())
}

fn send(paths: Paths, arguments: &[String]) -> Done {
    let given = Given::read(arguments, &["project"], &["fresh", "detach"])?;
    let (card, words) = given.rest.split_first().ok_or("send it to which card?")?;
    let client = Client::start(paths)?;
    let request = Request::Send {
        project: given.project(&client)?,
        card: card.clone(),
        text: words.join(" "),
        fresh: given.flag("fresh"),
        follow: !given.flag("detach"),
    };
    let mut replies = client.stream(&request)?;
    match replies.next() {
        Some(Ok(Reply::Started { run, joined })) => {
            if joined {
                eprintln!("{card} is already working (run {run}) and gets this at its next move.");
            } else if given.flag("detach") {
                println!("run {run}");
            }
        }
        Some(Err(why)) => return Err(why),
        _ => return Err("the daemon gave a strange answer".into()),
    }
    if given.flag("detach") { Ok(ExitCode::SUCCESS) } else { follow(replies, false) }
}

fn watch(paths: Paths, arguments: &[String]) -> Done {
    let given = Given::read(arguments, &["project", "run"], &["all"])?;
    given.no_more(0)?;
    let client = Client::start(paths)?;
    let run = given.number("run")?;
    let after = (run.is_some() || given.flag("all")).then_some(0);
    let replies = client.stream(&Request::Watch { project: given.project(&client)?, run, after })?;
    follow(replies, true)
}

/// Show events until there are no more. The exit code says how the run ended.
fn follow(replies: Replies, names: bool) -> Done {
    let (mut show, mut code) = (Show::new(names), None);
    for reply in replies {
        if let Reply::Event { event } = reply? {
            if show.event(&event).is_err() {
                return Ok(ExitCode::SUCCESS); // whoever was reading has gone, as with `| head`
            }
            if let What::Ended { state, .. } = event.what {
                code = Some(match state {
                    EndState::Done => ExitCode::SUCCESS,
                    EndState::Blocked => ExitCode::from(2),
                    EndState::Stopped | EndState::Error => ExitCode::FAILURE,
                });
            }
        }
    }
    code.ok_or("the daemon stopped".into())
}
