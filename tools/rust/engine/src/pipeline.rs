//! Received trades on their way into the store, and the two states Python may read: computed and durable.
//!
//! The durable state is a second engine that is only fed with trades whose commit was confirmed. No mark on the live
//! state could give that, because the live state already contains later trades. Store and source are traits: so far there
//! are only simulated ones (tests/recovery.rs).
use crate::core::{Engine, Snapshot, Trade};
use serde::Serialize;
use std::collections::VecDeque;

const BATCH: usize = 200;
const PAGE: usize = 1000;
const DAY_MS: i64 = 86_400_000;
const WINDOW_MS: i64 = 1_800_000;

#[derive(Debug, Clone, PartialEq)]
pub enum StoreError {
    /// No answer or a refusal. The commit may or may not have happened, so the same trades are sent again.
    Unavailable,
    /// The store holds the same id with different content. Never retried, never overwritten.
    Conflict(i64),
}

/// How far the store reaches. `gaps` are the id ranges missing between its first and its last trade. The first one is the
/// anchor: about trades before it nothing is claimed.
#[derive(Debug, Clone, Default, PartialEq, Serialize)]
pub struct Progress {
    pub last_id: Option<i64>,
    pub gaps: Vec<(i64, i64)>,
}

impl Progress {
    /// Newest id with nothing missing before it.
    pub fn durable_through(&self) -> Option<i64> {
        self.gaps.first().map(|g| g.0 - 1).or(self.last_id)
    }
}

pub trait Store {
    /// Trades, progress and gaps in one transaction. A repeat with the same content changes nothing.
    fn commit(&mut self, batch: &[Trade]) -> Result<(), StoreError>;
    fn progress(&self) -> Result<Progress, StoreError>;
    /// Trades from `since_ms` on by id with their original availability, and the last one before.
    fn load(&self, since_ms: i64) -> Result<Vec<Trade>, StoreError>;
}

pub trait Source {
    /// Up to `limit` trades with ids from `first` on, complete and in order; empty when there are none yet.
    fn fetch(&mut self, first: i64, limit: usize) -> Result<Vec<Trade>, String>;
}

#[derive(Serialize)]
pub struct State {
    pub live: Snapshot,
    pub durable: Snapshot,
    pub durable_through: Option<i64>,
    pub open_gaps: Vec<(i64, i64)>,
    /// Trades in the live state that are not confirmed as stored.
    pub queued: usize,
    /// The queue was full: newer trades exist that not even the live state contains.
    pub overloaded: bool,
}

pub struct Pipeline<S, X> {
    pub store: S,
    pub source: X,
    level: i64,
    capacity: usize,
    live: Engine,
    durable: Engine,
    queue: VecDeque<Trade>,
    progress: Progress,
    /// Newest id in the live state.
    last_id: Option<i64>,
    overloaded: bool,
    /// Refills were sent to the store that the two states do not contain yet.
    stale: bool,
}

impl<S: Store, X: Source> Pipeline<S, X> {
    /// Start or restart: rebuild from the store, close gaps, then fetch what happened meanwhile.
    pub fn start(store: S, source: X, level: i64, capacity: usize, now_ms: i64) -> Result<Self, String> {
        let mut p = Self {
            store, source, level, capacity: capacity.max(1), live: Engine::new(level)?, durable: Engine::new(level)?,
            queue: VecDeque::new(), progress: Progress::default(), last_id: None, overloaded: false, stale: false,
        };
        if !p.rebuild(now_ms)? {
            return Err("store not readable".into());
        }
        p.heal(now_ms)?;
        // What came in while the process was down is fetched like after a full queue.
        p.overloaded = p.last_id.is_some();
        p.catch_up()?;
        Ok(p)
    }

    /// Both states anew from the store. False when it does not answer; then the old states stay as they are.
    fn rebuild(&mut self, now_ms: i64) -> Result<bool, String> {
        let since = (now_ms - now_ms % DAY_MS).min(now_ms - WINDOW_MS);
        let Ok(progress) = self.store.progress() else { return Ok(false) };
        let Ok(trades) = self.store.load(since) else { return Ok(false) };
        let (mut live, mut durable) = (Engine::new(self.level)?, Engine::new(self.level)?);
        for t in &trades {
            live.trade(t)?;
            durable.trade(t)?;
        }
        for t in &self.queue {
            live.trade(t)?;
        }
        self.last_id = self.queue.iter().map(|t| t.id).chain(progress.last_id).max();
        (self.live, self.durable, self.progress) = (live, durable, progress);
        Ok(true)
    }

