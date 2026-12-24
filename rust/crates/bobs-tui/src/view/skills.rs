use super::{Area, HEADER, PICK_TOP, clip, layout, printable, text_width};
use crate::app::App;
use crate::screen::{Screen, Style};
use crate::skills::{MORE, Offers, Open};
use bobs_proto::SkillInfo;

/// Each skill takes a line for its name and one for what it's for.
const ROW: usize = 2;

/// The first row that shows, and how many fit.
fn window(row: usize, rows: usize, height: usize) -> (usize, usize) {
    let fits = (height.saturating_sub(PICK_TOP + 2) / ROW).max(1);
    ((row + 1).saturating_sub(fits), fits.min(rows))
}

/// The row at a place on the screen.
pub fn skill_at(row: usize, rows: usize, height: usize, y: usize) -> Option<usize> {
    let (first, fits) = window(row, rows, height);
    y.checked_sub(PICK_TOP).map(|y| y / ROW).filter(|at| *at < fits).map(|at| first + at).filter(|at| *at < rows)
}

fn line(text: &str) -> String {
    printable(text).replace(['\n', '\t'], " ")
}

/// A name, some notes and a line below.
type Row = (String, Vec<(String, Style)>, String);

/// A list where each row has a name, some notes and a line below.
fn list(s: &mut Screen, row: usize, rows: &[Row]) {
    let w = s.width - 1;
    let (first, fits) = window(row, rows.len(), s.height);
    for (i, (name, notes, about)) in rows.iter().enumerate().skip(first).take(fits) {
        let (y, on) = (PICK_TOP + (i - first) * ROW, i == row);
        let x = s.put(1, y, w, if on { "▶ " } else { "  " }, Style::ACCENT);
        let mut x = s.put(x, y, w, &line(name), if on { Style::WHITE } else { Style::BRIGHT });
        for (note, style) in notes {
            x = s.put(x + 2, y, w, &line(note), *style);
        }
        s.put(5, y + 1, w, &clip(&line(about), w.saturating_sub(5)), if on { Style::TEXT } else { Style::DIM });
    }
}

pub fn skills(app: &mut App, s: &mut Screen) {
    if let Some(open) = app.skills.as_mut().and_then(|s| s.open.as_mut()) {
        return reading(open, s);
    }
    let app = &*app;
    let Some(skills) = &app.skills else { return };
    if let Some(offers) = &skills.offers {
        return offered(offers, s);
    }
    let all = &app.overview.skills;
    let w = s.width - 1;
    let project = app.project.as_deref();
    let title = match project {
        Some(name) if skills.starting => format!("Which skills should agents use in {name}?"),
        Some(name) => format!("Skills that your agents share, and which are on in {name}"),
        None => "Skills that your agents share".into(),
    };
    s.put(3, HEADER + 1, w, &title, Style::WHITE);
    let hint = if skills.starting {
        "Agents only use those you choose. Space switches one on or off, a all of them. Esc when you're done. Change it later with s."
    } else {
        "Agents pick what fits. To have one used, write its name in a message, such as /research."
    };
    s.put(3, HEADER + 2, w, hint, Style::DIM);
    let mut rows: Vec<_> = all
        .iter()
        .map(|i| {
            let mark = project.map_or("", |_| app.skill_on(i).map_or("    ", |on| if on { "[✓] " } else { "[ ] " }));
            (format!("{mark}{}", i.name), notes(i), i.description.clone())
        })
        .collect();
    rows.push(("+ Add from what's installed here".into(), Vec::new(), "Copy one that you have for Claude Code or Codex.".into()));
    rows.push(("+ Add from a folder or a git address".into(), Vec::new(), "You read each one before it's shared.".into()));
    debug_assert_eq!(rows.len(), all.len() + MORE);
    list(s, skills.row.min(rows.len() - 1), &rows);
}

fn scripts(count: usize) -> Option<(String, Style)> {
    (count > 0).then(|| (format!("{count} script{}", if count == 1 { "" } else { "s" }), Style::WARN))
}

fn notes(i: &SkillInfo) -> Vec<(String, Style)> {
    let mut out = Vec::new();
    if i.waiting.is_some() {
        let what = if i.changes { "A CHANGE WAITS" } else { "WAITS" };
        let place = i.project.as_ref().map_or(String::new(), |p| format!(" in {p}"));
        out.push((format!("[{what} FOR YOU: from {}{place}]", i.from), Style::ASK));
    }
    out.extend(scripts(i.scripts));
    out
}

