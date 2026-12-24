//! Local order book kept in step with a depth stream. Same rules as `DepthSync` in src/research_lab/depth/sync.py
//! (Binance USD-M futures: every event names the last id of the one before in `pu`; the spot stream has no `pu`).
use crate::core::units;
use serde::Deserialize;
use std::collections::{BTreeMap, VecDeque};

const MAX_BUFFER: usize = 20_000;

type Levels = Vec<(String, String)>;
/// Price and quantity in 1e-8 units.
type Side = Vec<(i64, i64)>;

#[derive(Clone, Deserialize)]
pub struct Event {
    #[serde(rename = "U")]
    pub first: i64,
    #[serde(rename = "u")]
    pub last: i64,
    #[serde(rename = "pu")]
    pub previous: i64,
    #[serde(rename = "b", default)]
    pub bids: Levels,
    #[serde(rename = "a", default)]
    pub asks: Levels,
}

#[derive(Deserialize)]
pub struct Start {
    #[serde(rename = "lastUpdateId")]
    pub last_id: i64,
    #[serde(default)]
    pub bids: Levels,
    #[serde(default)]
    pub asks: Levels,
}

enum Sync {
    /// Unusable until a snapshot arrives.
    Lost,
    /// Snapshot loaded, waiting for the event that bridges it. Still unusable.
    Loaded(i64),
    /// In step up to this id.
    Valid(i64),
}

pub struct Book {
    bids: BTreeMap<i64, i64>,
    asks: BTreeMap<i64, i64>,
    sync: Sync,
    buffer: VecDeque<Event>,
}

impl Default for Book {
    fn default() -> Self {
        Self { bids: BTreeMap::new(), asks: BTreeMap::new(), sync: Sync::Lost, buffer: VecDeque::new() }
    }
}

fn set(side: &mut BTreeMap<i64, i64>, levels: &Levels) -> Result<(), String> {
    for (price, qty) in levels {
        match (units(price)?, units(qty)?) {
            (price, 0) => side.remove(&price),
            (price, qty) => side.insert(price, qty),
        };
    }
    Ok(())
}

impl Book {
    /// Connection lost or gap: the book is unusable until the next snapshot is bridged.
    pub fn invalidate(&mut self) {
        self.sync = Sync::Lost;
        self.buffer.clear();
    }

    pub fn snapshot(&mut self, start: &Start) -> Result<(), String> {
        self.bids.clear();
        self.asks.clear();
        set(&mut self.bids, &start.bids)?;
        set(&mut self.asks, &start.asks)?;
        self.sync = Sync::Loaded(start.last_id);
        for event in std::mem::take(&mut self.buffer) {
            self.event(event)?;
        }
        Ok(())
    }

    pub fn event(&mut self, event: Event) -> Result<&'static str, String> {
        match self.sync {
            Sync::Valid(last) if event.previous == last => self.apply(&event),
            Sync::Valid(_) => {
                self.invalidate();
                self.buffer.push_back(event);
                Ok("gap")
            }
            Sync::Lost => {
                self.buffer.push_back(event);
                if self.buffer.len() > MAX_BUFFER {
                    self.buffer.pop_front();
                }
                Ok("buffered")
            }
            Sync::Loaded(start) if event.last < start => Ok("dropped"),
            Sync::Loaded(start) if event.first > start => {
                // The snapshot is older than the stream: ask for a newer one.
                self.sync = Sync::Lost;
                self.buffer.push_back(event);
                Ok("stale")
            }
            Sync::Loaded(_) => self.apply(&event),
        }
    }

    fn apply(&mut self, event: &Event) -> Result<&'static str, String> {
        set(&mut self.bids, &event.bids)?;
        set(&mut self.asks, &event.asks)?;
        self.sync = Sync::Valid(event.last);
        if self.bids.last_key_value().zip(self.asks.first_key_value()).is_some_and(|(bid, ask)| bid.0 >= ask.0) {
            self.invalidate(); // a crossed book means this state is wrong
        }
        Ok("applied")
    }

    /// Bids and asks from the best price on; nothing while the book is not proven to be in step.
    pub fn levels(&self) -> Option<(Side, Side)> {
        let copy = |x: (&i64, &i64)| (*x.0, *x.1);
        matches!(self.sync, Sync::Valid(_)).then(|| (self.bids.iter().rev().map(copy).collect(), self.asks.iter().map(copy).collect()))
    }

    pub fn needs_snapshot(&self) -> bool {
        matches!(self.sync, Sync::Lost)
    }
}
