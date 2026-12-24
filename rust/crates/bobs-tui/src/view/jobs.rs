use super::{Area, HEADER, capital, clip, describe, duration, frame, layout, printable, scrolled};
use crate::app::App;
use crate::jobs::{progress, step_facts};
use crate::screen::{Screen, Style};
use crate::text::Line;
use bobs_proto::{Job, JobState, StepState};

const TOP: usize = HEADER + 4;

fn line(text: &str) -> String {
    printable(text).replace(['\n', '\t'], " ")
}

fn color(job: &Job) -> Style {
    match job.state {
        JobState::NeedsYou => Style::ASK,
        JobState::Stopped if job.needs_you() => Style::ASK,
        JobState::Stopped => Style::DIM,
        JobState::Done => Style::TEXT,
        JobState::Planning | JobState::Working => Style::GOOD,
    }
}

pub fn jobs(app: &mut App, s: &mut Screen) {
    let Some(jobs) = &app.jobs else { return };
    if let Some(open) = &jobs.open {
        if let Some(job) = app.job(open.id).cloned() {
            one(app, &job, s);
        }
        return;
    }
    let (w, all) = (s.width - 1, app.job_list());
    s.put(3, HEADER + 1, w, &format!("Jobs in {}", app.project.as_deref().unwrap_or_default()), Style::WHITE);
    let hint = "For work with several parts: the lead plans it, the cards do it, another card checks it. Press n for a new one.";
    s.put(3, HEADER + 2, w, hint, Style::DIM);
    if all.is_empty() {
        s.put(3, TOP, w, "None yet.", Style::DIM);
    }
    let fits = (s.height.saturating_sub(TOP + 2) / 2).max(1);
    let first = (jobs.row + 1).saturating_sub(fits);
    for (i, job) in all.iter().enumerate().skip(first).take(fits) {
        let (y, on) = (TOP + (i - first) * 2, i == jobs.row);
        let x = s.put(1, y, w, if on { "▶ " } else { "  " }, Style::ACCENT);
        let x = s.put(x, y, w, &format!("{} ", job.id), Style::DIM);
        let x = s.put(x, y, w, &line(&job.title), if on { Style::WHITE } else { Style::BRIGHT });
        let x = s.put(x + 1, y, w, &format!("[{}]", progress(job)), color(job));
        let ago = duration(app.now.saturating_sub(job.ended.max(job.created)));
        s.put(x + 2, y, w, &format!("{ago} ago"), Style::DIM);
        let below = if job.note.is_empty() { &job.asked } else { &job.note };
        s.put(5, y + 1, w, &clip(&line(below), w.saturating_sub(5)), if on { Style::TEXT } else { Style::DIM });
    }
}

