//! Orderflow core for one source and symbol: candles, 1m footprint, day CVD and rolling windows, all in memory.
//!
//! Reference is Python: `CandleAggregator` (candles) and `LiveOrderflowTracker` (windows, visibility, late trades).
//! Quantities and prices are integers in units of 1e-8, like `src/research_lab/depth/book.py`. Candles also carry the
//! float volume summed in trade order, because that is the value TIM stores today.
use serde::Serialize;
use std::collections::{BTreeMap, VecDeque};

pub const SCALE: i64 = 100_000_000;
pub const TIMEFRAMES: [(&str, i64); 4] = [("1m", 60), ("5m", 300), ("15m", 900), ("1h", 3600)];
const WINDOWS: [(&str, i64); 3] = [("1m", 60), ("5m", 300), ("15m", 900)];
const MINUTES: i64 = 23; // 20 baseline minutes plus the last three
const KEEP_MS: i64 = 1_800_000;
const DAY_MS: i64 = 86_400_000;
const EXACT_F64: i64 = 1 << 53; // above this an i64 is not always an exact float

#[derive(Clone, Copy, Debug, PartialEq)]
pub enum Side {
    Buy,
    Sell,
    Unknown,
}

#[derive(Clone, Copy, Debug)]
pub struct Trade {
    pub id: i64,
    pub time_ms: i64,
    pub available_ms: i64,
    pub price: i64,
    pub qty: i64,
    pub price_f: f64,
    pub qty_f: f64,
    pub side: Side,
}

/// Plain decimal text to 1e-8 units. Refuses signs, exponents, blanks, more than 8 decimals and overflow.
pub fn units(text: &str) -> Result<i64, String> {
    let bad = || format!("not a plain decimal with at most 8 places: {text:?}");
    let (whole, part) = text.split_once('.').unwrap_or((text, "0"));
    if whole.is_empty() || part.is_empty() || !whole.bytes().chain(part.bytes()).all(|c| c.is_ascii_digit()) {
        return Err(bad());
    }
    let part = part.trim_end_matches('0');
    if part.len() > 8 {
        return Err(bad());
    }
    let fraction: i64 = format!("{part:0<8}").parse().map_err(|_| bad())?;
    whole.parse::<i64>().ok().and_then(|w| w.checked_mul(SCALE)).and_then(|w| w.checked_add(fraction)).ok_or_else(bad)
}

/// Exact integer ratio as the nearest float; refuses values a float cannot hold exactly.
fn ratio(top: i64, bottom: i64) -> Result<f64, String> {
    if top.abs() >= EXACT_F64 || bottom.abs() >= EXACT_F64 {
        return Err("sum too large for an exact float".into());
    }
    Ok(top as f64 / bottom as f64)
}

fn add(a: i64, b: i64) -> Result<i64, String> {
    a.checked_add(b).ok_or_else(|| "sum overflow".into())
}

/// Units as decimal text without trailing zeros, like `_decimal_text`.
fn text(value: i64) -> String {
    let (whole, part) = (value / SCALE, value % SCALE);
    if part == 0 {
        return whole.to_string();
    }
    format!("{whole}.{part:08}").trim_end_matches('0').to_string()
}

#[derive(Clone, Copy, Default, Serialize)]
pub struct Cell {
    pub buy: i64,
    pub sell: i64,
    pub unknown: i64,
}

impl Cell {
    fn add(&mut self, side: Side, qty: i64) -> Result<(), String> {
        let slot = match side {
            Side::Buy => &mut self.buy,
            Side::Sell => &mut self.sell,
            Side::Unknown => &mut self.unknown,
        };
        *slot = add(*slot, qty)?;
        Ok(())
    }
    fn minus(self, other: Cell) -> Cell {
        Cell { buy: self.buy - other.buy, sell: self.sell - other.sell, unknown: self.unknown - other.unknown }
    }
    fn total(self) -> Result<i64, String> {
        add(add(self.buy, self.sell)?, self.unknown)
    }
}

