//! The screen for shared skills: reading, approving and adding them.

use crate::app::{App, Do, Prompt, Purpose, Typing};
use crate::keys::Key;
use bobs_proto::{Reply, Request, SkillFile, SkillInfo, SkillOffer};

/// What the skills screen shows: a skill if there's one open, or else what can be added, or else the list.
#[derive(Default)]
pub struct Skills {
    pub row: usize,
    /// This is part of starting a project.
    pub starting: bool,
    /// What could be added. None if that isn't open.
    pub offers: Option<Offers>,
    pub open: Option<Open>,
}

#[derive(Default)]
pub struct Offers {
    /// None for what's installed here.
    pub place: Option<String>,
    /// None while the daemon is still looking.
    pub found: Option<Vec<SkillOffer>>,
    pub row: usize,
}

pub struct Open {
    pub skill: SkillInfo,
    pub files: Vec<SkillFile>,
    pub top: usize,
    /// These two are set when it's drawn.
    pub max: usize,
    pub page: usize,
}

/// The list's last rows.
pub const MORE: usize = 2;

impl App {
    /// Whether a skill is on in the open project. None if it isn't for this project, or none is open.
    pub fn skill_on(&self, skill: &SkillInfo) -> Option<bool> {
        let project = &self.state()?.project;
        let here = skill.waiting.is_none() || skill.project.as_ref() == Some(&project.name);
        here.then(|| project.uses(&skill.name, skill.waiting.is_some()))
    }

    fn switch_skills(&mut self, skills: Vec<String>, on: bool, text: String) -> Vec<Do> {
        let project = self.project.clone().unwrap_or_default();
        vec![Do::Ask(Request::SwitchSkills { project, names: skills, on }, Purpose::Tell(text))]
    }

    pub fn show_skills(&mut self) -> Vec<Do> {
        self.skills = Some(Skills::default());
        vec![Do::Ask(Request::Skills, Purpose::Tell(String::new()))]
    }

    pub fn offer_skills(&mut self, place: Option<String>) -> Vec<Do> {
        if let Some(skills) = &mut self.skills {
            skills.offers = Some(Offers { place: place.clone(), ..Offers::default() });
        }
        vec![Do::Ask(Request::OfferSkills { place: place.clone() }, Purpose::SkillOffers(place))]
    }

    /// What came back for this screen.
    pub fn skill_answer(&mut self, purpose: Purpose, reply: Reply) -> Vec<Do> {
        let Some(skills) = &mut self.skills else { return Vec::new() };
        match (purpose, reply) {
            (Purpose::SkillOffers(place), Reply::SkillOffers { offers }) => {
                if let Some(o) = skills.offers.as_mut().filter(|o| o.place == place) {
                    o.found = Some(offers);
                }
            }
            (Purpose::Skill, Reply::Skill { skill, files }) => skills.open = Some(Open { skill, files, top: 0, max: 0, page: 1 }),
            (Purpose::Skill, Reply::SkillAdded { id: Some(id) }) => return vec![read(id)],
            (Purpose::Skill, Reply::SkillAdded { id: None }) => self.say("That one is shared already.", true),
            _ => {}
        }
        Vec::new()
    }

    pub fn skill_error(&mut self, purpose: &Purpose) {
        // Nothing was found, so there's nothing to choose from.
        if let (Purpose::SkillOffers(place), Some(skills)) = (purpose, &mut self.skills)
            && skills.offers.as_ref().is_some_and(|o| o.place == *place)
        {
            skills.offers = None;
        }
    }

