use std::sync::{Condvar, Mutex, PoisonError};
use std::time::Duration;

/// Tells whoever waits that something changed. Several changes can arrive as one.
#[derive(Default)]
pub struct Signal {
    count: Mutex<u64>,
    changed: Condvar,
}

impl Signal {
    pub fn count(&self) -> u64 {
        *self.count.lock().unwrap_or_else(PoisonError::into_inner)
    }

    pub fn raise(&self) {
        *self.count.lock().unwrap_or_else(PoisonError::into_inner) += 1;
        self.changed.notify_all();
    }

    /// Wait until the count is no longer `seen`. False if nothing changed in that time.
    pub fn wait(&self, seen: u64, time: Duration) -> bool {
        let count = self.count.lock().unwrap_or_else(PoisonError::into_inner);
        let done = self.changed.wait_timeout_while(count, time, |now| *now == seen).unwrap_or_else(PoisonError::into_inner);
        !done.1.timed_out()
    }
}
