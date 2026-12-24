//! How a job goes, as plain decisions about its data: reading a plan, what comes next, and what the end of a step means.
//! Nothing here starts anything or touches the disk.

use crate::board::Member;
use bobs_proto::json::{self, Value};
use bobs_proto::{EndState, Job, JobId, JobState, Role, Step, StepKind, StepState, printable};
use std::collections::BTreeMap;

const MAX_STEPS: usize = 12;
/// How often the lead can correct a plan that can't be used.
const PLANS: usize = 3;
/// How often a review can send work back.
const FIXES: usize = 2;
/// How often bobs can be cut off in the same step before it asks. Something in there may be the cause.
const RESTARTS: u32 = 2;
/// How much of an earlier step's report goes along, in bytes.
const REPORT: usize = 6_000;

pub const NOBODY: &str = "Nobody else could check this.";

fn step(id: &str, kind: StepKind, title: &str, role: Role, needs: Vec<String>) -> Step {
    Step {
        id: id.into(),
        kind,
        title: title.into(),
        role,
        task: String::new(),
        needs,
        state: StepState::Todo,
        card: None,
        failed: Vec::new(),
        runs: Vec::new(),
        report: String::new(),
        say: String::new(),
    }
}

/// The first line of a text, not too long.
fn title(text: &str) -> String {
    let line = printable(text).split_whitespace().collect::<Vec<_>>().join(" ");
    if line.chars().count() > 70 { line.chars().take(67).collect::<String>() + "..." } else { line }
}

pub fn shorten(text: &str, room: usize) -> String {
    if text.len() <= room {
        return text.into();
    }
    let (start, end) = (text.floor_char_boundary(room / 2), text.ceil_char_boundary(text.len() - room / 2));
    format!("{}\n[... some of it is left out ...]\n{}", &text[..start], &text[end..])
}

pub fn new(id: JobId, asked: &str, now: u64) -> Job {
    Job {
        id,
        title: title(asked),
        asked: asked.into(),
        state: JobState::Planning,
        note: String::new(),
        created: now,
        ended: 0,
        steps: vec![step("plan", StepKind::Plan, "Make a plan", Role::Lead, Vec::new())],
        answers: Vec::new(),
        restarts: 0,
    }
}

/// A plan that a lead wrote.
#[derive(Debug, PartialEq)]
struct Plan {
    title: Option<String>,
    steps: Vec<Step>,
}

/// Read the JSON in an answer. An error says what the lead has to change.
fn read(answer: &str) -> Result<Plan, String> {
    let none = "there's no JSON object in it";
    let (from, to) = (answer.find('{').ok_or(none)?, answer.rfind('}').ok_or(none)?);
    let plan: Value = json::from_str(answer.get(from..=to).ok_or(none)?).map_err(|e| format!("the JSON has a mistake in it: {e}"))?;
    let given = plan["steps"].as_array().filter(|s| !s.is_empty()).ok_or("it needs a list called steps with at least one step")?;
    if given.len() > MAX_STEPS {
        return Err(format!("it has {} steps, and {MAX_STEPS} is the most", given.len()));
    }
    let text = |v: &Value| match v {
        Value::String(s) => s.trim().to_string(),
        Value::Number(n) => n.to_string(),
        _ => String::new(),
    };
    // Our own ids, so theirs can be anything.
    let mut ids = BTreeMap::new();
    for (i, s) in given.iter().enumerate() {
        let theirs = Some(text(&s["id"])).filter(|t| !t.is_empty()).unwrap_or((i + 1).to_string());
        if ids.insert(theirs.clone(), (i + 1).to_string()).is_some() {
            return Err(format!("two steps have the id {theirs}"));
        }
    }
    let mut steps = Vec::new();
    for (i, s) in given.iter().enumerate() {
        let task = text(&s["task"]);
        if task.is_empty() {
            return Err(format!("step {} has no task", i + 1));
        }
        let role = match text(&s["role"]).as_str() {
            "" => Role::Worker,
            name => Role::parse(name)
                .filter(|r| matches!(r, Role::Worker | Role::Researcher))
                .ok_or(format!("step {} has the role {name}, but it can only be worker or researcher", i + 1))?,
        };
        let needs = match &s["needs"] {
            Value::Array(all) => all.iter().map(text).collect(),
            Value::Null => Vec::new(),
            one => vec![text(one)],
        };
        let known = |n: &String| ids.get(n).cloned().ok_or(format!("step {} needs {n}, which isn't in the plan", i + 1));
        let needs = needs.iter().filter(|n| !n.is_empty()).map(known).collect::<Result<Vec<_>, _>>()?;
        let name = Some(text(&s["title"])).filter(|t| !t.is_empty()).unwrap_or(task.clone());
        steps.push(Step { task, ..step(&(i + 1).to_string(), StepKind::Work, &title(&name), role, needs) });
    }
    let mut done: Vec<&str> = Vec::new();
    while let Some(next) = steps.iter().find(|s| !done.contains(&s.id.as_str()) && s.needs.iter().all(|n| done.contains(&n.as_str()))) {
        done.push(&next.id);
    }
    if done.len() < steps.len() {
        return Err("some steps wait for each other in a circle".into());
    }
    Ok(Plan { title: Some(text(&plan["title"])).filter(|t| !t.is_empty()).map(|t| title(&t)), steps })
}