#[derive(Clone, Serialize)]
pub struct Candle {
    pub timeframe: &'static str,
    pub open_ms: i64,
    pub open: f64,
    pub high: f64,
    pub low: f64,
    pub close: f64,
    /// Float sum in trade order: the value TIM stores today.
    pub volume: f64,
    /// Exact sum in 1e-8 units.
    pub volume_units: i64,
    pub trade_count: u64,
    /// False when trades of this bucket are known to be missing or it was already running at the start.
    pub complete: bool,
    /// 1m only: price level (lower edge, 1e-8 units) to traded quantity per aggressor side.
    #[serde(skip_serializing_if = "BTreeMap::is_empty")]
    pub footprint: BTreeMap<i64, Cell>,
}

#[derive(Serialize)]
pub struct Window {
    trades: usize,
    volume: f64,
    delta: f64,
    buy_share: Option<f64>,
    unknown_volume: f64,
    unknown_trades: u64,
    known_text: String,
    unknown_text: String,
    high: Option<f64>,
    low: Option<f64>,
}

#[derive(Serialize)]
pub struct Day {
    start_ms: i64,
    cvd_units: i64,
    unknown_units: i64,
    high: f64,
    low: f64,
    /// False when the engine started inside this UTC day or trades of it are missing.
    complete: bool,
}

#[derive(Serialize)]
pub struct Snapshot {
    pub schema: &'static str,
    pub as_of_ms: i64,
    pub status: &'static str,
    pub computed_through: Option<i64>,
    pub price: Option<f64>,
    pub last_trade_ms: Option<i64>,
    pub windows: BTreeMap<&'static str, Window>,
    /// The last 23 minutes, oldest first, the last one ending at `as_of_ms`: (volume, delta).
    pub minutes: Vec<(f64, f64)>,
    pub day: Option<Day>,
    pub duplicates: u64,
    pub late: u64,
    pub missing_ids: i64,
    pub not_yet_visible: usize,
}

/// One kept trade with the running totals after it, so any window is a difference of two entries.
struct Entry {
    index: u64,
    id: i64,
    time_ms: i64,
    seen_ms: i64,
    price: f64,
    total: Cell,
    unknown_trades: u64,
    day_start: i64,
    day: Cell,
    day_high: f64,
    day_low: f64,
}

/// Highest/lowest price of one window over the visible trades, updated only with what enters and leaves.
#[derive(Default)]
struct Extremes {
    high: VecDeque<(i64, f64)>,
    low: VecDeque<(i64, f64)>,
}

impl Extremes {
    fn push(&mut self, time: i64, price: f64) {
        while self.high.back().is_some_and(|x| x.1 <= price) {
            self.high.pop_back();
        }
        self.high.push_back((time, price));
        while self.low.back().is_some_and(|x| x.1 >= price) {
            self.low.pop_back();
        }
        self.low.push_back((time, price));
    }
    fn expire(&mut self, start: i64) {
        for side in [&mut self.high, &mut self.low] {
            while side.front().is_some_and(|x| x.0 < start) {
                side.pop_front();
            }
        }
    }
}

pub struct Engine {
    level: i64,
    active: [Option<Candle>; 4],
    entries: VecDeque<Entry>,
    /// Totals before the oldest kept entry.
    base: (Cell, u64),
    /// Index of the first trade no snapshot has seen yet.
    next_visible: u64,
    taken: u64,
    extremes: [Extremes; 3],
    last_id: Option<i64>,
    last_time: i64,
    last_snapshot: i64,
    first_time: Option<i64>,
    /// Newest time a known hole (missing ids, late trade) reaches up to.
    hole_ms: Option<i64>,
    duplicates: u64,
    late: u64,
    missing_ids: i64,
}

impl Engine {
    /// `level`: height of a footprint price level in 1e-8 units.
    pub fn new(level: i64) -> Result<Self, String> {
        if level <= 0 {
            return Err("price level must be positive".into());
        }
        Ok(Self {
            level,
            active: Default::default(),
            entries: VecDeque::new(),
            base: (Cell::default(), 0),
            next_visible: 0,
            taken: 0,
            extremes: Default::default(),
            last_id: None,
            last_time: i64::MIN,
            last_snapshot: i64::MIN,
            first_time: None,
            hole_ms: None,
            duplicates: 0,
            late: 0,
            missing_ids: 0,
        })
    }