/// A job: its steps, and what happens in the one that's selected.
fn one(app: &mut App, job: &Job, s: &mut Screen) {
    let w = s.width - 1;
    let x = s.put(3, HEADER + 1, w, &format!("Job {}: {}", job.id, line(&job.title)), Style::WHITE);
    s.put(x + 1, HEADER + 1, w, &format!("[{}]", progress(job)), color(job));
    let mut y = HEADER + 2;
    if !job.note.is_empty() {
        for l in layout(&printable(&job.note), w.saturating_sub(4), Style::ASK).iter().take(3) {
            s.spans(3, y, w, l);
            y += 1;
        }
    }
    let Some(open) = app.jobs.as_ref().and_then(|j| j.open.as_ref()) else { return };
    let at = open.shown(job);
    // At least half of the screen is for what happens.
    let most = ((s.height - y) / 2).saturating_sub(1).max(1);
    let first = (at + 1).saturating_sub(most);
    for (i, step) in job.steps.iter().enumerate().skip(first).take(most) {
        let on = i == at;
        let (mark, style) = match step.state {
            StepState::Todo => ("·", Style::DIM),
            StepState::Running => ("●", Style::GOOD),
            StepState::Waiting => ("?", Style::ASK),
            StepState::Failed => ("✗", Style::BAD),
            StepState::Done => ("✓", Style::GOOD),
        };
        let x = s.put(1, y, w, if on { "▶ " } else { "  " }, Style::ACCENT);
        let x = s.put(x, y, w, &format!("{mark} "), style);
        let title = if step.state == StepState::Todo && !on { Style::TEXT } else { Style::BRIGHT };
        let x = s.put(x, y, w, &line(&step.title), if on { Style::WHITE } else { title });
        s.put(x + 2, y, w, &step_facts(step), Style::DIM);
        y += 1;
    }
    let area = Area { x: 0, y, w: s.width, h: s.height.saturating_sub(y + 1) };
    if area.h < 3 {
        return;
    }
    let step = &job.steps[at];
    frame(s, area, false);
    s.put(2, y, w, &format!(" {} ", line(&step.title).to_uppercase()), Style::WHITE);
    let wide = area.w.saturating_sub(4);
    let chat = format!("#{}", job.id);
    let messages: Vec<_> = app.model.chat(&chat).iter().filter(|m| step.runs.contains(&m.run)).map(|m| m.lines(wide)).collect();
    let mut tail: Vec<Line> = Vec::new();
    for (who, live) in app.model.live(&chat).filter(|(_, live)| step.runs.contains(&live.run)) {
        let time = duration(app.now.saturating_sub(live.action_since));
        let text = clip(&format!("{}: {}", capital(who), describe(live)), wide.saturating_sub(time.len() + 4));
        tail.push(vec![(Style::GOOD, "● ".into()), (Style::DIM, format!("{text}  {time}"))]);
    }
    if messages.is_empty() && tail.is_empty() {
        tail.push(vec![(
            Style::DIM,
            if step.runs.is_empty() { "Not begun yet." } else { "Its messages are too far back to show." }.into(),
        )]);
    }
    if let Some(open) = app.jobs.as_mut().and_then(|j| j.open.as_mut()) {
        scrolled(s, area, &messages, &tail, &mut open.scroll);
    }
}

pub fn notes(app: &App, s: &mut Screen) {
    let Some(notes) = &app.notes else { return };
    let w = s.width - 1;
    s.put(3, HEADER + 1, w, &format!("What your agents know about {}", app.project.as_deref().unwrap_or_default()), Style::WHITE);
    let hint = "They get the pinned notes and those that fit their work, and add new ones. The files are in .bobs/memory in the project.";
    s.put(3, HEADER + 2, w, hint, Style::DIM);
    let shown = notes.shown();
    if shown.is_empty() {
        let text =
            if notes.all.is_none() { "Looking..." } else { "Nothing yet. Press n to write something, or tell an agent to remember it." };
        s.put(3, TOP, w, text, Style::DIM);
    }
    let mut lines: Vec<(bool, Line)> = Vec::new();
    for (i, e) in shown.iter().enumerate() {
        let on = i == notes.row;
        let from = if e.from == e.by || e.from.is_empty() { e.by.clone() } else { format!("{}, {}", e.by, e.from) };
        let mut head = vec![
            (Style::ACCENT, if on { "▶ " } else { "  " }.to_string()),
            (if on { Style::WHITE } else { Style::BRIGHT }, e.kind.name().to_uppercase()),
            (Style::DIM, format!("  {}  {}", line(&from), e.date)),
        ];
        head.extend(e.pinned.then(|| (Style::WARN, "  [PINNED]".into())));
        head.extend(e.retired.as_ref().map(|why| (Style::BAD, format!("  [RETIRED: {}]", line(why)))));
        lines.push((on, head));
        let style = if on { Style::TEXT } else { Style::DIM };
        for mut l in layout(&printable(&e.text), w.saturating_sub(6), style) {
            l.insert(0, (style, "    ".into()));
            lines.push((on, l));
        }
    }
    let fits = s.height.saturating_sub(TOP + 1);
    let end = lines.iter().rposition(|(on, _)| *on).map_or(0, |i| i + 1);
    let start = lines.iter().position(|(on, _)| *on).unwrap_or(0);
    let top = end.saturating_sub(fits).min(start);
    for (i, (_, l)) in lines.iter().skip(top).take(fits).enumerate() {
        s.spans(1, TOP + i, w, l);
    }
}