/// Whether a review sends the work back. The last word counts.
fn wants_fix(review: &str) -> bool {
    let upper = review.to_uppercase();
    let after = upper.rsplit_once("VERDICT").map_or("", |(_, after)| after);
    after.trim_start_matches(|c: char| !c.is_ascii_alphabetic()).starts_with("FIX")
}

/// Work out where the job stands from its steps.
fn settle(job: &mut Job, now: u64) {
    if job.state == JobState::Stopped {
        return;
    }
    job.note.clear();
    if let Some(s) = job.steps.iter().find(|s| s.state == StepState::Waiting) {
        (job.state, job.note) = (JobState::NeedsYou, s.report.clone());
    } else if let Some(s) = job.steps.iter().find(|s| s.state == StepState::Failed) {
        (job.state, job.note) = (JobState::NeedsYou, format!("\"{}\" didn't work out. {}", s.title, s.report));
    } else if job.steps.iter().all(|s| s.state == StepState::Done) {
        (job.state, job.ended) = (JobState::Done, now);
    } else {
        job.state = if job.steps[0].state == StepState::Done { JobState::Working } else { JobState::Planning };
    }
}

/// An agent finished a step, or gave up on it.
pub fn ended(job: &mut Job, id: &str, card: &str, state: EndState, text: &str, now: u64) {
    let Some(at) = job.steps.iter().position(|s| s.id == id && s.state == StepState::Running) else { return };
    let s = &mut job.steps[at];
    s.say.clear();
    match state {
        EndState::Done => {
            job.restarts = 0;
            (s.state, s.report) = (StepState::Done, text.into());
            match s.kind {
                StepKind::Plan => planned(job),
                StepKind::Review => reviewed(job, at),
                StepKind::Work | StepKind::Finish => {}
            }
        }
        EndState::Blocked => (s.state, s.report) = (StepState::Waiting, text.into()),
        EndState::Error => {
            s.failed.push(card.into());
            (s.state, s.card, s.report) = (StepState::Todo, None, format!("{card} failed: {text}"));
            s.say = "Another agent began this and failed. Look at what's already there first.".into();
        }
        EndState::Stopped => {
            s.state = StepState::Todo;
            s.say = CUT_OFF.into();
            job.state = JobState::Stopped;
        }
    }
    settle(job, now);
}

const CUT_OFF: &str = "You or another agent began this and was stopped halfway. Look at what's already there first, and go on from that.";

fn planned(job: &mut Job) {
    let plan = &mut job.steps[0];
    match read(&plan.report) {
        Ok(new) => {
            if let Some(title) = new.title {
                job.title = title;
            }
            let all: Vec<_> = new.steps.iter().map(|s| s.id.clone()).collect();
            job.steps.extend(new.steps);
            // Whatever changes the project is checked.
            let last = if job.steps.iter().any(|s| s.role == Role::Worker) {
                job.steps.push(step("review1", StepKind::Review, "Review the work", Role::Reviewer, all));
                vec!["review1".into()]
            } else {
                all
            };
            job.steps.push(step("finish", StepKind::Finish, "Report, and note what was learned", Role::Lead, last));
        }
        Err(why) if plan.runs.len() < PLANS => {
            plan.state = StepState::Todo;
            plan.say = format!("Your last answer can't be used as a plan: {why}. Answer with the corrected JSON object and nothing else.");
        }
        Err(why) => (plan.state, plan.report) = (StepState::Failed, format!("The lead's plan can't be used: {why}.")),
    }
}

