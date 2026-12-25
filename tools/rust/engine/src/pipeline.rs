//! Received trades on their way into the store, and the two states Python may read: computed and durable.
//!
//! The durable state is a second engine that is only fed with trades whose commit was confirmed. No mark on the live
//! state could give that, because the live state already contains later trades. Store and source are traits: simulated ones
//! are in tests/recovery.rs, real ones in tools/rust/receiver.
use crate::core::{Engine, Snapshot, Trade};
use serde::Serialize;
use std::collections::{BTreeSet, VecDeque};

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
    /// The store cannot go on, and trying again would not help: a rule of a table is against these trades, or its connections
    /// hang for good. Never retried.
    Broken(String),
}

/// Id ranges in order, overlapping and touching ones joined.
fn joined(mut ranges: Vec<(i64, i64)>) -> Vec<(i64, i64)> {
    ranges.sort_unstable();
    let mut out: Vec<(i64, i64)> = vec![];
    for (first, last) in ranges {
        match out.last_mut() {
            Some(open) if first <= open.1 + 1 => open.1 = open.1.max(last),
            _ => out.push((first, last)),
        }
    }
    out
}

/// The ranges without this id. False when none of them held it.
fn without(ranges: &mut Vec<(i64, i64)>, id: i64) -> bool {
    let Some(at) = ranges.iter().position(|g| g.0 <= id && id <= g.1) else { return false };
    let (from, to) = ranges[at];
    ranges.splice(at..=at, [(from, id - 1), (id + 1, to)].into_iter().filter(|g| g.0 <= g.1));
    true
}

/// How far the store reaches. `gaps` are the id ranges missing between its first and its last trade. The first one is the
/// anchor: about trades before it nothing is claimed.
#[derive(Debug, Clone, Default, PartialEq, Serialize)]
pub struct Progress {
    pub first_id: Option<i64>,
    pub last_id: Option<i64>,
    pub gaps: Vec<(i64, i64)>,
}

impl Progress {
    /// A trade the store did not have yet although it holds newer ones.
    fn lacks(&self, id: i64) -> bool {
        self.first_id.is_some_and(|first| id < first) || self.gaps.iter().any(|g| g.0 <= id && id <= g.1)
    }

    /// The store has this id now.
    pub fn add(&mut self, id: i64) {
        let (Some(first), Some(last)) = (self.first_id, self.last_id) else {
            (self.first_id, self.last_id) = (Some(id), Some(id));
            return;
        };
        // First, because a store may tell a gap that ends right before its anchor.
        if without(&mut self.gaps, id) {
            return;
        }
        (self.first_id, self.last_id) = (Some(first.min(id)), Some(last.max(id)));
        if id > last + 1 {
            self.gaps.push((last + 1, id - 1));
        } else if id < first - 1 {
            self.gaps.insert(0, (id + 1, first - 1));
        }
    }

    /// Newest id with nothing missing before it.
    pub fn durable_through(&self) -> Option<i64> {
        self.gaps.first().map(|g| g.0 - 1).or(self.last_id)
    }

    /// The store has this trade for sure: it lies between its first and its last one and in none of the gaps.
    pub fn has(&self, id: i64) -> bool {
        self.last_id.is_some_and(|last| id <= last) && !self.lacks(id)
    }
}

pub trait Store {
    /// Trades, progress and gaps in one transaction. A repeat with the same content changes nothing.
    fn commit(&mut self, batch: &[Trade]) -> Result<(), StoreError>;
    fn progress(&self) -> Result<Progress, StoreError>;
    /// Trades from `since_ms` on by id with their original availability, and the last one before.
    fn load(&self, since_ms: i64) -> Result<Vec<Trade>, StoreError>;
}

