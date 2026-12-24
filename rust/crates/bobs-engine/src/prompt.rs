//! What an agent is told about who it is, where it is and what the others said.

use crate::board::Member;
use crate::place::Said;
use bobs_proto::{Project, Role};

/// Room for what was said in the Everyone chat, in bytes.
const BACKGROUND: usize = 8_000;
const ONE_MESSAGE: usize = 2_000;

/// `helps` is the lead and the role, if the lead asks and not the owner.
pub fn about(me: &Member, project: &Project, team: &[Member], everyone: bool, changes: bool, helps: Option<(&str, Role)>) -> String {
    let name = &me.card.name;
    let lead = me.seat.has(Role::Lead);
    let mut out = format!("You are {name}, an agent working for your owner on the project \"{}\" in {}.", project.name, project.folder);
    if let Some((from, role)) = helps {
        out += &format!(" {from}, the lead of your team, asks you to do this as {}, and gets your reply.", role.name());
        out += match role {
            Role::Reviewer => {
                " Check the work yourself instead of trusting what's said about it. Report real problems with where they are and why, \
                 the worst first, or say plainly that you found none."
            }
            Role::Researcher => " Find out what's asked and report it with where you found it. Say what you couldn't find out.",
            Role::Worker | Role::Lead => " Do exactly what's asked, check it, and report what you changed.",
        };
        if !changes {
            out += " You can look at the project, but not change anything in it.";
        }
        return out;
    }
    let others: Vec<_> = team.iter().filter(|m| m.card.name != *name).collect();
    if !others.is_empty() {
        let list = others.iter().map(|m| format!("{} ({})", m.card.name, m.seat.names())).collect::<Vec<_>>().join(", ");
        out += &format!(" Your roles are: {}. The other agents here are {list}.", me.seat.names());
    }
    if everyone {
        out += " This is the Everyone chat: your owner writes to all agents at once, and all answer at the same time without seeing each \
                other's answers yet. Answer for yourself, briefly.";
        if lead {
            out += " You're the lead, so if work is asked for, it's yours to do or to hand out.";
        } else {
            let lead = team.iter().find(|m| m.seat.has(Role::Lead)).map_or("the lead", |m| &m.card.name);
            out += &format!(
                " If work is asked for, {lead} does it, not you. If you have nothing useful to add, reply with just the word PASS."
            );
        }
    }
    if !changes {
        out += " You can look at the project now, but not change anything in it.";
        if !everyone || lead {
            out += " Another agent is changing it at the moment. If you were asked for changes, say that they have to wait for that.";
        }
    }
    if lead && !others.is_empty() {
        out += &hand_out(&others);
    }
    out
}

/// How the lead gets help.
fn hand_out(others: &[&Member]) -> String {
    let mut others = others.to_vec();
    others.sort_by_key(|m| m.seat.priority);
    let mut out = String::from("\n\nYou can hand work to your team, by priority (the lowest number is preferred):\n");
    for m in others {
        out += &format!("- {}: {}; priority {}; runs on {}\n", m.card.name, m.seat.names(), m.seat.priority, m.card.runs_on());
    }
    out += "To do that, end your reply with a line like this for each piece of work:\n\
            HAND reviewer: Check the change to total() in prices.py. It should take a discount in percent off the sum.\n\
            Write a role, and the free agent with the lowest priority number gets it. That's the usual way, and a reviewer is \
            never the one who did the work if there's another. Write an agent's name instead \
            only when the work needs that one. They don't see this chat, so say everything they need to know. Workers can change \
            files and go one after another; the others only look and go at the same time. After such a reply you get their reports and go on, \
            so when one piece needs the result of another, hand it out later.\n\
            Do small things yourself. Hand out what can be done well by a cheaper agent or needs a second pair of eyes, always when your \
            owner asks for it. Check what comes back, and give your owner one final report without HAND lines.";
    out
}

/// The owner's message, after what was said in the Everyone chat since this agent last looked.
pub fn ask(text: &str, said: &[&Said]) -> String {
    let (mut lines, mut room) = (Vec::new(), BACKGROUND);
    for s in said.iter().rev() {
        let end = s.text.floor_char_boundary(ONE_MESSAGE);
        let line = format!("{}: {}{}", s.who, &s.text[..end], if end < s.text.len() { " [...]" } else { "" });
        if line.len() > room {
            break;
        }
        room -= line.len();
        lines.push(line);
    }
    if lines.is_empty() {
        return text.into();
    }
    lines.reverse();
    format!(
        "(For background, what was said in the Everyone chat since you last looked:\n\n{}\n)\n\nYour owner's message to you now:\n\n{text}",
        lines.join("\n\n")
    )
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn background_keeps_the_latest_and_stays_small() {
        let said: Vec<_> = (0..50).map(|i| Said { seq: i, who: "qwen".into(), text: format!("{i} {}", "é".repeat(3000)) }).collect();
        let ask = ask("go", &said.iter().collect::<Vec<_>>());
        assert!(ask.len() < BACKGROUND + 300 && ask.ends_with("go") && ask.contains("qwen: 49") && !ask.contains("qwen: 40"));
        assert_eq!(super::ask("go", &[]), "go");
    }
}