fn reviewed(job: &mut Job, at: usize) {
    let round = job.steps.iter().filter(|s| s.kind == StepKind::Review).count();
    if round > FIXES || !wants_fix(&job.steps[at].report) {
        return;
    }
    let (review, fix, again) = (job.steps[at].id.clone(), format!("fix{round}"), format!("review{}", round + 1));
    let mut work = step(&fix, StepKind::Work, "Fix what the review found", Role::Worker, vec![review]);
    work.task = "The review sent the work back. Fix every problem it reports that has to be fixed, and change nothing else. \
                 If one of them isn't a real problem, leave it and say why."
        .into();
    let check = step(&again, StepKind::Review, "Review the fixes", Role::Reviewer, vec![fix]);
    if let Some(finish) = job.steps.iter_mut().find(|s| s.kind == StepKind::Finish) {
        finish.needs = vec![again];
    }
    let end = job.steps.len() - 1;
    job.steps.splice(end..end, [work, check]);
}

/// The steps that can start now.
pub fn ready(job: &Job) -> Vec<String> {
    let done = |id: &String| job.step(id).is_some_and(|s| s.state == StepState::Done);
    let can = |s: &&Step| s.state == StepState::Todo && s.needs.iter().all(done);
    if matches!(job.state, JobState::Stopped | JobState::Done) {
        Vec::new()
    } else {
        job.steps.iter().filter(can).map(|s| s.id.clone()).collect()
    }
}

/// The cards that can do a step, best first. Any of them that's free may have it.
pub fn candidates(job: &Job, s: &Step, team: &[Member]) -> Vec<Member> {
    let worked = |m: &Member| {
        let did = |w: &&Step| w.kind == StepKind::Work && w.role == Role::Worker && w.card.as_ref() == Some(&m.card.name);
        job.steps.iter().any(|w| did(&w))
    };
    let mut left: Vec<_> = team.iter().filter(|m| !s.failed.contains(&m.card.name)).cloned().collect();
    if s.kind == StepKind::Review {
        left.retain(|m| !worked(m)); // nobody checks their own work
    }
    left.sort_by_key(|m| (m.seat.priority, m.card.name.clone()));
    // Whoever began this knows most about it.
    if let Some(m) = left.iter().find(|m| Some(&m.card.name) == s.card.as_ref()) {
        return vec![m.clone()];
    }
    let (fit, mut others): (Vec<_>, Vec<_>) = left.into_iter().partition(|m| m.seat.has(s.role));
    others.sort_by_key(|m| m.seat.has(Role::Lead)); // it has enough to do
    if fit.is_empty() { others } else { fit }
}

/// No card is left for a step.
pub fn nobody(job: &mut Job, id: &str, now: u64) {
    if let Some(s) = job.steps.iter_mut().find(|s| s.id == id) {
        if s.kind == StepKind::Review {
            (s.state, s.card, s.report) = (StepState::Done, None, NOBODY.into());
        } else {
            s.state = StepState::Failed;
            if s.report.is_empty() {
                s.report = "There's no card in this project that can do it.".into();
            }
        }
    }
    settle(job, now);
}

/// The owner answers a question, or has a job go on that stopped or failed.
pub fn resume(job: &mut Job, answer: &str, now: u64) -> Result<(), String> {
    let answer = answer.trim();
    if job.state == JobState::Done {
        return Err("it's done".into());
    }
    if job.is_active() {
        return Err("it's already going on".into());
    }
    if job.state == JobState::Stopped && job.steps.iter().any(|s| s.state == StepState::Running) {
        return Err("it's still stopping; try again in a moment".into());
    }
    if let Some(s) = job.steps.iter_mut().find(|s| s.state == StepState::Waiting) {
        if answer.is_empty() {
            return Err("it needs an answer from you first".into());
        }
        s.state = StepState::Todo;
        s.say = format!("You asked your owner:\n\n{}\n\nYour owner's answer:\n\n{answer}", s.report);
        job.answers.push(format!("Asked: {}\nAnswer: {answer}", shorten(&s.report, 1_000)));
    } else {
        for s in job.steps.iter_mut().filter(|s| s.state == StepState::Failed) {
            (s.state, s.card) = (StepState::Todo, None);
            s.failed.clear();
            if s.kind == StepKind::Plan {
                s.runs.clear(); // it gets its tries again
            }
        }
        if !answer.is_empty() {
            job.answers.push(format!("Your owner added: {answer}"));
        }
    }
    (job.state, job.restarts) = (JobState::Working, 0);
    settle(job, now);
    Ok(())
}