impl<S: Store + ?Sized> Store for Box<S> {
    fn commit(&mut self, batch: &[Trade]) -> Result<(), StoreError> {
        (**self).commit(batch)
    }
    fn progress(&self) -> Result<Progress, StoreError> {
        (**self).progress()
    }
    fn load(&self, since_ms: i64) -> Result<Vec<Trade>, StoreError> {
        (**self).load(since_ms)
    }
}

/// None while the store does not answer: that may pass. Anything else it says ends the run, whatever was asked.
fn answered<T>(answer: Result<T, StoreError>) -> Result<Option<T>, String> {
    match answer {
        Ok(answer) => Ok(Some(answer)),
        Err(StoreError::Unavailable) => Ok(None),
        Err(StoreError::Conflict(id)) => Err(format!("trade {id} is stored with different content")),
        Err(StoreError::Broken(why)) => Err(format!("the store cannot go on: {why}")),
    }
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
    /// One of the two states lacks a trade that arrived late or went straight to the store; `heal` rebuilds both.
    pub repair_pending: bool,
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
    /// Newest id the stream showed, also of trades left out while overloaded. The overload is over only when it is in.
    seen: Option<i64>,
    /// The newest trades the stream brought while overloaded, without a break. Where the fetched ones reach them, or where
    /// they follow the last known trade by themselves, the stream takes over again, also while the exchange's history stays
    /// behind its stream.
    ahead: VecDeque<Trade>,
    overloaded: bool,
    /// The exchange's newest answer reached the end of what it shows, and nothing has come in since. False after a question
    /// that got no answer.
    end: bool,
    /// A trade came after newer ones, or a refill went straight to the store: a state lacks it until both are rebuilt.
    stale: bool,
    /// The smallest and the largest id of the trades the stream brought late or again when the queue was full.
    left_out: Option<(i64, i64)>,
    /// Known gaps before the store's first trade, where its progress claims nothing. The store told them once, and that it
    /// tells one no longer does not close it: each stays open, and is asked for, until its trades are confirmed as stored.
    owed: Vec<(i64, i64)>,
    /// Ids the store has confirmed since the last rebuild although a gap known here holds them. Until both states are
    /// rebuilt they are gaps of the states, no longer of the store: a repair begins at the first trade of a gap that is
    /// not among them, and stores none of them again.
    filled: BTreeSet<i64>,
    /// False where another writer fills the gaps of the store: then none is fetched here.
    fill_gaps: bool,
}

impl<S: Store, X: Source> Pipeline<S, X> {
    /// Start or restart: rebuild from the store, close gaps, then fetch what happened meanwhile.
    pub fn start(store: S, source: X, level: i64, capacity: usize, now_ms: i64) -> Result<Self, String> {
        Self::begin(store, source, level, capacity, now_ms, true)
    }

