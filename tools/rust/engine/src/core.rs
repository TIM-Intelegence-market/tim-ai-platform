//! Orderflow core for one source and symbol: candles, 1m footprint, day CVD and rolling windows, all in memory.
//!
//! Reference is Python: `CandleAggregator` (candles) and `LiveOrderflowTracker` (windows, visibility, late trades).
//! Quantities and prices are integers in units of 1e-8, like `src/research_lab/depth/book.py`. Candles also carry the
//! float volume summed in trade order, because that is the value TIM stores today.
use serde::Serialize;
use std::collections::{BTreeMap, HashMap, VecDeque};

pub const SCALE: i64 = 100_000_000;
pub const TIMEFRAMES: [(&str, i64); 4] = [("1m", 60), ("5m", 300), ("15m", 900), ("1h", 3600)];
const WINDOWS: [(&str, i64); 3] = [("1m", 60), ("5m", 300), ("15m", 900)];
/// Older than this the newest trade means that data are stuck on the way. BTCUSDT was never quiet for longer than 10.5 s in the
/// 24 hours of 23/24.12.2026, while both real stalls passed 15 s. A rarely traded coin needs its own value.
const DELAYED_MS: i64 = 15_000;
const MINUTES: i64 = 23; // 20 baseline minutes plus the last three
const KEEP_MS: i64 = 1_800_000;
const DAY_MS: i64 = 86_400_000;
const EXACT_F64: i128 = 1 << 53; // above this an integer is not always an exact float
const ROUND_TRIP: i64 = 1_000_000_000_000_000; // up to 15 digits a decimal survives text -> float -> shortest text
const LAST_MS: i64 = 253_402_300_799_999; // end of the year 9999, the last time Python can represent

#[derive(Clone, Copy, Debug, PartialEq)]
pub enum Side {
    Buy,
    Sell,
    Unknown,
}

#[derive(Clone, Copy, Debug, PartialEq)]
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

impl Trade {
    /// Same trade delivered again: everything but the delivery time agrees.
    pub(crate) fn same(&self, other: &Trade) -> bool {
        Trade { available_ms: 0, ..*self } == Trade { available_ms: 0, ..*other }
    }

    /// What no state takes. Asked before anything is computed or stored.
    pub(crate) fn check(&self) -> Result<(), String> {
        if self.price <= 0 || self.qty <= 0 || self.id < 0 {
            return Err("price and quantity must be positive, id not negative".into());
        }
        if !(0..=LAST_MS).contains(&self.time_ms) || !(0..=LAST_MS).contains(&self.available_ms) {
            return Err("time out of range".into());
        }
        Ok(())
    }
}

