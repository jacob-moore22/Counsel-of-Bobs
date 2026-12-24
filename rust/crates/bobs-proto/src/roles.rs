//! What each card does in a project.

use crate::{Card, CardKind, Project};
use serde::{Deserialize, Serialize};

#[derive(Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Role {
    Lead,
    Worker,
    Researcher,
    Reviewer,
}

impl Role {
    pub const ALL: [Role; 4] = [Role::Lead, Role::Worker, Role::Researcher, Role::Reviewer];

    pub fn name(self) -> &'static str {
        match self {
            Role::Lead => "lead",
            Role::Worker => "worker",
            Role::Researcher => "researcher",
            Role::Reviewer => "reviewer",
        }
    }

    pub fn parse(name: &str) -> Option<Self> {
        Role::ALL.into_iter().find(|r| r.name() == name)
    }

    /// For people.
    pub fn about(self) -> &'static str {
        match self {
            Role::Lead => "does what you ask in Everyone, or hands it out",
            Role::Worker => "does work the lead hands out, and may change files",
            Role::Researcher => "finds things out for the lead, and only looks",
            Role::Reviewer => "checks work for the lead, and only looks",
        }
    }
}

/// A card's place in a project.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct Seat {
    pub roles: Vec<Role>,
    /// When cards share a role, the free one with the lowest number gets the work.
    pub priority: u32,
}

impl Seat {
    pub const PRIORITIES: std::ops::RangeInclusive<u32> = 1..=99;

    pub fn has(&self, role: Role) -> bool {
        self.roles.contains(&role)
    }

    pub fn names(&self) -> String {
        self.roles.iter().map(|r| r.name()).collect::<Vec<_>>().join(", ")
    }
}

impl Project {
    /// Whether agents hear about a skill here. `made_here`: an agent made it in this project, and it waits for the owner.
    pub fn uses(&self, skill: &str, made_here: bool) -> bool {
        let named = |list: &[String]| list.iter().any(|s| s == skill);
        named(&self.skills) || made_here && !named(&self.skills_off)
    }

    pub fn switch_skill(&mut self, skill: &str, on: bool) {
        self.forget_skill(skill);
        let list = if on { &mut self.skills } else { &mut self.skills_off };
        list.push(skill.into());
        list.sort();
    }

    pub fn forget_skill(&mut self, skill: &str) {
        self.skills.retain(|s| s != skill);
        self.skills_off.retain(|s| s != skill);
    }

    /// What a card does here. Until you say otherwise the first card leads and the others are workers, and your own
    /// models go before the plans that you pay for.
    pub fn seat(&self, card: &Card) -> Seat {
        self.seats.get(&card.name).cloned().unwrap_or_else(|| {
            let lead = card.lead && !self.seats.values().any(|s| s.has(Role::Lead));
            let priority = if matches!(card.kind, CardKind::ModelServer(_)) { 10 } else { 50 };
            Seat { roles: vec![if lead { Role::Lead } else { Role::Worker }], priority }
        })
    }

    /// Give a card its roles and make sure there's only one lead.
    pub fn set_seat(&mut self, cards: &[Card], card: &str, mut seat: Seat) -> Result<(), String> {
        seat.roles.sort();
        seat.roles.dedup();
        if seat.roles.is_empty() {
            return Err("a card needs at least one role. To keep it out of this project, switch it off".into());
        }
        if !Seat::PRIORITIES.contains(&seat.priority) {
            return Err("the priority must be from 1 to 99".into());
        }
        // Write down everyone's, or a default could bring back a second lead.
        self.seats = cards.iter().map(|c| (c.name.clone(), self.seat(c))).collect();
        if seat.has(Role::Lead) {
            for other in self.seats.values_mut().filter(|s| s.has(Role::Lead)) {
                other.roles.retain(|r| *r != Role::Lead);
                if other.roles.is_empty() {
                    other.roles.push(Role::Worker);
                }
            }
        }
        self.seats.insert(card.into(), seat);
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::Subscription;

    #[test]
    fn there_is_never_more_than_one_lead() {
        let card = |name: &str, lead| Card { name: name.into(), lead, kind: CardKind::Codex(Subscription::default()) };
        let mut cards = vec![card("a", true), card("b", false), card("c", false)];
        let mut p = Project {
            name: "p".into(),
            folder: "/p".into(),
            off: Vec::new(),
            seats: BTreeMap::new(),
            skills: Vec::new(),
            skills_off: Vec::new(),
        };
        let leads = |p: &Project, cards: &[Card]| -> Vec<String> {
            cards.iter().filter(|c| p.seat(c).has(Role::Lead)).map(|c| c.name.clone()).collect()
        };
        assert_eq!(leads(&p, &cards), ["a"]);
        let seat = |roles: &[Role]| Seat { roles: roles.to_vec(), priority: 5 };
        p.set_seat(&cards, "b", seat(&[Role::Reviewer, Role::Lead, Role::Lead])).unwrap();
        assert_eq!(leads(&p, &cards), ["b"]);
        assert_eq!((p.seat(&cards[1]).names(), p.seat(&cards[0]).names()), ("lead, reviewer".into(), "worker".into()));
        // Nobody leads if you say so, and a card that comes later doesn't take it by itself.
        p.set_seat(&cards, "b", seat(&[Role::Worker])).unwrap();
        cards.push(card("d", false));
        assert!(leads(&p, &cards).is_empty());
        assert!(p.set_seat(&cards, "b", seat(&[])).is_err());
        assert!(p.set_seat(&cards, "b", Seat { roles: vec![Role::Worker], priority: 0 }).is_err());
    }
    use std::collections::BTreeMap;
}