fn offered(offers: &Offers, s: &mut Screen) {
    let w = s.width - 1;
    let title = offers.place.as_ref().map_or("Installed for Claude Code and Codex".into(), |p| format!("Skills in {}", line(p)));
    s.put(3, HEADER + 1, w, &title, Style::WHITE);
    let Some(found) = &offers.found else {
        s.put(3, HEADER + 2, w, "Looking...", Style::WARN);
        return;
    };
    let hint = if found.is_empty() {
        "There are none."
    } else {
        "Enter shows one, so you can read it before you share it. The original stays as it is."
    };
    s.put(3, HEADER + 2, w, hint, Style::DIM);
    let rows: Vec<_> = found
        .iter()
        .map(|o| {
            let mut notes = Vec::new();
            notes.extend(o.have.then(|| ("✓ shared".to_string(), Style::GOOD)));
            notes.extend(o.problem.as_ref().map(|_| ("can't be added".to_string(), Style::BAD)));
            notes.extend(scripts(o.scripts));
            notes.extend(o.limited.then(|| ("licence limits copying".to_string(), Style::WARN)));
            notes.extend(o.licence.as_ref().filter(|_| !o.limited).map(|l| (format!("licence: {}", clip(&line(l), 40)), Style::DIM)));
            notes.extend((o.licence.is_none() && o.problem.is_none()).then(|| ("no licence given".to_string(), Style::DIM)));
            (o.name.clone(), notes, o.problem.clone().unwrap_or(o.description.clone()))
        })
        .collect();
    list(s, offers.row, &rows);
}

fn reading(open: &mut Open, s: &mut Screen) {
    let i = &open.skill;
    let w = s.width - 1;
    let area = Area { x: 3, y: HEADER + 1, w: w.saturating_sub(3), h: s.height.saturating_sub(HEADER + 2) };
    let mut lines: Vec<Vec<(Style, String)>> = vec![vec![(Style::WHITE, i.name.clone())]];
    let mut say = |text: &str, style: Style| lines.extend(layout(&printable(text), area.w, style));
    say(&line(&i.description), Style::TEXT);
    if i.waiting.is_some() {
        let place = i.project.as_ref().map_or(String::new(), |p| format!(", in the project {p}"));
        let what = if i.changes { " Lines with + are new, lines with - go." } else { "" };
        say(
            &format!("From {}{place}. Read it, then press y to share it with all projects, or n to throw it away.{what}", line(&i.from)),
            Style::ASK,
        );
    }
    if let Some(licence) = &i.licence {
        say(&format!("Licence: {}", line(licence)), Style::DIM);
    }
    if i.scripts > 0 {
        let names: Vec<_> = open.files.iter().filter(|f| f.script).map(|f| line(&f.path)).collect();
        let text = format!(
            "! It has scripts: {}. Claude Code runs them with your permissions, and your own models in the sandbox.",
            names.join(", ")
        );
        say(&text, Style::WARN);
    }
    for warning in &i.warnings {
        say(&format!("! {}", line(warning)), Style::WARN);
    }
    for file in &open.files {
        lines.push(Vec::new());
        let mark = if file.script { "  (script)" } else { "" };
        lines.push(vec![(Style::ACCENT, format!("── {}{mark} ", line(&file.path))), (Style::DIM, "─".repeat(8))]);
        for (mark, text) in &file.lines {
            let style = match mark {
                '+' => Style::GOOD,
                '-' => Style::BAD,
                _ => Style::TEXT,
            };
            // Exactly as it is in the file: what's hidden by nice formatting could be what matters.
            let text: Vec<char> = printable(text).replace('\t', "    ").chars().collect();
            let mut rest = &text[..];
            loop {
                let mut end = 0;
                let mut used = 0;
                while end < rest.len() && used + crate::screen::width(rest[end]) <= area.w.saturating_sub(2) {
                    used += crate::screen::width(rest[end]);
                    end += 1;
                }
                let end = end.max(1).min(rest.len());
                lines.push(vec![(style, format!("{mark} {}", rest[..end].iter().collect::<String>()))]);
                rest = &rest[end..];
                if rest.is_empty() {
                    break;
                }
            }
        }
    }
    (open.page, open.max) = (area.h, lines.len().saturating_sub(area.h));
    open.top = open.top.min(open.max);
    for (y, line) in lines.iter().skip(open.top).take(area.h).enumerate() {
        let mut x = area.x;
        for (style, text) in line {
            x = s.put(x, area.y + y, area.right(), text, *style);
        }
    }
    if let Some(percent) = (open.top * 100).checked_div(open.max) {
        let text = format!(" {percent}% ");
        s.put(w.saturating_sub(text_width(&text)), HEADER, w, &text, Style::DIM);
    }
}