/// Bring a stored job up to date after bobs was closed or cut off. Nobody is working on it now.
pub fn reopen(job: &mut Job) {
    let cut: Vec<_> = job.steps.iter_mut().filter(|s| s.state == StepState::Running).collect();
    if cut.is_empty() {
        return;
    }
    for s in cut {
        (s.state, s.say) = (StepState::Todo, CUT_OFF.into());
    }
    job.restarts += 1;
    if job.is_active() && job.restarts > RESTARTS {
        job.state = JobState::Stopped;
        job.note = format!("bobs was cut off {} times while it worked on this, so it waits for you now", job.restarts);
    }
}

/// What an agent is told to do for a step.
pub fn task(job: &Job, s: &Step, notes: &str) -> String {
    let mut out = match s.kind {
        StepKind::Plan => format!("Plan this job. Your owner asks:\n\n{}\n", job.asked),
        StepKind::Work => format!(
            "Your step of the job, \"{}\":\n\n{}\n\nFor background only, because others do the rest, this is what your owner asked for:\n\n{}\n",
            s.title, s.task, job.asked
        ),
        StepKind::Review => format!("Check this finished work. Your owner asked for:\n\n{}\n", job.asked),
        StepKind::Finish => format!("This job is finished. Your owner asked for:\n\n{}\n", job.asked),
    };
    if !job.answers.is_empty() {
        out += &format!("\nWhat your owner said since:\n\n{}\n", job.answers.join("\n\n"));
    }
    // The last two look at everything, the others at what they build on.
    let all = matches!(s.kind, StepKind::Review | StepKind::Finish);
    let before = job.steps.iter().filter(|o| o.kind != StepKind::Plan && o.state == StepState::Done && (all || s.needs.contains(&o.id)));
    let reports: Vec<_> = before
        .map(|o| {
            let failed = if o.failed.is_empty() { String::new() } else { format!(" (failed before: {})", o.failed.join(", ")) };
            let who = o.card.as_deref().unwrap_or("nobody");
            format!("## {}, by {who}{failed}\n\n{}", o.title, shorten(&o.report, REPORT))
        })
        .collect();
    if !reports.is_empty() {
        out += &format!("\nReports from the steps before:\n\n{}\n", reports.join("\n\n"));
    }
    out += match s.kind {
        StepKind::Plan => PLAN,
        StepKind::Work => "",
        StepKind::Review => REVIEW,
        StepKind::Finish => FINISH,
    };
    if s.kind == StepKind::Finish && !notes.is_empty() {
        out += &format!("\n\nWhat the project's memory has now:\n{notes}");
    }
    if !s.say.is_empty() {
        out += &format!("\n\n{}", s.say);
    }
    out
}

const PLAN: &str = "
Look at the project first, as far as the plan needs it. You can't change anything now. Then answer with one JSON object and nothing else, like this:

{\"title\": \"Prices with discounts\", \"steps\": [
  {\"id\": \"a\", \"title\": \"Add discounts\", \"role\": \"worker\", \"task\": \"In prices.py, give total() a second argument ...\", \"needs\": []},
  {\"id\": \"b\", \"title\": \"Describe it\", \"role\": \"worker\", \"task\": \"In README.md, explain ...\", \"needs\": [\"a\"]}
]}

- Whoever does a step sees its task, what your owner asked for and the reports of the steps in \"needs\", but not this chat. Write each task so it \
stands on its own: which files, what exactly, and how to tell it's done.
- Use as few steps as the work needs. One is often right. Workers change files and go one after another. Researchers only look things up, \
and can work at the same time.
- Don't plan a review or a final report. Those come by themselves.
- Never make up facts for a task. If you can't plan without knowing something only your owner knows, ask with BLOCKED: instead of planning.";

const REVIEW: &str = "
Look at the work itself, not only at the reports, and run its tests if you can. Is what your owner asked for all there, and does it work? \
Report real problems, the worst first, with where they are and why. Don't report matters of taste.
End with a line of its own: VERDICT: PASS, or VERDICT: FIX if something has to be fixed first.";

const FINISH: &str = "
Do two things.

1. Write the report for your owner: what was done, how it was checked, and what's still open or uncertain. Short, and only what the reports \
say or what you looked up yourself.

2. Look back. What would have saved time or prevented a mistake if the agents had known it at the start? Look at failures, at what the review \
found, at what your owner had to answer. For each thing that will matter again in this project, end with a line of its own such as:
REMEMBER lesson: The tests only pass after make db, because they need its tables.
The word after REMEMBER says what it is: fact, decision, convention or lesson. Write it so that it makes sense without this job. Three at most, and none if there's \
nothing new. Not what anyone can see in the code at a glance, and not what this job did.
Tidy the memory too. If a note there is wrong now or says the same as another one, add a line such as:
FORGET name-of-the-note: the tests set up their own tables now";

#[cfg(test)]
mod tests {
    use super::*;
    use bobs_proto::{Card, CardKind, Seat, Subscription};

    fn member(name: &str, roles: &[Role], priority: u32) -> Member {
        let card = Card { name: name.into(), lead: false, kind: CardKind::ClaudeCode(Subscription::default()) };
        Member { card, seat: Seat { roles: roles.to_vec(), priority } }
    }

    fn team() -> Vec<Member> {
        vec![
            member("boss", &[Role::Lead], 50),
            member("qwen", &[Role::Worker, Role::Reviewer], 10),
            member("codex", &[Role::Worker, Role::Reviewer], 20),
        ]
    }

    /// Start the steps that are ready with the best card, and say who does what.
    fn begin(job: &mut Job) -> Vec<(String, String)> {
        let ready = ready(job);
        ready
            .into_iter()
            .map(|id| {
                let who = candidates(job, job.step(&id).unwrap(), &team())[0].card.name.clone();
                let s = job.steps.iter_mut().find(|s| s.id == id).unwrap();
                (s.state, s.card) = (StepState::Running, Some(who.clone()));
                s.runs.push(1);
                (id, who)
            })
            .collect()
    }

    fn end(job: &mut Job, id: &str, state: EndState, text: &str) {
        let card = job.step(id).unwrap().card.clone().unwrap();
        ended(job, id, &card, state, text, 9);
    }

    fn did(job: &mut Job, want: &[(&str, &str)], text: &str) {
        let got = begin(job);
        assert_eq!(got.iter().map(|(a, b)| (a.as_str(), b.as_str())).collect::<Vec<_>>(), want);
        for (id, _) in got {
            end(job, &id, EndState::Done, text);
        }
    }

    const TWO: &str =
        r#"Here you go: {"title": "T", "steps": [{"id": "x", "task": "do x"}, {"id": 7, "task": "do y", "needs": ["x"]}]} Done."#;

    #[test]
    fn plans_are_read_and_mistakes_explained() {
        let plan = read(TWO).unwrap();
        assert_eq!((plan.steps.len(), plan.steps[1].needs[0].as_str()), (2, "1"));
        for (bad, want) in [
            ("I'd rather not", "no JSON"),
            ("} {", "no JSON"),
            (r#"{"steps": ["#, "no JSON"),
            (r#"{"steps": [}"#, "mistake in it"),
            (r#"{"steps": []}"#, "at least one"),
            (r#"{"steps": [{"title": "x"}]}"#, "no task"),
            (r#"{"steps": [{"id": "a", "task": "x"}, {"id": "a", "task": "y"}]}"#, "two steps"),
            (r#"{"steps": [{"task": "x", "needs": ["z"]}]}"#, "isn't in the plan"),
            (r#"{"steps": [{"task": "x", "role": "boss"}]}"#, "role boss"),
            (r#"{"steps": [{"id": "a", "task": "x", "needs": ["b"]}, {"id": "b", "task": "y", "needs": ["a"]}]}"#, "circle"),
        ] {
            let why = read(bad).unwrap_err();
            assert!(why.contains(want), "{bad}: {why}");
        }
    }

    #[test]
    fn looking_things_up_needs_no_review() {
        let mut job = new(1, "x", 1);
        did(&mut job, &[("plan", "boss")], r#"{"steps": [{"task": "x", "role": "researcher"}]}"#);
        did(&mut job, &[("1", "qwen")], "found it");
        assert_eq!(ready(&job), ["finish"]);
    }

    #[test]
    fn a_review_sends_work_back_and_nobody_checks_their_own() {
        let mut job = new(1, "please do it", 1);
        did(&mut job, &[("plan", "boss")], TWO);
        assert_eq!((job.title.as_str(), job.state), ("T", JobState::Working));
        did(&mut job, &[("1", "qwen")], "x is done");
        assert!(task(&job, job.step("2").unwrap(), "").contains("by qwen\n\nx is done"));
        did(&mut job, &[("2", "qwen")], "y is done");
        did(&mut job, &[("review1", "codex")], "Not VERDICT: PASS yet. It's bad.\n**VERDICT: FIX**");
        did(&mut job, &[("fix1", "qwen")], "fixed");
        did(&mut job, &[("review2", "codex")], "VERDICT: PASS");
        did(&mut job, &[("finish", "boss")], "All good.");
        assert_eq!((job.state, job.ended), (JobState::Done, 9));
    }

    #[test]
    fn a_plan_that_cannot_be_used_goes_back_a_few_times() {
        let mut job = new(1, "x", 1);
        did(&mut job, &[("plan", "boss")], "Sure!");
        assert!(task(&job, &job.steps[0], "").contains("no JSON object"));
        did(&mut job, &[("plan", "boss")], "Sure!");
        did(&mut job, &[("plan", "boss")], "Sure!");
        assert!(job.state == JobState::NeedsYou && job.note.contains("can't be used") && ready(&job).is_empty());
        resume(&mut job, "", 2).unwrap();
        did(&mut job, &[("plan", "boss")], TWO);
        assert_eq!(ready(&job), ["1"]);
    }

    #[test]
    fn a_failing_card_is_replaced_and_a_question_waits() {
        let mut job = new(1, "x", 1);
        did(&mut job, &[("plan", "boss")], r#"{"steps": [{"task": "a"}, {"task": "b", "role": "researcher"}]}"#);
        assert_eq!(begin(&mut job).len(), 2);
        end(&mut job, "1", EndState::Error, "server gone");
        end(&mut job, "2", EndState::Blocked, "BLOCKED: which one?");
        assert_eq!((job.state, job.note.as_str()), (JobState::NeedsYou, "BLOCKED: which one?"));
        did(&mut job, &[("1", "codex")], "did a");
        assert!(resume(&mut job, " ", 2).is_err());
        resume(&mut job, "the blue one", 2).unwrap();
        assert!(task(&job, job.step("2").unwrap(), "").contains("the blue one"));
        assert_eq!(begin(&mut job), [("2".to_string(), "qwen".to_string())], "whoever asked goes on");
        end(&mut job, "2", EndState::Done, "blue");
        // qwen only tried, codex did it.
        assert_eq!(begin(&mut job), [("review1".to_string(), "qwen".to_string())]);
    }

    #[test]
    fn without_anyone_left_it_asks_but_a_review_can_be_missed() {
        let mut job = new(1, "x", 1);
        did(&mut job, &[("plan", "boss")], r#"{"steps": [{"task": "a"}]}"#);
        for card in ["qwen", "codex", "boss"] {
            assert_eq!(begin(&mut job), [("1".to_string(), card.to_string())]);
            end(&mut job, "1", EndState::Error, "no");
        }
        assert!(candidates(&job, job.step("1").unwrap(), &team()).is_empty());
        nobody(&mut job, "1", 3);
        assert!(job.state == JobState::NeedsYou && job.note.contains("boss failed: no"));
        resume(&mut job, "", 2).unwrap();
        did(&mut job, &[("1", "qwen")], "a");
        assert!(candidates(&job, job.step("review1").unwrap(), &team()[1..2]).is_empty());
        nobody(&mut job, "review1", 3);
        assert_eq!(ready(&job), ["finish"]);
        assert!(task(&job, job.step("finish").unwrap(), "- x").contains(NOBODY));
    }

    #[test]
    fn stopping_and_being_cut_off_lose_nothing() {
        let mut job = new(1, "x", 1);
        did(&mut job, &[("plan", "boss")], TWO);
        begin(&mut job);
        job.state = JobState::Stopped;
        assert!(resume(&mut job, "", 2).unwrap_err().contains("still stopping"));
        end(&mut job, "1", EndState::Stopped, "stopped");
        assert!(ready(&job).is_empty());
        resume(&mut job, "", 2).unwrap();
        for i in 1..=3 {
            assert_eq!(begin(&mut job), [("1".to_string(), "qwen".to_string())]);
            reopen(&mut job);
            assert_eq!(job.is_active(), i < 3);
        }
        assert!(job.needs_you());
        resume(&mut job, "", 2).unwrap();
        assert!(task(&job, job.step("1").unwrap(), "").contains("stopped halfway"));
        did(&mut job, &[("1", "qwen")], "x");
        assert_eq!(job.restarts, 0);
    }
}
