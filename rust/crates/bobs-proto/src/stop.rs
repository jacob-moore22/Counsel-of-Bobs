//! Stopping something from another thread, at once: whoever is waiting registers what must happen to wake it up.

use std::sync::{Arc, Condvar, Mutex, MutexGuard, PoisonError};
use std::time::{Duration, Instant};

type Wake = Box<dyn FnOnce() + Send>;

#[derive(Clone, Default)]
pub struct Stop(Arc<Shared>);

#[derive(Default)]
struct Shared {
    state: Mutex<State>,
    changed: Condvar,
}

#[derive(Default)]
struct State {
    stopped: bool,
    next: u64,
    hooks: Vec<(u64, Wake)>,
}

/// Keeps a hook registered. Dropping it takes the hook away.
#[must_use = "the hook is gone as soon as this is dropped"]
pub struct Hook(Option<(Stop, u64)>);

impl Stop {
    pub fn new() -> Self {
        Self::default()
    }

    fn state(&self) -> MutexGuard<'_, State> {
        self.0.state.lock().unwrap_or_else(PoisonError::into_inner)
    }

    pub fn stop(&self) {
        let hooks = {
            let mut state = self.state();
            state.stopped = true;
            std::mem::take(&mut state.hooks)
        };
        self.0.changed.notify_all();
        for (_, wake) in hooks {
            wake();
        }
    }

    pub fn is_stopped(&self) -> bool {
        self.state().stopped
    }

    /// Run `wake` when it's stopped, or right now if it already was.
    pub fn on_stop(&self, wake: impl FnOnce() + Send + 'static) -> Hook {
        let mut state = self.state();
        if state.stopped {
            drop(state);
            wake();
            return Hook(None);
        }
        state.next += 1;
        let id = state.next;
        state.hooks.push((id, Box::new(wake)));
        Hook(Some((self.clone(), id)))
    }

    /// Wait. True if it was stopped before the time was up.
    pub fn wait(&self, time: Duration) -> bool {
        let end = Instant::now() + time;
        let mut state = self.state();
        while !state.stopped {
            let left = end.saturating_duration_since(Instant::now());
            if left.is_zero() {
                return false;
            }
            state = self.0.changed.wait_timeout(state, left).unwrap_or_else(PoisonError::into_inner).0;
        }
        true
    }
}

impl Drop for Hook {
    fn drop(&mut self) {
        if let Some((stop, id)) = self.0.take() {
            stop.state().hooks.retain(|(other, _)| *other != id);
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::sync::atomic::{AtomicU32, Ordering};

    #[test]
    fn hooks_run_once_and_only_while_registered() {
        let (stop, count) = (Stop::new(), Arc::new(AtomicU32::new(0)));
        let add = |n| {
            let count = count.clone();
            move || {
                count.fetch_add(n, Ordering::SeqCst);
            }
        };
        let _kept = stop.on_stop(add(1));
        drop(stop.on_stop(add(10)));
        assert!(!stop.is_stopped());
        stop.stop();
        stop.stop();
        assert_eq!(count.load(Ordering::SeqCst), 1);
        let _late = stop.on_stop(add(100));
        assert_eq!(count.load(Ordering::SeqCst), 101);
    }

    #[test]
    fn waiting_ends_early_when_stopped() {
        let stop = Stop::new();
        assert!(!stop.wait(Duration::from_millis(1)));
        let other = stop.clone();
        let start = Instant::now();
        let waiting = std::thread::spawn(move || other.wait(Duration::from_secs(30)));
        stop.stop();
        assert!(waiting.join().unwrap());
        assert!(start.elapsed() < Duration::from_secs(5));
    }
}
