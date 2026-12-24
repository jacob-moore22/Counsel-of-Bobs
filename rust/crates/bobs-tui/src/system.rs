//! How busy this computer is, for the header.

use crate::app::Msg;
use std::collections::{BTreeMap, BTreeSet};
use std::fs;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::sync::Arc;
use std::sync::atomic::{AtomicU32, Ordering};
use std::sync::mpsc::Sender;
use std::thread;
use std::time::{Duration, Instant};

#[derive(Clone, Debug, Default)]
pub struct Stats {
    /// Percent of all cores.
    pub cpu: Option<u64>,
    /// Used and total, in bytes.
    pub memory: Option<(u64, u64)>,
    /// What bobs uses of it: this board, the daemon, the agents and their commands. A model server isn't part of it.
    pub ours: Option<u64>,
    pub gpus: Vec<Gpu>,
}

#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct Gpu {
    /// Percent, if it can be told.
    pub busy: Option<u64>,
    /// Used and total, in bytes. Intel's drivers only tell that to programs with special rights.
    pub memory: Option<(u64, u64)>,
    /// Part of the processor.
    pub built_in: bool,
}

/// Send new numbers every few seconds. `daemon` is its process, or 0 while that isn't known.
pub fn watch(tell: Sender<Msg>, daemon: Arc<AtomicU32>) {
    thread::spawn(move || {
        let (mut before, mut intel) = (None, Intel::default());
        loop {
            let times = cpu_times();
            let cpu = before.zip(times).and_then(|((idle, all), (idle2, all2)): ((u64, u64), (u64, u64))| {
                let all = all2.checked_sub(all).filter(|a| *a > 0)?;
                Some(100 - (idle2.saturating_sub(idle) * 100 / all).min(100))
            });
            let first = before.is_none();
            before = times;
            let mut gpus = nvidia();
            gpus.extend(from_drivers(Path::new("/sys/class/drm"), &mut intel, Instant::now()));
            let ours = ours(&[std::process::id(), daemon.load(Ordering::Relaxed)]);
            if tell.send(Msg::System(Stats { cpu, memory: memory(), ours, gpus: worth_showing(gpus) })).is_err() {
                return;
            }
            thread::sleep(Duration::from_secs(if first { 1 } else { 3 }));
        }
    });
}

/// The memory of these processes and everything they started.
fn ours(roots: &[u32]) -> Option<u64> {
    let parent = |pid: u32| {
        let stat = fs::read_to_string(format!("/proc/{pid}/stat")).ok()?;
        // The name comes before this, and can have anything in it.
        stat.rsplit_once(')')?.1.split_whitespace().nth(1)?.parse::<u32>().ok()
    };
    let all = fs::read_dir("/proc").ok()?.flatten().filter_map(|p| p.file_name().to_str()?.parse::<u32>().ok());
    let all: Vec<(u32, u32)> = all.filter_map(|pid| Some((pid, parent(pid)?))).collect();
    let family = family(roots, &all);
    Some(family.into_iter().filter_map(process_memory).sum())
}

/// The roots that exist and all that descend from them, each once. `all` has each process with its parent.
fn family(roots: &[u32], all: &[(u32, u32)]) -> BTreeSet<u32> {
    let mut found: BTreeSet<u32> = all.iter().map(|(pid, _)| *pid).filter(|pid| roots.contains(pid)).collect();
    loop {
        let more: Vec<u32> =
            all.iter().filter(|(pid, parent)| found.contains(parent) && !found.contains(pid)).map(|(pid, _)| *pid).collect();
        if more.is_empty() {
            return found;
        }
        found.extend(more);
    }
}