    /// Like `start`. Without `fill_gaps` the gaps of the store are another writer's: they stay known and open here, and
    /// `heal` fetches none of them. What follows the last known trade is fetched as ever, also a short gap in the stream
    /// before the trade that shows it goes in.
    pub fn begin(store: S, source: X, level: i64, capacity: usize, now_ms: i64, fill_gaps: bool) -> Result<Self, String> {
        let mut p = Self {
            store, source, level, capacity: capacity.max(1), live: Engine::new(level)?, durable: Engine::new(level)?,
            queue: VecDeque::new(), progress: Progress::default(), last_id: None, seen: None, ahead: VecDeque::new(), overloaded: false, end: false,
            stale: false, left_out: None, owed: vec![], filled: BTreeSet::new(), fill_gaps,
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
        let Some(progress) = answered(self.store.progress())? else { return Ok(false) };
        let Some(trades) = answered(self.store.load(since))? else { return Ok(false) };
        let (mut live, mut durable) = (Engine::new(self.level)?, Engine::new(self.level)?);
        for t in &trades {
            durable.trade(t)?;
        }
        // Waiting trades may be older than stored ones, so both go in together by id.
        let mut all = trades;
        all.extend(&self.queue);
        all.sort_by_key(|t| t.id);
        for t in &all {
            live.trade(t)?;
        }
        let last_id = self.queue.iter().map(|t| t.id).chain(progress.last_id).max();
        self.end &= last_id == self.last_id; // a newer trade of another writer: nobody has asked what follows it
        self.last_id = last_id;
        // From its first trade on the store tells its gaps itself. About what lies before that one it says nothing, so a
        // gap that was known there is closed only by what the store has confirmed of it.
        let mut open = self.gaps();
        for id in std::mem::take(&mut self.filled) {
            without(&mut open, id);
        }
        self.owed = open.into_iter().map(|g| (g.0, progress.first_id.map_or(g.1, |first| g.1.min(first - 1)))).filter(|g| g.0 <= g.1).collect();
        (self.live, self.durable, self.progress) = (live, durable, progress);
        Ok(true)
    }

    /// One trade from the stream; true when it went into the live state. An error means contradictory data: stop and let a
    /// person decide.
    pub fn receive(&mut self, t: &Trade) -> Result<bool, String> {
        self.seen = self.seen.max(Some(t.id));
        if !self.overloaded {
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
            if self.room() > 0 {
                return self.accept(t).map(|()| true);
            }
            self.overloaded = true;
        }
        if self.last_id.is_some_and(|last| t.id <= last) {
            // Late, or a repeat. Fetching goes on behind the last known trade and never brings this one, so with room it
            // goes in as at any other time, and what is kept of the stream follows the last known trade behind it as
            // behind any other. Without room it is left out, and that is told.
            if self.room() > 0 {
                self.accept(t)?;
                self.join(t.available_ms)?;
                return Ok(true);
            }
            self.left_out = Some(self.left_out.map_or((t.id, t.id), |(first, last)| (first.min(t.id), last.max(t.id))));
            return Ok(false);
        }
        // Left out and fetched later, in order. Only the newest ones are kept, for the moment the fetched trades reach them.
        // Where they follow right behind the last known trade there is nothing to fetch, whatever the exchange shows: those
        // go in first, because the new trade may push them out of what is kept.
        let before = self.last_id;
        self.join(t.available_ms)?;
        if Some(t.id) > self.last_id {
            let (first, newest) = (self.ahead.front().map(|x| x.id), self.ahead.back().map(|x| x.id));
            if Some(t.id - 1) == self.last_id && self.room() > 0 {
                // It follows the last known trade itself, late or not: it goes in, and what is kept may follow it.
                self.ahead.push_front(*t);
            } else if newest.is_none_or(|newest| t.id > newest) {
                if newest.is_some_and(|newest| t.id != newest + 1) {
                    self.ahead.clear();
                }
                if self.ahead.len() == PAGE {
                    self.ahead.pop_front();
                }
                self.ahead.push_back(*t);
            } else if first == Some(t.id + 1) && self.ahead.len() < PAGE {
                self.ahead.push_front(*t); // the one that was missing right before the kept ones; it waits with them
            }
            // Anything else is a repeat of a kept trade, or has nothing known on either side of it: that is fetched later.
            self.join(t.available_ms)?;
        }
        Ok(Some(t.id) > before && Some(t.id) <= self.last_id)
    }

    /// The kept trades of the stream go on right behind the last known one, as far as there is room. They go in as of `at`,
    /// a moment after every state so far: none of those had them. True when one went in; then the overload is over as soon
    /// as the newest trade the stream showed is in. Called from outside after `heal`, or nothing would let them in while
    /// no trade comes and the exchange shows nothing: `at` is that moment, not the one the repair began.
    pub fn join(&mut self, at: i64) -> Result<bool, String> {
        let mut joined = false;
        while let Some(next) = self.ahead.front().copied() {
            let known = Some(next.id) <= self.last_id; // it came in another way meanwhile
            if !known && (self.room() == 0 || Some(next.id - 1) != self.last_id) {
                break;
            }
            self.ahead.pop_front();
            if !known {
                self.accept(&Trade { available_ms: at, ..next })?;
                joined = true;
            }
        }
        if joined {
            self.overloaded = self.last_id < self.seen;
        }
        Ok(joined)
    }

    /// Every gap known here: those the store tells, and those it told once.
    fn gaps(&self) -> Vec<(i64, i64)> {
        joined([self.owed.clone(), self.progress.gaps.clone()].concat())
    }

    /// Accepted trades whose storage is not confirmed yet, in order of arrival.
    pub fn waiting(&self) -> impl Iterator<Item = &Trade> {
        self.queue.iter()
    }

    fn room(&self) -> usize {
        self.capacity - self.queue.len()
    }

    fn accept(&mut self, t: &Trade) -> Result<(), String> {
        self.end = false; // nobody has asked yet what follows it
        self.stale |= self.live.misses(t.id);
        self.live.trade(t)?;
        self.queue.push_back(*t);
        self.last_id = self.last_id.max(Some(t.id));
        Ok(())
    }

    /// Store the oldest waiting trades; true when they are confirmed. Only then the durable state learns them.
    pub fn flush(&mut self) -> Result<bool, String> {
        let mut batch: Vec<Trade> = self.queue.iter().take(BATCH).copied().collect();
        if batch.is_empty() {
            self.catch_up()?;
            return Ok(true);
        }
        batch.sort_by_key(|t| t.id); // one transaction, so the order inside is free
        match self.commit(&batch)? {
            None => Ok(false),
            Some(progress) => {
                let (mut missed, mut expected) = (vec![], self.progress.clone());
                for t in &batch {
                    // About trades before its anchor only the store knows.
                    if self.progress.first_id.is_none_or(|first| t.id >= first) {
                        expected.add(t.id);
                    }
                    if self.progress.lacks(t.id) {
                        missed.push((t.id, t.id));
                    }
                    self.durable.trade(t)?;
                }
                // More than we stored: another writer's trades, which neither state has seen. Also before our first one.
                self.stale |= !missed.is_empty() || (expected.last_id, &expected.gaps) != (progress.last_id, &progress.gaps)
                    || progress.first_id < expected.first_id;
                self.queue.drain(..batch.len());
                if self.stale {
                    // A gap the store has filled is still a gap in both states until they are rebuilt.
                    self.filled.extend(missed.iter().map(|m| m.0));
                    let known = std::mem::take(&mut self.progress.gaps);
                    let gaps = joined([known, expected.gaps, progress.gaps.clone(), missed].concat());
                    self.progress = Progress { gaps, ..progress };
                } else {
                    self.progress = progress;
                }
                self.catch_up()?;
                Ok(true)
            }
        }
    }

    /// For waiting trades: confirmed only when the progress after it is known as well. Until then they wait on, and go to
    /// the store once more.
    fn commit(&mut self, batch: &[Trade]) -> Result<Option<Progress>, String> {
        answered(self.store.commit(batch).and_then(|()| self.store.progress()))
    }

    /// Fetch gaps of the store again and rebuild if a state lacks something. A filled gap rebuilds both states, trades are never inserted into a running one.
    /// The gaps the store no longer tells are fetched as well.
    pub fn heal(&mut self, now_ms: i64) -> Result<(), String> {
        for (first, last) in if self.fill_gaps { self.gaps() } else { vec![] } {
            // What the store has confirmed of a gap is a gap of the states only, however often their rebuild fails: the
            // question begins at the first trade of it that is not confirmed, and no confirmed one is stored again.
            let Some(first) = (first..=last).find(|id| !self.filled.contains(id)) else { continue };
            let limit = ((last - first + 1) as usize).min(PAGE);
            let mut found = self.source.fetch(first, limit).unwrap_or_default();
            found.retain(|t| t.id <= last && !self.filled.contains(&t.id));
            // What already waits here arrived first, and that arrival is the one to store.
            for t in &mut found {
                t.check()?; // these go to the store without passing a state first
                if let Some(first) = self.queue.iter().find(|x| x.id == t.id) {
                    if !first.same(t) {
                        return Err(format!("trade {} delivered twice with different content", t.id));
                    }
                    *t = *first;
                }
            }
            for part in found.chunks(BATCH) {
                self.stale = true; // also without an answer: the store may have taken them
                // The store's word that it took them counts by itself; how far it reaches, the rebuild below asks. If
                // it counted only together with that answer, a trade could stay owed for good although it is stored.
                if answered(self.store.commit(part))?.is_none() {
                    break;
                }
                self.filled.extend(part.iter().map(|t| t.id));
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
            if !self.page()?.is_some_and(|found| found > 0) {
                break; // no answer, or the exchange does not show yet what the stream did
            }
        }
        Ok(())
    }

    /// Fetch what comes right behind the last known trade, then let the kept trades of the stream go on from there. None
    /// without an answer, otherwise how many trades were fetched. Afterwards it is known whether more is owed, and whether
    /// the answer was the end of what the exchange has: fewer than asked for, and none of the stream behind them, because
    /// about what follows those nobody has asked.
    fn page(&mut self) -> Result<Option<usize>, String> {
        let wanted = self.room().min(PAGE);
        self.end = false;
        let Ok(found) = self.source.fetch(self.last_id.map_or(0, |last| last + 1), wanted) else { return Ok(None) };
        for t in &found {
            self.accept(t)?;
        }
        // They go in together with what was fetched, as of the same moment: no earlier state had them.
        let joined = match found.last() {
            Some(newest) => self.join(newest.available_ms)?,
            None => false,
        };
        let full = found.len() == wanted;
        // A full page says that there is more, unless the stream has taken over.
        self.overloaded = (full && !joined) || self.last_id < self.seen;
        self.end = !full && !joined && !self.overloaded;
        Ok(Some(found.len()))
    }

    /// Ask once for what is newer than the last known trade; nothing else would find a gap at the end. True when the answer
    /// was all the exchange has and nothing the stream showed is owed. Then nothing more comes in until the next trade.
    /// False without an answer, and when more may follow what came in: then the next question tells.
    pub fn refresh(&mut self) -> Result<bool, String> {
        self.end = false;
        if self.last_id.is_some() && self.room() > 0 {
            self.page()?;
        }
        Ok(self.end)
    }

    /// Whether the newest answer of the exchange was the end of what it has, with nothing come in since. That answer may
    /// also be one the pipeline asked for itself while it caught up; an older one does not count after a question that got
    /// none.
    pub fn end_known(&self) -> bool {
        self.end
    }

    /// The store has confirmed this trade. `State::durable_through` says less: it also waits for the durable state, and a
    /// trade with an earlier time than the one before it is stored but never goes into a state.
    pub fn stored(&self, id: i64) -> bool {
        self.progress.has(id)
    }

    /// The smallest and the largest id of the trades the stream brought when they were not newer than the last known one
    /// and the queue was full. Such a trade is fetched only if it lies in a gap. Whoever calls a run whole has to ask
    /// whether these two are stored: one before the first stored trade never will be.
    pub fn left_out(&self) -> Option<(i64, i64)> {
        self.left_out
    }

    pub fn state(&mut self, now_ms: i64) -> Result<State, String> {
        let durable = self.durable.snapshot(now_ms)?;
        // A stored trade from a moment our clock has not reached is not in the durable state yet.
        let through = self.progress.durable_through().min(durable.computed_through);
        Ok(State {
            live: self.live.snapshot(now_ms)?,
            // Nor does it pass a gap the store no longer tells.
            durable_through: self.owed.first().map_or(through, |g| through.min(Some(g.0 - 1))),
            durable,
            open_gaps: self.gaps(),
            queued: self.queue.len(),
            overloaded: self.overloaded,
            repair_pending: self.stale,
        })
    }
}