    /// Take one trade in delivery order; returns the candles it closed.
    pub fn trade(&mut self, t: &Trade) -> Result<Vec<Candle>, String> {
        if t.price <= 0 || t.qty <= 0 || t.id < 0 || t.time_ms < 0 {
            return Err("price and quantity must be positive, id and time not negative".into());
        }
        if self.last_id.is_some_and(|last| t.id <= last) {
            self.duplicates += 1;
            return Ok(vec![]);
        }
        let missing = self.last_id.map_or(0, |last| t.id - last - 1);
        self.last_id = Some(t.id);
        self.missing_ids += missing;
        if t.time_ms < self.last_time {
            // Never inserted back in time: whatever it belongs to stays marked incomplete.
            self.late += 1;
            self.hole(self.last_time);
            return Ok(vec![]);
        }
        if missing > 0 {
            self.hole(t.time_ms);
        }
        let mut closed = vec![];
        let second = t.time_ms / 1000;
        for (slot, (name, seconds)) in self.active.iter_mut().zip(TIMEFRAMES) {
            let open_ms = (second - second % seconds) * 1000;
            if slot.as_ref().is_some_and(|c| c.open_ms != open_ms) {
                closed.extend(slot.take());
            }
            let candle = slot.get_or_insert_with(|| Candle {
                timeframe: name, open_ms, open: t.price_f, high: t.price_f, low: t.price_f, close: t.price_f,
                volume: 0.0, volume_units: 0, trade_count: 0,
                // The first bucket may have started before the engine; a hole just before this trade may reach into it.
                complete: self.first_time.is_some() && missing == 0,
                footprint: BTreeMap::new(),
            });
            candle.high = candle.high.max(t.price_f);
            candle.low = candle.low.min(t.price_f);
            candle.close = t.price_f;
            candle.volume += t.qty_f;
            candle.volume_units = add(candle.volume_units, t.qty)?;
            candle.trade_count += 1;
            if seconds == 60 {
                candle.footprint.entry(t.price - t.price % self.level).or_default().add(t.side, t.qty)?;
            }
        }
        self.first_time.get_or_insert(t.time_ms);
        self.last_time = t.time_ms;
        self.keep(t)?;
        Ok(closed)
    }

    /// A known hole reaching up to `until_ms`: every running candle is incomplete.
    fn hole(&mut self, until_ms: i64) {
        self.hole_ms = Some(self.hole_ms.map_or(until_ms, |h| h.max(until_ms)));
        for candle in self.active.iter_mut().flatten() {
            candle.complete = false;
        }
    }

    fn keep(&mut self, t: &Trade) -> Result<(), String> {
        let day_start = t.time_ms - t.time_ms % DAY_MS;
        let previous = self.entries.back();
        let (mut total, mut unknown_trades) = previous.map_or(self.base, |e| (e.total, e.unknown_trades));
        let same_day = previous.filter(|e| e.day_start == day_start);
        let mut day = same_day.map_or(Cell::default(), |e| e.day);
        let day_high = same_day.map_or(t.price_f, |e| e.day_high.max(t.price_f));
        let day_low = same_day.map_or(t.price_f, |e| e.day_low.min(t.price_f));
        total.add(t.side, t.qty)?;
        day.add(t.side, t.qty)?;
        unknown_trades += u64::from(t.side == Side::Unknown);
        // Visible only once every earlier trade is: a snapshot always sees a prefix of the stream.
        let seen_ms = t.time_ms.max(t.available_ms).max(previous.map_or(i64::MIN, |e| e.seen_ms));
        self.entries.push_back(Entry {
            index: self.taken, id: t.id, time_ms: t.time_ms, seen_ms, price: t.price_f, total, unknown_trades,
            day_start, day, day_high, day_low,
        });
        self.taken += 1;
        Ok(())
    }