    pub fn skills_key(&mut self, key: Key) -> Vec<Do> {
        let count = self.overview.skills.len();
        let clicked = |row, rows, height| if let Key::Click(_, y) = key { crate::view::skill_at(row, rows, height, y) } else { None };
        let height = self.height;
        let Some(skills) = &mut self.skills else { return Vec::new() };
        if skills.open.is_some() {
            return self.reading_key(&key);
        }
        if let Some(offers) = &mut skills.offers {
            let found = offers.found.as_deref().unwrap_or_default();
            let at = clicked(offers.row, found.len(), height);
            offers.row = at.unwrap_or_else(|| moved(&key, offers.row, found.len()));
            match key {
                Key::Char('q') => return vec![Do::Quit],
                Key::Esc | Key::Left => skills.offers = None,
                Key::Enter | Key::Click(..) if at.is_some() || key == Key::Enter => {
                    if let Some(offer) = found.get(offers.row) {
                        if let Some(why) = &offer.problem {
                            let text = format!("{} can't be added: {why}.", offer.name);
                            self.say(text, false);
                        } else {
                            return vec![Do::Ask(Request::AddSkill { path: offer.path.clone() }, Purpose::Skill)];
                        }
                    }
                }
                _ => {}
            }
            return Vec::new();
        }
        let at = clicked(skills.row, count + MORE, height);
        skills.row = at.unwrap_or_else(|| moved(&key, skills.row, count + MORE));
        let row = skills.row;
        match key {
            Key::Char('q') => return vec![Do::Quit],
            Key::Char(' ') => {
                if let Some(s) = self.overview.skills.get(row) {
                    let name = s.name.clone();
                    if let Some(on) = self.skill_on(s) {
                        let text = format!("{name} is switched {} in this project.", if on { "off" } else { "on" });
                        return self.switch_skills(vec![name], !on, text);
                    }
                    self.say("Open a project to choose its skills. One that waits for you can only be used where it was made.", false);
                }
            }
            Key::Char('a') if self.project.is_some() => {
                let here: Vec<_> = self.overview.skills.iter().filter_map(|s| Some((s.name.clone(), self.skill_on(s)?))).collect();
                let on = here.iter().any(|(_, on)| !on);
                let text = format!("All skills are switched {} in this project.", if on { "on" } else { "off" });
                return self.switch_skills(here.into_iter().map(|(name, _)| name).collect(), on, text);
            }
            Key::Esc | Key::Left | Key::Char('s') => self.skills = None,
            Key::Char('r') => {
                if let Some(s) = self.overview.skills.get(row).filter(|s| s.waiting.is_none()) {
                    let name = s.name.clone();
                    self.ask_to(
                        format!("Take the skill {name} away from all agents? A copy stays in bobs' data."),
                        format!("Removed {name}."),
                        Request::RemoveSkill { name },
                    );
                }
            }
            Key::Enter | Key::Click(..) if at.is_some() || key == Key::Enter => match self.overview.skills.get(row) {
                Some(s) => return vec![read(s.waiting.clone().unwrap_or(s.name.clone()))],
                None if row == count => return self.offer_skills(None),
                None => self.prompt = Some(Prompt { what: Typing::Skills, text: Vec::new(), cursor: 0 }),
            },
            // A place pasted here can only be meant for the last row.
            Key::Paste(_) => {
                self.prompt = Some(Prompt { what: Typing::Skills, text: Vec::new(), cursor: 0 });
                return self.typing(key);
            }
            Key::Ctrl('v') | Key::RightClick => return vec![Do::Paste { selected: false }],
            Key::MiddleClick => return vec![Do::Paste { selected: true }],
            _ => {}
        }
        Vec::new()
    }

    fn reading_key(&mut self, key: &Key) -> Vec<Do> {
        let Some(open) = self.skills.as_mut().and_then(|s| s.open.as_mut()) else { return Vec::new() };
        let page = open.page.saturating_sub(1).max(1);
        let name = open.skill.name.clone();
        match key {
            Key::Char('q') => return vec![Do::Quit],
            Key::Up | Key::Char('k') => open.top = open.top.saturating_sub(1),
            Key::Down | Key::Char('j') => open.top += 1,
            Key::WheelUp => open.top = open.top.saturating_sub(3),
            Key::WheelDown => open.top += 3,
            Key::PageUp => open.top = open.top.saturating_sub(page),
            Key::PageDown | Key::Char(' ') => open.top += page,
            Key::Home => open.top = 0,
            Key::End => open.top = open.max,
            Key::Char(c @ ('y' | 'n')) => {
                let Some(id) = open.skill.waiting.clone() else { return Vec::new() };
                let version = open.skill.version;
                self.close_skill();
                return if *c == 'y' {
                    let done = format!("{name} is shared. Space switches it on in a project.");
                    vec![Do::Ask(Request::ApproveSkill { id, version }, Purpose::Tell(done))]
                } else {
                    vec![Do::Ask(Request::RejectSkill { id }, Purpose::Tell(format!("Rejected {name}.")))]
                };
            }
            Key::Esc | Key::Left | Key::Enter => self.close_skill(),
            _ => {}
        }
        if let Some(open) = self.skills.as_mut().and_then(|s| s.open.as_mut()) {
            open.top = open.top.min(open.max);
        }
        Vec::new()
    }

    fn close_skill(&mut self) {
        if let Some(skills) = &mut self.skills {
            skills.open = None;
        }
    }
}

fn read(id: String) -> Do {
    Do::Ask(Request::Skill { id }, Purpose::Skill)
}

fn moved(key: &Key, row: usize, rows: usize) -> usize {
    let row = match key {
        Key::Up | Key::WheelUp | Key::Char('k') => row.saturating_sub(1),
        Key::Down | Key::WheelDown | Key::Char('j') => row + 1,
        Key::PageUp => row.saturating_sub(10),
        Key::PageDown => row + 10,
        Key::Home => 0,
        Key::End => rows,
        _ => row,
    };
    row.min(rows.saturating_sub(1))
}
