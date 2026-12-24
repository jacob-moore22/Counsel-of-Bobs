//! How busy this computer is, for the header.

use crate::app::Msg;
use std::fs;
use std::process::{Command, Stdio};
use std::sync::mpsc::Sender;
use std::thread;
use std::time::Duration;

#[derive(Clone, Copy, Debug, Default)]
pub struct Stats {
    /// Percent of all cores.
    pub cpu: Option<u64>,
    /// Used and total, in bytes.
    pub memory: Option<(u64, u64)>,
    pub gpu: Option<Gpu>,
}

/// All graphics cards together.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct Gpu {
    /// Percent, of the busiest one.
    pub busy: u64,
    pub used: u64,
    pub total: u64,
}

/// Send new numbers every few seconds.
pub fn watch(tell: Sender<Msg>) {
    thread::spawn(move || {
        let (mut before, mut nvidia) = (None, true);
        loop {
            let times = cpu_times();
            let cpu = before.zip(times).and_then(|((idle, all), (idle2, all2)): ((u64, u64), (u64, u64))| {
                let all = all2.checked_sub(all).filter(|a| *a > 0)?;
                Some(100 - (idle2.saturating_sub(idle) * 100 / all).min(100))
            });
            let first = before.is_none();
            before = times;
            let other = if nvidia { nvidia_smi() } else { None };
            nvidia = other.is_some(); // don't keep trying where there is none
            // Many processors have a small one built in. The models run on the big ones.
            let gpu = amd().into_iter().chain(other).max_by_key(|g| g.total);
            if tell.send(Msg::System(Stats { cpu, memory: memory(), gpu })).is_err() {
                return;
            }
            thread::sleep(Duration::from_secs(if first { 1 } else { 3 }));
        }
    });
}

fn cpu_times() -> Option<(u64, u64)> {
    let text = fs::read_to_string("/proc/stat").ok()?;
    let times: Vec<u64> = text.lines().next()?.split_whitespace().skip(1).take(8).filter_map(|n| n.parse().ok()).collect();
    Some((times.get(3)? + times.get(4)?, times.iter().sum()))
}

fn memory() -> Option<(u64, u64)> {
    let text = fs::read_to_string("/proc/meminfo").ok()?;
    let get = |name: &str| text.lines().find_map(|l| l.strip_prefix(name)?.split_whitespace().next()?.parse::<u64>().ok());
    let total = get("MemTotal:")? * 1024;
    Some((total.saturating_sub(get("MemAvailable:")? * 1024), total))
}

fn amd() -> Option<Gpu> {
    let cards = fs::read_dir("/sys/class/drm").ok()?.flatten().filter_map(|card| {
        let read = |name: &str| fs::read_to_string(card.path().join("device").join(name)).ok()?.trim().parse::<u64>().ok();
        // Outputs such as card1-HDMI point at the same device.
        let is_card = card.file_name().to_string_lossy().strip_prefix("card").is_some_and(|n| n.bytes().all(|b| b.is_ascii_digit()));
        is_card.then(|| {
            Some(Gpu { busy: read("gpu_busy_percent")?, used: read("mem_info_vram_used")?, total: read("mem_info_vram_total")? })
        })?
    });
    together(cards)
}

fn nvidia_smi() -> Option<Gpu> {
    let mut command = Command::new("nvidia-smi");
    command.args(["--query-gpu=utilization.gpu,memory.used,memory.total", "--format=csv,noheader,nounits"]);
    let out = command.stdin(Stdio::null()).stderr(Stdio::null()).output().ok()?;
    parse_nvidia(&String::from_utf8_lossy(&out.stdout))
}

fn parse_nvidia(text: &str) -> Option<Gpu> {
    together(text.lines().filter_map(|line| {
        let mut n = line.split(',').map(|n| n.trim().parse::<u64>().ok());
        Some(Gpu { busy: n.next()??, used: n.next()?? << 20, total: n.next()?? << 20 })
    }))
}

fn together(cards: impl Iterator<Item = Gpu>) -> Option<Gpu> {
    cards.reduce(|a, b| Gpu { busy: a.busy.max(b.busy), used: a.used + b.used, total: a.total + b.total })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn graphics_cards_are_added_up() {
        assert_eq!(parse_nvidia("5, 100, 1000\n70, 200, 1000\n"), Some(Gpu { busy: 70, used: 300 << 20, total: 2000 << 20 }));
        assert_eq!(parse_nvidia("NVIDIA-SMI has failed\n"), None);
    }
}