    /// State as it could be known at `now_ms`. Work grows with the new and expired trades, not with the window.
    pub fn snapshot(&mut self, now_ms: i64) -> Result<Snapshot, String> {
        if now_ms < self.last_snapshot {
            return Err("snapshot time went backwards".into());
        }
        self.last_snapshot = now_ms;
        let end = self.entries.partition_point(|e| e.seen_ms <= now_ms);
        let first = self.entries.front().map_or(self.taken, |e| e.index);
        for e in self.entries.range((self.next_visible.max(first) - first) as usize..end) {
            self.extremes.iter_mut().for_each(|x| x.push(e.time_ms, e.price));
            self.next_visible = e.index + 1;
        }
        let entries = &self.entries;
        let base = self.base;
        // Totals before the first visible trade at or after `start_ms`.
        let before = |start_ms: i64| {
            let position = entries.partition_point(|e| e.time_ms < start_ms).min(end);
            let (total, unknown) = if position == 0 { base } else { (entries[position - 1].total, entries[position - 1].unknown_trades) };
            (position, total, unknown)
        };
        let (_, until, unknown_until) = before(i64::MAX);
        let mut windows = BTreeMap::new();
        for ((name, seconds), extremes) in WINDOWS.into_iter().zip(&mut self.extremes) {
            let start_ms = now_ms - seconds * 1000;
            extremes.expire(start_ms);
            let (position, from, unknown_from) = before(start_ms);
            let sums = until.minus(from);
            let known = add(sums.buy, sums.sell)?;
            windows.insert(name, Window {
                trades: end - position,
                volume: ratio(sums.total()?, SCALE)?,
                delta: ratio(sums.buy - sums.sell, SCALE)?,
                buy_share: if known > 0 { Some(ratio(sums.buy, known)?) } else { None },
                unknown_volume: ratio(sums.unknown, SCALE)?,
                unknown_trades: unknown_until - unknown_from,
                known_text: text(known),
                unknown_text: text(sums.unknown),
                high: extremes.high.front().map(|x| x.1),
                low: extremes.low.front().map(|x| x.1),
            });
        }
        let mut minutes = vec![];
        for minute in 0..MINUTES {
            let start_ms = now_ms - (MINUTES - minute) * 60_000;
            let sums = before(start_ms + 60_000).1.minus(before(start_ms).1);
            minutes.push((ratio(sums.total()?, SCALE)?, ratio(sums.buy - sums.sell, SCALE)?));
        }
        let last = end.checked_sub(1).map(|i| &entries[i]);
        // Holes count as soon as they are known, even if the trade after them is not visible yet.
        let whole_since = |start_ms: i64| self.first_time.is_some_and(|f| f < start_ms) && self.hole_ms.is_none_or(|h| h < start_ms);
        let status = match last {
            None => "UNBEKANNT",
            Some(e) if now_ms - e.time_ms > 120_000 => "VERZUG",
            Some(_) if !whole_since(now_ms - 900_000) => "LÜCKE",
            Some(_) => "OK",
        };
        let today = now_ms - now_ms.rem_euclid(DAY_MS);
        let snapshot = Snapshot {
            schema: "engine-state/1", as_of_ms: now_ms, status,
            computed_through: last.map(|e| e.id), price: last.map(|e| e.price), last_trade_ms: last.map(|e| e.time_ms),
            windows, minutes,
            day: last.filter(|e| e.day_start == today).map(|e| Day {
                start_ms: e.day_start, cvd_units: e.day.buy - e.day.sell, unknown_units: e.day.unknown,
                high: e.day_high, low: e.day_low, complete: whole_since(e.day_start),
            }),
            duplicates: self.duplicates, late: self.late, missing_ids: self.missing_ids,
            not_yet_visible: entries.len() - end,
        };
        // Keep the newest visible trade: price and day values live on after its window is over.
        while self.entries.len() > 1 && self.entries[1].seen_ms <= now_ms && self.entries[0].time_ms < now_ms - KEEP_MS {
            let gone = self.entries.pop_front().expect("checked");
            self.base = (gone.total, gone.unknown_trades);
        }
        Ok(snapshot)
    }
}