/// Text to exact units and float. Refuses the rare long number whose float reads back as another decimal, because the
/// Python reference sums that other decimal.
pub fn decimal(text: &str) -> Result<(i64, f64), String> {
    let (exact, float) = (units(text)?, text.parse::<f64>().map_err(|e| e.to_string())?);
    if exact >= ROUND_TRIP && units(&float.to_string()) != Ok(exact) {
        return Err(format!("not exact as a float: {text:?}"));
    }
    Ok((exact, float))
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
fn ratio(top: i128, bottom: i128) -> Result<f64, String> {
    if top.abs() >= EXACT_F64 || bottom.abs() >= EXACT_F64 {
        return Err("sum too large for an exact float".into());
    }
    Ok(top as f64 / bottom as f64)
}

fn add(a: i64, b: i64) -> Result<i64, String> {
    a.checked_add(b).ok_or_else(|| "sum overflow".into())
}

/// Units as decimal text without trailing zeros, like `_decimal_text`.
fn text(value: i128) -> String {
    let (whole, part) = (value / i128::from(SCALE), value % i128::from(SCALE));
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
}

/// Running totals since the start of the process. Wide on purpose: trades that left every window must never overflow it.
#[derive(Clone, Copy, Default)]
struct Total {
    buy: i128,
    sell: i128,
    unknown: i128,
    unknown_trades: u64,
}

impl Total {
    fn add(&mut self, side: Side, qty: i64) {
        match side {
            Side::Buy => self.buy += i128::from(qty),
            Side::Sell => self.sell += i128::from(qty),
            Side::Unknown => {
                self.unknown += i128::from(qty);
                self.unknown_trades += 1;
            }
        }
    }
    fn minus(self, other: Total) -> Total {
        Total {
            buy: self.buy - other.buy, sell: self.sell - other.sell, unknown: self.unknown - other.unknown,
            unknown_trades: self.unknown_trades - other.unknown_trades,
        }
    }
    fn volume(self) -> i128 {
        self.buy + self.sell + self.unknown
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
    /// False when trades of this bucket were known to be missing at `known_ms` or it was already running at the start.
    /// A `Hole` row that reaches into the bucket takes a true value back, also after the candle was printed.
    pub complete: bool,
    /// When the trade that closed this candle was visible.
    pub known_ms: i64,
    /// When the first late trade of this bucket is known; it counts against `complete` only from then on.
    #[serde(skip)]
    late_ms: Option<i64>,
    /// 1m only: price level (lower edge, 1e-8 units) to traded quantity per aggressor side.
    #[serde(skip_serializing_if = "BTreeMap::is_empty")]
    pub footprint: BTreeMap<i64, Cell>,
}

/// Trades that are not in the results: ids never delivered (`missing`) or delivered too late to be used (`late`).
#[derive(Clone, Copy, Serialize)]
pub struct Hole {
    pub hole: &'static str,
    pub first_id: i64,
    pub last_id: i64,
    /// The trades happened somewhere in this span, both ends included.
    pub from_ms: i64,
    pub until_ms: i64,
    pub known_ms: i64,
}

#[derive(Serialize)]
#[serde(untagged)]
pub enum Row {
    Candle(Candle),
    Hole(Hole),
}

#[derive(Serialize)]
pub struct Minute {
    volume: f64,
    delta: f64,
    complete: bool,
}

#[derive(Serialize)]
pub struct Window {
    complete: bool,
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
    /// The same two as float sums in trade order: the values the Python tracker rounds and reports.
    cvd: f64,
    unknown_volume: f64,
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
    /// The last 23 minutes, oldest first, the last one ending at `as_of_ms`.
    pub minutes: Vec<Minute>,
    pub day: Option<Day>,
    /// Price levels traded in the 15m window, in the order they were first traded.
    pub levels: Vec<Level>,
    /// Counters as known at `as_of_ms`.
    pub counts: Counts,
    /// Bookkeeping of the reader, the only field that later deliveries may change.
    pub reader: Reader,
}

/// One price level of the 15m window. Float sums in trade order, like `_levels` of the Python tracker.
#[derive(Clone, Copy, Serialize)]
pub struct Level {
    low: f64,
    high: f64,
    sell: f64,
    buy: f64,
    unknown: f64,
}

#[derive(Clone, Copy, Default, Serialize)]
pub struct Reader {
    pub not_yet_visible: usize,
    /// Trades that had to wait for an earlier one, and the longest wait.
    pub held_back: u64,
    pub held_back_max_ms: i64,
}

#[derive(Clone, Copy, Default, Serialize)]
pub struct Counts {
    /// Same id and same content again.
    pub duplicates: u64,
    /// Used id range already forgotten: a repeat, a refill and a contradiction look the same.
    pub unchecked: u64,
    /// Delivered, but older than the newest trade: never inserted back in time.
    pub late: u64,
    /// Ids never delivered.
    pub missing_ids: i64,
}

/// Something learned about the stream, counted by a snapshot only from `known_ms` on.
#[derive(Clone, Copy)]
struct Finding {
    counts: Counts,
    hole: Option<Hole>,
}

/// One kept trade with the running totals after it, so any window is a difference of two entries.
struct Entry {
    index: u64,
    trade: Trade,
    seen_ms: i64,
    total: Total,
    day_start: i64,
    day: Cell,
    day_high: f64,
    day_low: f64,
    day_cvd: f64,
    day_unknown: f64,
    level: f64,
}

/// Number of the price level a price is in: `price // tick` exactly as Python computes it for floats.
fn level_of(price: f64, tick: f64) -> f64 {
    let quotient = (price - price % tick) / tick;
    let whole = quotient.floor();
    if quotient - whole > 0.5 { whole + 1.0 } else { whole }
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
    /// The last entry that was dropped as too old: its totals and day values live on.
    carry: Option<Entry>,
    /// Index of the first trade no snapshot has seen yet.
    next_visible: u64,
    taken: u64,
    extremes: [Extremes; 3],
    /// Newest accepted trade.
    last_id: Option<i64>,
    last_time: i64,
    last_seen: i64,
    last_snapshot: i64,
    /// The first accepted trade: when it happened and when it was visible.
    first: Option<(i64, i64)>,
    /// Late trades that were not used, by id, and when they were known.
    dropped: BTreeMap<i64, (Trade, i64)>,
    /// Unused refills that happened after the newest accepted trade, for candles not opened yet: (time, known_ms).
    ahead: Vec<(i64, i64)>,
    /// Findings no snapshot has seen yet, by (known_ms, order of arrival).
    findings: BTreeMap<(i64, u64), Finding>,
    found: u64,
    counts: Counts,
    /// Known holes that can still reach into the 23 minutes, and the newest end of any known hole.
    holes: Vec<Hole>,
    hole_until: i64,
    held_back: (u64, i64),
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
            carry: None,
            next_visible: 0,
            taken: 0,
            extremes: Default::default(),
            last_id: None,
            last_time: i64::MIN,
            last_seen: i64::MIN,
            last_snapshot: i64::MIN,
            first: None,
            dropped: BTreeMap::new(),
            ahead: vec![],
            findings: BTreeMap::new(),
            found: 0,
            counts: Counts::default(),
            holes: vec![],
            hole_until: i64::MIN,
            held_back: (0, 0),
        })
    }

    /// Take one trade in delivery order; returns the candles it closed and the hole it revealed.
    pub fn trade(&mut self, t: &Trade) -> Result<Vec<Row>, String> {
        t.check()?;
        // Visible only once every earlier accepted trade is: a snapshot always sees a prefix of the stream.
        let known_ms = t.time_ms.max(t.available_ms).max(self.last_seen);
        if let Some(known) = self.dropped.get(&t.id).map(|x| &x.0).or_else(|| self.accepted(t.id)) {
            if !known.same(t) {
                return Err(format!("trade {} delivered twice with different content", t.id));
            }
            self.find(known_ms, Counts { duplicates: 1, ..Default::default() }, None);
            return Ok(vec![]);
        }
        let refill = self.last_id.is_some_and(|last| t.id <= last);
        if refill && self.entries.front().is_none_or(|e| t.id < e.trade.id) {
            self.find(known_ms, Counts { unchecked: 1, ..Default::default() }, None);
            return Ok(vec![]);
        }
        if refill || t.time_ms < self.last_time {
            for (candle, (_, seconds)) in self.active.iter_mut().zip(TIMEFRAMES) {
                if let Some(c) = candle.as_mut().filter(|c| (c.open_ms..c.open_ms + seconds * 1000).contains(&t.time_ms)) {
                    c.late_ms = Some(c.late_ms.map_or(known_ms, |ms| ms.min(known_ms)));
                }
            }
            if t.time_ms > self.last_time {
                self.ahead.push((t.time_ms, known_ms));
            }
            let hole = Hole { hole: "late", first_id: t.id, last_id: t.id, from_ms: t.time_ms, until_ms: t.time_ms, known_ms };
            self.find(known_ms, Counts { late: 1, missing_ids: -i64::from(refill), ..Default::default() }, Some(hole));
            self.dropped.insert(t.id, (*t, known_ms));
            return Ok(vec![Row::Hole(hole)]);
        }
        let mut rows = vec![];
        let late: Vec<i64> = self.last_id.map_or(vec![], |last| self.dropped.range(last + 1..t.id).map(|x| x.1.1).collect());
        // A late trade that becomes known after this one is a gap until then.
        let mut missing = self.last_id.map_or(0, |last| t.id - last - 1 - late.len() as i64);
        for until in late.into_iter().filter(|x| *x > known_ms) {
            missing += 1;
            self.find(until, Counts { missing_ids: -1, ..Default::default() }, None);
        }
        if missing > 0 {
            let (last, from_ms) = (self.last_id.expect("a gap has a start"), self.last_time);
            let hole = Hole { hole: "missing", first_id: last + 1, last_id: t.id - 1, from_ms, until_ms: t.time_ms, known_ms };
            self.find(known_ms, Counts { missing_ids: missing, ..Default::default() }, Some(hole));
            self.active.iter_mut().flatten().for_each(|c| c.complete = false);
            rows.push(Row::Hole(hole));
        }
        let second = t.time_ms / 1000;
        for (slot, (name, seconds)) in self.active.iter_mut().zip(TIMEFRAMES) {
            let open_ms = (second - second % seconds) * 1000;
            if slot.as_ref().is_some_and(|c| c.open_ms != open_ms) {
                rows.extend(slot.take().map(|c| {
                    let complete = c.complete && c.late_ms.is_none_or(|ms| ms > known_ms);
                    Row::Candle(Candle { known_ms, complete, ..c })
                }));
            }
            let candle = slot.get_or_insert_with(|| Candle {
                timeframe: name, open_ms, open: t.price_f, high: t.price_f, low: t.price_f, close: t.price_f,
                volume: 0.0, volume_units: 0, trade_count: 0,
                // The first bucket may have started before the engine; a gap just before this trade may reach into it.
                complete: self.first.is_some() && missing == 0,
                known_ms, footprint: BTreeMap::new(),
                late_ms: self.ahead.iter().filter(|x| (open_ms..open_ms + seconds * 1000).contains(&x.0)).map(|x| x.1).min(),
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
        self.ahead.retain(|x| x.0 > t.time_ms);
        self.keep(t, known_ms)?;
        self.first.get_or_insert((t.time_ms, known_ms));
        (self.last_id, self.last_time, self.last_seen) = (Some(t.id), t.time_ms, known_ms);
        Ok(rows)
    }

    /// True when `trade` would leave this one out although it was never delivered before: it comes after newer ones. Also
    /// true for a repeat older than the kept trades, because nobody can tell the two apart.
    pub fn misses(&self, id: i64) -> bool {
        self.last_id.is_some_and(|last| id < last) && self.accepted(id).is_none() && !self.dropped.contains_key(&id)
    }

    /// The accepted trade with this id, as long as it is kept.
    fn accepted(&self, id: i64) -> Option<&Trade> {
        self.entries.binary_search_by_key(&id, |e| e.trade.id).ok().map(|i| &self.entries[i].trade)
    }

    fn find(&mut self, known_ms: i64, counts: Counts, hole: Option<Hole>) {
        self.findings.insert((known_ms, self.found), Finding { counts, hole });
        self.found += 1;
    }

    fn keep(&mut self, t: &Trade, seen_ms: i64) -> Result<(), String> {
        let day_start = t.time_ms - t.time_ms % DAY_MS;
        let previous = self.entries.back().or(self.carry.as_ref());
        let mut total = previous.map_or(Total::default(), |e| e.total);
        let same_day = previous.filter(|e| e.day_start == day_start);
        let mut day = same_day.map_or(Cell::default(), |e| e.day);
        let day_high = same_day.map_or(t.price_f, |e| e.day_high.max(t.price_f));
        let day_low = same_day.map_or(t.price_f, |e| e.day_low.min(t.price_f));
        let (mut day_cvd, mut day_unknown) = same_day.map_or((0.0, 0.0), |e| (e.day_cvd, e.day_unknown));
        match t.side {
            Side::Buy => day_cvd += t.qty_f,
            Side::Sell => day_cvd -= t.qty_f,
            Side::Unknown => day_unknown += t.qty_f,
        }
        total.add(t.side, t.qty);
        day.add(t.side, t.qty)?;
        let waited = seen_ms - t.time_ms.max(t.available_ms);
        self.held_back = (self.held_back.0 + u64::from(waited > 0), self.held_back.1.max(waited));
        self.entries.push_back(Entry {
            index: self.taken, trade: *t, seen_ms, total, day_start, day, day_high, day_low, day_cvd, day_unknown,
            level: level_of(t.price_f, self.level as f64 / SCALE as f64),
        });
        self.taken += 1;
        Ok(())
    }

    /// Forget what no window needs any more and take over the findings known by `now_ms`.
    fn advance(&mut self, now_ms: i64) {
        let limit = now_ms - KEEP_MS;
        while self.entries.front().is_some_and(|e| e.trade.time_ms < limit && e.seen_ms <= now_ms) {
            self.carry = self.entries.pop_front();
        }
        // Same span of ids as the kept trades, so a repeat is recognised in both or in none.
        let oldest = self.entries.front().map(|e| e.trade.id).or(self.last_id);
        self.dropped.retain(|id, _| oldest.is_none_or(|o| *id > o));
        while let Some(entry) = self.findings.first_entry().filter(|e| e.key().0 <= now_ms) {
            let Finding { counts, hole } = entry.remove();
            self.counts.duplicates += counts.duplicates;
            self.counts.unchecked += counts.unchecked;
            self.counts.late += counts.late;
            self.counts.missing_ids += counts.missing_ids;
            if let Some(hole) = hole {
                self.hole_until = self.hole_until.max(hole.until_ms);
                self.holes.push(hole);
            }
        }
        self.holes.retain(|h| h.until_ms >= limit);
    }

    /// State as it could be known at `now_ms`. Work grows with the new and expired trades, not with the window.
    pub fn snapshot(&mut self, now_ms: i64) -> Result<Snapshot, String> {
        if !(0..=LAST_MS).contains(&now_ms) {
            return Err("time out of range".into());
        }
        if now_ms < self.last_snapshot {
            return Err("snapshot time went backwards".into());
        }
        self.last_snapshot = now_ms;
        self.advance(now_ms);
        let end = self.entries.partition_point(|e| e.seen_ms <= now_ms);
        let first = self.entries.front().map_or(self.taken, |e| e.index);
        for e in self.entries.range((self.next_visible.max(first) - first) as usize..end) {
            self.extremes.iter_mut().for_each(|x| x.push(e.trade.time_ms, e.trade.price_f));
            self.next_visible = e.index + 1;
        }
        let entries = &self.entries;
        let base = self.carry.as_ref().map_or(Total::default(), |e| e.total);
        let after = |count: usize| if count == 0 { base } else { entries[count - 1].total };
        // How many visible trades happened before `start_ms`.
        let before = |start_ms: i64| entries.partition_point(|e| e.trade.time_ms < start_ms).min(end);
        let first_time = self.first.filter(|f| f.1 <= now_ms).map(|f| f.0);
        let hole_until = self.hole_until;
        let whole_since = |start_ms: i64| first_time.is_some_and(|f| f < start_ms) && hole_until < start_ms;
        let scale = i128::from(SCALE);
        let mut windows = BTreeMap::new();
        for ((name, seconds), extremes) in WINDOWS.into_iter().zip(&mut self.extremes) {
            let start_ms = now_ms - seconds * 1000;
            extremes.expire(start_ms);
            let position = before(start_ms);
            let sums = after(end).minus(after(position));
            let known = sums.buy + sums.sell;
            windows.insert(name, Window {
                complete: whole_since(start_ms),
                trades: end - position,
                volume: ratio(sums.volume(), scale)?,
                delta: ratio(sums.buy - sums.sell, scale)?,
                buy_share: if known > 0 { Some(ratio(sums.buy, known)?) } else { None },
                unknown_volume: ratio(sums.unknown, scale)?,
                unknown_trades: sums.unknown_trades,
                known_text: text(known),
                unknown_text: text(sums.unknown),
                high: extremes.high.front().map(|x| x.1),
                low: extremes.low.front().map(|x| x.1),
            });
        }
        let mut minutes = vec![];
        for minute in 0..MINUTES {
            let start_ms = now_ms - (MINUTES - minute) * 60_000;
            let end_ms = start_ms + 60_000;
            let sums = after(before(end_ms)).minus(after(before(start_ms)));
            minutes.push(Minute {
                volume: ratio(sums.volume(), scale)?,
                delta: ratio(sums.buy - sums.sell, scale)?,
                complete: first_time.is_some_and(|f| f < start_ms)
                    && !self.holes.iter().any(|h| h.from_ms < end_ms && h.until_ms >= start_ms),
            });
        }
        // Python adds these floats in trade order from the start of the window, so they are the one thing summed anew.
        let (mut slots, mut levels) = (HashMap::new(), Vec::<Level>::new());
        let mut current = (f64::NAN, 0); // neighbours mostly trade at the same level
        for e in entries.range(before(now_ms - 900_000)..end) {
            let t = &e.trade;
            if e.level != current.0 {
                current = (e.level, *slots.entry(e.level.to_bits()).or_insert_with(|| {
                    levels.push(Level { low: t.price_f, high: t.price_f, sell: 0.0, buy: 0.0, unknown: 0.0 });
                    levels.len() - 1
                }));
            }
            let level = &mut levels[current.1];
            level.low = level.low.min(t.price_f);
            level.high = level.high.max(t.price_f);
            match t.side {
                Side::Buy => level.buy += t.qty_f,
                Side::Sell => level.sell += t.qty_f,
                Side::Unknown => level.unknown += t.qty_f,
            }
        }
        let last = end.checked_sub(1).map(|i| &entries[i]);
        // After 30 quiet minutes there is no price any more, but the day and the position in the stream stay.
        let state = last.or(self.carry.as_ref());
        let status = match state {
            None => "UNBEKANNT",
            Some(e) if now_ms - e.trade.time_ms > DELAYED_MS => "VERZUG",
            Some(_) if !whole_since(now_ms - MINUTES * 60_000) => "LÜCKE",
            Some(_) => "OK",
        };
        let today = now_ms - now_ms % DAY_MS;
        Ok(Snapshot {
            schema: "engine-state/3", as_of_ms: now_ms, status,
            computed_through: state.map(|e| e.trade.id),
            price: last.map(|e| e.trade.price_f), last_trade_ms: last.map(|e| e.trade.time_ms),
            windows, minutes,
            day: state.filter(|e| e.day_start == today).map(|e| Day {
                start_ms: e.day_start, cvd_units: e.day.buy - e.day.sell, unknown_units: e.day.unknown,
                cvd: e.day_cvd, unknown_volume: e.day_unknown,
                high: e.day_high, low: e.day_low, complete: whole_since(e.day_start),
            }),
            levels, counts: self.counts,
            reader: Reader {
                not_yet_visible: entries.len() - end, held_back: self.held_back.0, held_back_max_ms: self.held_back.1,
            },
        })
    }
}