    /// One trade from the stream. An error means contradictory data: stop and let a person decide.
    pub fn receive(&mut self, t: &Trade) -> Result<(), String> {
        if self.overloaded {
            return Ok(()); // fetched later, in order
        }
        if let Some(last) = self.last_id.filter(|last| t.id > last + 1) {
            // Fill the gap before the trade goes in. If that fails the engines show it and `heal` tries again.
            let wanted = (t.id - last - 1) as usize;
            if wanted <= PAGE && wanted <= self.room() {
                let found = self.source.fetch(last + 1, wanted).unwrap_or_default();
                for x in found.iter().filter(|x| x.id < t.id) {
                    self.accept(x)?;
                }
            }
        }
        if self.room() == 0 {
            self.overloaded = true;
            return Ok(());
        }
        self.accept(t)
    }

    fn room(&self) -> usize {
        self.capacity - self.queue.len()
    }

    fn accept(&mut self, t: &Trade) -> Result<(), String> {
        self.live.trade(t)?;
        self.queue.push_back(*t);
        self.last_id = self.last_id.max(Some(t.id));
        Ok(())
    }

    /// Store the oldest waiting trades; true when they are confirmed. Only then the durable state learns them.
    pub fn flush(&mut self) -> Result<bool, String> {
        let batch: Vec<Trade> = self.queue.iter().take(BATCH).copied().collect();
        if batch.is_empty() {
            self.catch_up()?;
            return Ok(true);
        }
        match self.commit(&batch)? {
            None => Ok(false),
            Some(progress) => {
                for t in &batch {
                    self.durable.trade(t)?;
                }
                self.queue.drain(..batch.len());
                if self.stale {
                    // A gap the store has filled is still a gap in both states until they are rebuilt.
                    let old = self.progress.last_id;
                    self.progress.gaps.extend(progress.gaps.iter().filter(|g| Some(g.0) > old));
                    self.progress.last_id = progress.last_id;
                } else {
                    self.progress = progress;
                }
                self.catch_up()?;
                Ok(true)
            }
        }
    }

    /// Confirmed only when the progress after it is known as well.
    fn commit(&mut self, batch: &[Trade]) -> Result<Option<Progress>, String> {
        match self.store.commit(batch).and_then(|()| self.store.progress()) {
            Ok(progress) => Ok(Some(progress)),
            Err(StoreError::Unavailable) => Ok(None),
            Err(StoreError::Conflict(id)) => Err(format!("trade {id} is stored with different content")),
        }
    }

    /// Fetch gaps of the store again. A filled gap rebuilds both states, trades are never inserted into a running one.
    pub fn heal(&mut self, now_ms: i64) -> Result<(), String> {
        for (first, last) in self.progress.gaps.clone() {
            let limit = ((last - first + 1) as usize).min(PAGE);
            let mut found = self.source.fetch(first, limit).unwrap_or_default();
            found.retain(|t| t.id <= last);
            if !found.is_empty() {
                self.stale = true; // also without an answer: the store may have taken them
                self.commit(&found)?;
            }
        }
        if self.stale {
            self.stale = !self.rebuild(now_ms)?;
        }
        Ok(())
    }

    /// After an overload or a restart: continue right behind the last known trade, as far as there is room.
    fn catch_up(&mut self) -> Result<(), String> {
        while self.overloaded && self.room() > 0 {
            let first = self.last_id.map_or(0, |last| last + 1);
            let wanted = self.room().min(PAGE);
            let Ok(found) = self.source.fetch(first, wanted) else { return Ok(()) };
            for t in &found {
                self.accept(t)?;
            }
            self.overloaded = found.len() == wanted;
        }
        Ok(())
    }

    pub fn state(&mut self, now_ms: i64) -> Result<State, String> {
        Ok(State {
            live: self.live.snapshot(now_ms)?,
            durable: self.durable.snapshot(now_ms)?,
            durable_through: self.progress.durable_through(),
            open_gaps: self.progress.gaps.clone(),
            queued: self.queue.len(),
            overloaded: self.overloaded,
        })
    }
}