/// In bytes. What processes share is split between them, so adding them up is right.
fn process_memory(pid: u32) -> Option<u64> {
    let read = |file: &str, name: &str| {
        let text = fs::read_to_string(format!("/proc/{pid}/{file}")).ok()?;
        text.lines().find_map(|l| l.strip_prefix(name)?.split_whitespace().next()?.parse::<u64>().ok())
    };
    read("smaps_rollup", "Pss:").or_else(|| read("status", "VmRSS:")).map(|kb| kb * 1024)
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

fn nvidia() -> Vec<Gpu> {
    if !Path::new("/proc/driver/nvidia").exists() {
        return Vec::new();
    }
    let mut command = Command::new("nvidia-smi");
    command.args(["--query-gpu=utilization.gpu,memory.used,memory.total", "--format=csv,noheader,nounits"]);
    let out = command.stdin(Stdio::null()).stderr(Stdio::null()).output();
    out.map(|o| parse_nvidia(&String::from_utf8_lossy(&o.stdout))).unwrap_or_default()
}

/// One line for each card. Some numbers can be `[N/A]`, such as the memory of a chip that shares the computer's.
fn parse_nvidia(text: &str) -> Vec<Gpu> {
    let line = |line: &str| {
        let numbers: Vec<_> = line.split(',').map(|n| n.trim().parse::<u64>().ok()).collect();
        let [busy, used, total] = numbers[..] else { return None };
        Some(Gpu { busy, memory: used.zip(total).map(|(u, t)| (u << 20, t << 20)), built_in: false })
    };
    text.lines().filter_map(line).collect()
}

/// When each Intel card was last looked at, and how many milliseconds each of its parts had slept.
#[derive(Default)]
struct Intel(BTreeMap<PathBuf, (Instant, Vec<u64>)>);

/// Cards whose driver tells the kernel how they're doing: AMD's and Intel's.
fn from_drivers(drm: &Path, intel: &mut Intel, now: Instant) -> Vec<Gpu> {
    let number = |path: PathBuf| fs::read_to_string(path).ok()?.trim().parse::<u64>().ok();
    let cards = fs::read_dir(drm).into_iter().flatten().flatten();
    // Only card0 and so on. card0-DP-1 is one of its outputs.
    let mut cards: Vec<(u32, PathBuf)> =
        cards.filter_map(|c| Some((c.file_name().to_str()?.strip_prefix("card")?.parse().ok()?, c.path()))).collect();
    cards.sort();
    let mut gpus = Vec::new();
    for (_, card) in cards {
        let device = card.join("device");
        let vendor = fs::read_to_string(device.join("vendor")).unwrap_or_default();
        match vendor.trim() {
            "0x1002" => {
                let get = |name: &str| number(device.join(name));
                let memory = get("mem_info_vram_used").zip(get("mem_info_vram_total"));
                gpus.push(Gpu { busy: get("gpu_busy_percent"), memory, built_in: false });
            }
            "0x8086" => {
                let slot = device.canonicalize().unwrap_or_default();
                let built_in = slot.file_name().is_some_and(|n| n == "0000:00:02.0"); // always there, and only there
                let slept: Vec<u64> = sleep_counters(&card).into_iter().filter_map(number).collect();
                gpus.push(Gpu { busy: intel.busy(card, slept, now), memory: None, built_in });
            }
            _ => {}
        }
    }
    gpus
}

/// Where Intel's drivers count how long each part of a card was asleep.
fn sleep_counters(card: &Path) -> Vec<PathBuf> {
    let inside = |folder: PathBuf, start: &str| {
        let all = fs::read_dir(folder).into_iter().flatten().flatten();
        let mut found: Vec<_> = all.filter(|e| e.file_name().to_string_lossy().starts_with(start)).map(|e| e.path()).collect();
        found.sort();
        found
    };
    let tiles = inside(card.join("device"), "tile");
    let xe = tiles.into_iter().flat_map(|t| inside(t, "gt")).map(|gt| gt.join("gtidle/idle_residency_ms"));
    let i915 = inside(card.join("gt"), "gt").into_iter().map(|gt| gt.join("rc6_residency_ms"));
    let found: Vec<_> = xe.chain(i915).filter(|p| p.exists()).collect();
    if found.is_empty() { vec![card.join("power/rc6_residency_ms")] } else { found }
}

impl Intel {
    /// The busiest part since the last look. A part that never sleeps says nothing about how busy it is.
    fn busy(&mut self, card: PathBuf, slept: Vec<u64>, now: Instant) -> Option<u64> {
        let (then, before) = self.0.insert(card, (now, slept.clone()))?;
        let time = u64::try_from(now.duration_since(then).as_millis()).ok().filter(|t| *t > 0)?;
        let parts = before.iter().zip(&slept).filter(|(_, now)| **now > 0);
        parts.map(|(then, now)| 100 - (now.saturating_sub(*then) * 100 / time).min(100)).max()
    }
}

/// Many processors have a small graphics chip built in. Next to real cards it only takes up room.
fn worth_showing(gpus: Vec<Gpu>) -> Vec<Gpu> {
    let total = |g: &Gpu| g.memory.map(|(_, total)| total);
    let most = gpus.iter().filter_map(total).max().unwrap_or(0);
    let small = |g: &Gpu| g.built_in || total(g).is_some_and(|t| t < most / 8);
    if gpus.iter().all(small) { gpus } else { gpus.into_iter().filter(|g| !small(g)).collect() }
}

#[cfg(test)]
mod tests {
    use super::*;

    const GB: u64 = 1 << 30;

    fn gpu(busy: u64, used: u64, total: u64) -> Gpu {
        Gpu { busy: Some(busy), memory: Some((used, total)), built_in: false }
    }

    #[test]
    fn every_nvidia_card_counts() {
        assert_eq!(parse_nvidia("5, 100, 1000\n70, 200, 1000\n"), [gpu(5, 100 << 20, 1000 << 20), gpu(70, 200 << 20, 1000 << 20)]);
        assert_eq!(parse_nvidia("9, [N/A], [N/A]\n"), [Gpu { busy: Some(9), ..Gpu::default() }]);
        assert_eq!(parse_nvidia("NVIDIA-SMI has failed\n"), []);
    }

    #[test]
    fn a_small_built_in_one_is_left_out_unless_it_is_all_there_is() {
        let (big, small) = (gpu(1, GB, 96 * GB), gpu(2, 0, 2 * GB));
        assert_eq!(worth_showing(vec![big, big, small]), [big, big]);
        assert_eq!(worth_showing(vec![small]), [small]);
        let (intel, built_in) = (Gpu { busy: Some(3), ..Gpu::default() }, Gpu { busy: Some(4), built_in: true, ..Gpu::default() });
        assert_eq!(worth_showing(vec![built_in, intel]), [intel]);
        assert_eq!(worth_showing(vec![built_in]), [built_in]);
    }

    #[test]
    fn amd_and_intel_cards_are_read_from_their_drivers() {
        let top = std::env::temp_dir().join(format!("bobs-drm-{}", std::process::id()));
        let write = |path: &str, text: &str| {
            let path = top.join(path);
            fs::create_dir_all(path.parent().unwrap()).unwrap();
            fs::write(path, text).unwrap();
        };
        // Two AMD cards, one Intel card with each driver, and an output that isn't a card.
        for (card, busy) in [("card2", "7\n"), ("card10", "90\n")] {
            write(&format!("{card}/device/vendor"), "0x1002\n");
            write(&format!("{card}/device/gpu_busy_percent"), busy);
            write(&format!("{card}/device/mem_info_vram_used"), "5");
            write(&format!("{card}/device/mem_info_vram_total"), "50");
        }
        write("card0/device/vendor", "0x8086\n");
        write("card0/device/tile0/gt0/gtidle/idle_residency_ms", "1000\n");
        write("card0/device/tile0/gt1/gtidle/idle_residency_ms", "1000\n");
        write("card1/device/vendor", "0x8086\n");
        write("card1/gt/gt0/rc6_residency_ms", "0\n");
        write("card0-DP-1/device/vendor", "0x1002\n");
        let (mut intel, start) = (Intel::default(), Instant::now());
        let busy = |gpus: Vec<Gpu>| gpus.into_iter().map(|g| g.busy).collect::<Vec<_>>();
        let first = from_drivers(&top, &mut intel, start);
        assert_eq!(first[2..], [gpu(7, 5, 50), gpu(90, 5, 50)]);
        assert_eq!(busy(first), [None, None, Some(7), Some(90)]);
        // In two seconds, one part slept for half a second and the other all the time.
        write("card0/device/tile0/gt0/gtidle/idle_residency_ms", "1500\n");
        write("card0/device/tile0/gt1/gtidle/idle_residency_ms", "3000\n");
        let second = from_drivers(&top, &mut intel, start + Duration::from_secs(2));
        assert_eq!(busy(second), [Some(75), None, Some(7), Some(90)], "a counter that never moves says nothing");
        fs::remove_dir_all(&top).unwrap();
    }

    #[test]
    fn a_family_has_all_descendants_and_nobody_else() {
        let all = [(1, 0), (10, 1), (11, 10), (12, 11), (20, 1), (21, 20), (9, 12)];
        assert_eq!(family(&[10, 0], &all), BTreeSet::from([9, 10, 11, 12]));
        assert_eq!(family(&[10, 11], &all), BTreeSet::from([9, 10, 11, 12]));
        // This test itself has some memory.
        let alone = ours(&[std::process::id()]).unwrap();
        assert!(alone > 100_000, "{alone}");
    }
}
