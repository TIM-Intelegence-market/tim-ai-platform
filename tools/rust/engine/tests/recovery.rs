//! Crashes, lost confirmations, an unreachable store or source and a full queue, all simulated and reproducible by seed.
use std::cell::RefCell;
use std::collections::{BTreeMap, BTreeSet};
use std::rc::Rc;
use tim_engine::core::{Engine, Side, Snapshot, Trade, SCALE};
use tim_engine::pipeline::{Pipeline, Progress, Source, Store, StoreError};

const START: i64 = 1_714_607_100_000; // 01.05.2024 23:45 UTC: the run crosses midnight
const LEVEL: i64 = 5 * SCALE;
const CAPACITY: usize = 300;

struct Rng(u64);

impl Rng {
    fn next(&mut self, below: u64) -> u64 {
        self.0 = self.0.wrapping_mul(6_364_136_223_846_793_005).wrapping_add(1_442_695_040_888_963_407);
        (self.0 >> 33) % below
    }
    fn chance(&mut self, permille: u64) -> bool {
        self.next(1000) < permille
    }
}

/// Everything outside the process: the exchange's history, the database, and the faults to come.
struct World {
    history: Vec<Trade>,
    /// How many trades of the history have happened.
    happened: usize,
    now: i64,
    rows: BTreeMap<i64, Trade>,
    /// Ids the running process knows to be stored, and those of the last commit that was answered.
    confirmed: BTreeSet<i64>,
    answered: Vec<i64>,
    rng: Rng,
    store_down: bool,
    source_down: bool,
    faults: bool,
    crash: bool,
    /// The next commit happens, but its answer is lost.
    lose_answer: bool,
    /// How many of the newest trades the exchange's REST side does not show yet.
    behind: usize,
    /// The store will never take a commit or tell its progress, for this reason.
    refuse: Option<String>,
    /// The store will never hand out its trades, for this reason.
    unreadable: Option<String>,
    /// The store's progress begins here although it holds older trades.
    anchor: Option<i64>,
    /// The store takes commits, but for now it does not tell its progress, or does not hand out its trades.
    progress_down: bool,
    load_down: bool,
    /// The store goes down when it is given this trade.
    down_at: Option<i64>,
    /// What the exchange was asked for and answered: the first id and how many trades. And the ids of every commit the
    /// store took, in order: a trade it was given twice stands there twice.
    asked: Vec<(i64, usize)>,
    taken: Vec<i64>,
    seen: BTreeMap<&'static str, u32>,
}

impl World {
    fn note(&mut self, what: &'static str) {
        *self.seen.entry(what).or_default() += 1;
    }
    fn gaps(&self) -> Vec<(i64, i64)> {
        let ids: Vec<i64> = self.rows.keys().copied().collect();
        ids.windows(2).filter(|w| w[1] > w[0] + 1).map(|w| (w[0] + 1, w[1] - 1)).collect()
    }
}

#[derive(Clone)]
struct Db(Rc<RefCell<World>>);

#[derive(Clone)]
struct Exchange(Rc<RefCell<World>>);

impl Store for Db {
    fn commit(&mut self, batch: &[Trade]) -> Result<(), StoreError> {
        let w = &mut *self.0.borrow_mut();
        assert!((1..=200).contains(&batch.len()), "a commit of {} trades", batch.len());
        if let Some(why) = &w.refuse {
            return Err(StoreError::Broken(why.clone()));
        }
        w.store_down |= batch.iter().any(|t| Some(t.id) == w.down_at);
        let fault = if w.faults { w.rng.next(100) } else { 99 };
        if w.store_down || fault < 4 {
            w.crash |= fault < 2;
            w.note(if fault < 2 { "crash before commit" } else { "commit refused" });
            return Err(StoreError::Unavailable);
        }
        for t in batch {
            if w.rows.get(&t.id).is_some_and(|r| (r.price, r.qty, r.time_ms, r.side) != (t.price, t.qty, t.time_ms, t.side)) {
                return Err(StoreError::Conflict(t.id));
            }
        }
        for t in batch {
            w.rows.entry(t.id).or_insert(*t);
        }
        w.taken.extend(batch.iter().map(|t| t.id));
        if fault < 8 {
            w.crash |= fault < 6;
            w.note(if fault < 6 { "crash after commit" } else { "confirmation lost" });
            return Err(StoreError::Unavailable);
        }
        if std::mem::take(&mut w.lose_answer) {
            return Err(StoreError::Unavailable);
        }
        w.answered = batch.iter().map(|t| t.id).collect();
        Ok(())
    }
    fn progress(&self) -> Result<Progress, StoreError> {
        let w = &mut *self.0.borrow_mut();
        if let Some(why) = &w.refuse {
            return Err(StoreError::Broken(why.clone()));
        }
        if w.store_down || w.progress_down {
            return Err(StoreError::Unavailable);
        }
        if w.faults && w.rng.chance(20) {
            w.note("progress unanswered");
            return Err(StoreError::Unavailable);
        }
        let first_id = w.anchor.or(w.rows.keys().next().copied());
        Ok(Progress { first_id, last_id: w.rows.keys().last().copied(), gaps: w.gaps().into_iter().filter(|g| Some(g.0) > first_id).collect() })
    }
    fn load(&self, since_ms: i64) -> Result<Vec<Trade>, StoreError> {
        let w = &mut *self.0.borrow_mut();
        if let Some(why) = &w.unreadable {
            return Err(StoreError::Broken(why.clone()));
        }
        if w.store_down || w.load_down {
            return Err(StoreError::Unavailable);
        }
        w.confirmed = w.rows.keys().copied().collect(); // whoever reads the store knows what is in it
        let rows: Vec<Trade> = w.rows.values().copied().collect();
        let first = rows.iter().position(|t| t.time_ms >= since_ms).unwrap_or(rows.len());
        Ok(rows[first.saturating_sub(1)..].to_vec())
    }
}

impl Source for Exchange {
    fn fetch(&mut self, first: i64, limit: usize) -> Result<Vec<Trade>, String> {
        let w = &mut *self.0.borrow_mut();
        if w.source_down || (w.faults && w.rng.chance(100)) {
            w.note("source unanswered");
            return Err("no answer".into());
        }
        assert!(limit > 0, "asked for nothing");
        w.asked.push((first, limit));
        let now = w.now;
        Ok(w.history[..w.happened - w.behind.min(w.happened)].iter().filter(|t| t.id >= first).take(limit).map(|t| Trade { available_ms: now, ..*t }).collect())
    }
}

fn history(rng: &mut Rng, count: usize) -> Vec<Trade> {
    let (mut time_ms, mut price) = (START, 60_000 * SCALE);
    (0..count as i64).map(|i| {
        time_ms += rng.next(2500) as i64;
        price += (rng.next(2001) as i64 - 1000) * SCALE / 100;
        let qty = (1 + rng.next(900_000) as i64) * 1000;
        let side = [Side::Buy, Side::Sell, Side::Unknown][rng.next(3) as usize];
        Trade { id: 1000 + i, time_ms, available_ms: time_ms, price, qty, price_f: price as f64 / 1e8, qty_f: qty as f64 / 1e8, side }
    }).collect()
}

/// The state without the counters of harmless repeats and the bookkeeping of the reader (refills arrive later).
fn plain(state: impl serde::Serialize) -> serde_json::Value {
    let mut value = serde_json::to_value(state).unwrap();
    value.as_object_mut().unwrap().remove("reader");
    let counts = value["counts"].as_object_mut().unwrap();
    counts.remove("duplicates");
    counts.remove("unchecked");
    value
}

/// Volume, delta and unknown volume of some trades, in 1e-8 units.
fn sums(trades: &[&Trade]) -> [i64; 3] {
    let of = |side: Side| trades.iter().filter(|t| t.side == side).map(|t| t.qty).sum::<i64>();
    let (buy, sell, unknown) = (of(Side::Buy), of(Side::Sell), of(Side::Unknown));
    [buy + sell + unknown, buy - sell, unknown]
}

fn extremes(trades: &[&Trade]) -> (Option<f64>, Option<f64>) {
    let prices = || trades.iter().map(|t| t.price);
    (prices().max().map(|p| p as f64 / 1e8), prices().min().map(|p| p as f64 / 1e8))
}

/// Windows and minutes counted anew from a plain list of trades, without the engine.
fn assert_recent(got: &serde_json::Value, trades: &[&Trade], now: i64) {
    let float = |units: i64| units as f64 / 1e8;
    let between = |from: i64, until: i64| -> Vec<&Trade> { trades.iter().filter(|t| from <= t.time_ms && t.time_ms < until).copied().collect() };
    for (name, seconds) in [("1m", 60), ("5m", 300), ("15m", 900)] {
        let (inside, window) = (between(now - seconds * 1000, now + 1), &got["windows"][name]);
        let [volume, delta, unknown] = sums(&inside);
        assert_eq!(window["trades"], inside.len(), "{name}");
        assert_eq!([&window["volume"], &window["delta"], &window["unknown_volume"]], [float(volume), float(delta), float(unknown)], "{name}");
        let (high, low) = extremes(&inside);
        assert_eq!((window["high"].as_f64(), window["low"].as_f64()), (high, low), "{name}");
    }
    for (i, minute) in got["minutes"].as_array().unwrap().iter().enumerate() {
        let start = now - (23 - i as i64) * 60_000;
        let [volume, delta, _] = sums(&between(start, start + 60_000));
        assert_eq!([&minute["volume"], &minute["delta"]], [float(volume), float(delta)], "minute {i}");
    }
}

/// The same for the whole snapshot, with the UTC day.
fn assert_counted(snapshot: &Snapshot, trades: &[&Trade], now: i64) {
    let got = serde_json::to_value(snapshot).unwrap();
    assert_recent(&got, trades, now);
    let today: Vec<&Trade> = trades.iter().filter(|t| t.time_ms >= now - now % 86_400_000).copied().collect();
    assert_eq!(got["day"].is_null(), today.is_empty());
    if !today.is_empty() {
        let ([_, delta, unknown], (high, low)) = (sums(&today), extremes(&today));
        assert_eq!((&got["day"]["cvd_units"], &got["day"]["unknown_units"]), (&delta.into(), &unknown.into()));
        assert_eq!((got["day"]["high"].as_f64(), got["day"]["low"].as_f64()), (high, low));
    }
}

fn check(p: &mut Pipeline<Db, Exchange>, world: &Rc<RefCell<World>>) {
    let now = world.borrow().now;
    let state = p.state(now).unwrap();
    if state.overloaded {
        world.borrow_mut().note("overloaded");
    }
    if state.live.counts.late > 0 || state.durable.counts.late > 0 {
        world.borrow_mut().note("refill after newer trades");
    }
    let w = world.borrow();
    assert!(state.queued <= CAPACITY);
    // The durable state is exactly the confirmed trades; what it lacks of them is still listed as a gap.
    let open = |id: &i64| state.open_gaps.iter().any(|g| g.0 <= *id && *id <= g.1);
    let inside: Vec<&Trade> = w.confirmed.iter().filter(|id| !open(id)).map(|id| &w.rows[id]).collect();
    assert_counted(&state.durable, &inside, now);
    assert_eq!(state.durable.computed_through, w.confirmed.last().copied());
    // Nothing is missing up to `durable_through`, and what is missing after it is listed.
    if let Some(through) = state.durable_through {
        let (first, last) = (*w.confirmed.first().unwrap(), *w.confirmed.last().unwrap());
        assert!((first..=through).all(|id| w.rows.contains_key(&id)));
        assert!((first..last).filter(|id| !w.rows.contains_key(id)).all(|id| open(&id)));
    }
    // Without an announced repair the live state is exactly the confirmed and the waiting trades.
    if !state.repair_pending {
        let mut all: BTreeMap<i64, &Trade> = p.waiting().map(|t| (t.id, t)).collect();
        all.extend(w.confirmed.iter().map(|id| (*id, &w.rows[id])));
        assert_counted(&state.live, &all.into_values().collect::<Vec<_>>(), now);
    }
    // Neither state is OK while trades of its last 23 minutes are missing or counted twice.
    for snapshot in [&state.live, &state.durable] {
        if snapshot.status == "OK" {
            let through = snapshot.computed_through.unwrap();
            let all: Vec<&Trade> = w.history.iter().filter(|t| t.id <= through).collect();
            assert_recent(&serde_json::to_value(snapshot).unwrap(), &all, now);
        }
    }
}

fn world(seed: u64, count: usize) -> Rc<RefCell<World>> {
    Rc::new(RefCell::new(World {
        history: history(&mut Rng(seed), count), happened: 0, now: START, rows: BTreeMap::new(), confirmed: BTreeSet::new(),
        answered: vec![], rng: Rng(seed ^ 0x5eed), store_down: false, source_down: false, faults: true, crash: false, lose_answer: false, behind: 0, refuse: None, unreadable: None, anchor: None,
        progress_down: false, load_down: false, down_at: None, asked: vec![], taken: vec![], seen: BTreeMap::new(),
    }))
}

fn start(world: &Rc<RefCell<World>>) -> Result<Pipeline<Db, Exchange>, String> {
    let now = world.borrow().now;
    Pipeline::start(Db(world.clone()), Exchange(world.clone()), LEVEL, CAPACITY, now)
}

fn flush(p: &mut Pipeline<Db, Exchange>, world: &Rc<RefCell<World>>) {
    world.borrow_mut().answered.clear();
    if p.flush().unwrap() {
        let w = &mut *world.borrow_mut();
        w.confirmed.extend(&w.answered);
    }
}

/// Runs one market through all faults; returns how often each one happened.
fn run(seed: u64) -> BTreeMap<&'static str, u32> {
    let mut rng = Rng(!seed);
    let world = world(seed, 3000);
    let history = world.borrow().history.clone();
    (world.borrow_mut().happened, world.borrow_mut().now) = (1, history[0].time_ms);
    if seed.is_multiple_of(2) {
        world.borrow_mut().rows.insert(history[0].id, history[0]); // the others start with an empty store
    }
    let mut promised: BTreeSet<i64> = BTreeSet::new(); // accepted by the running process
    let mut delayed: Vec<(usize, Trade)> = vec![]; // still under way, and when they arrive
    let mut process = start(&world).ok();
    let (mut back, mut store_until) = (0, 0); // when the crashed process and the store return
    for (i, t) in history.iter().enumerate() {
        {
            let w = &mut *world.borrow_mut();
            (w.happened, w.now) = (i + 1, t.time_ms);
            if i >= store_until {
                w.store_down = rng.chance(2);
                if w.store_down {
                    w.note("store down");
                    store_until = i + 50 + rng.next(500) as usize;
                }
            }
        }
        if process.is_none() && i >= back {
            process = start(&world).ok(); // tries again with the next trade when the store does not answer
        }
        let Some(p) = process.as_mut() else { continue };
        let (arrived, waiting) = delayed.into_iter().partition(|x| x.0 <= i);
        delayed = waiting;
        for (_, late) in arrived {
            p.receive(&Trade { available_ms: t.time_ms, ..late }).unwrap();
            promised.extend(p.waiting().last().map(|x| x.id));
        }
        if rng.chance(20) {
            world.borrow_mut().note("trade delayed");
            let longest = if rng.chance(500) { 5 } else { 1200 };
            delayed.push((i + 1 + rng.next(longest) as usize, *t));
        } else if rng.chance(990) {
            p.receive(t).unwrap();
            promised.extend(p.waiting().last().map(|x| x.id));
        } else {
            world.borrow_mut().note("trade not delivered");
        }
        if rng.chance(100) {
            flush(p, &world);
        }
        if rng.chance(10) {
            p.heal(t.time_ms).unwrap();
            p.join(t.time_ms).unwrap(); // as the service does after every repair
        }
        if std::mem::take(&mut world.borrow_mut().crash) || rng.chance(1) {
            world.borrow_mut().note("crash");
            process = None;
            promised.clear(); // what was not stored yet is gone; before the first stored trade nobody fetches it again
            back = i + rng.next(400) as usize;
        } else if rng.chance(100) {
            check(p, &world);
        }
    }
    // Everything answers again: whatever happened, nothing is lost or counted twice.
    let now = {
        let w = &mut *world.borrow_mut();
        (w.faults, w.store_down) = (false, false);
        w.now += 1000;
        w.now
    };
    let mut p = process.map_or_else(|| start(&world), Ok).unwrap();
    p.receive(history.last().unwrap()).unwrap();
    for _ in 0..40 {
        flush(&mut p, &world);
        p.heal(now).unwrap();
        p.join(now).unwrap();
    }
    check(&mut p, &world);
    let state = p.state(now).unwrap();
    // The first stored trade is the anchor: what happened before it is not claimed.
    let anchor = *world.borrow().rows.keys().next().unwrap();
    assert!(promised.iter().all(|id| world.borrow().rows.contains_key(id)));
    let claimed: Vec<&Trade> = history.iter().filter(|t| t.id >= anchor).collect();
    assert_counted(&state.live, &claimed, now);
    assert_counted(&state.durable, &claimed, now);
    let mut reference = Engine::new(LEVEL).unwrap();
    claimed.iter().for_each(|t| drop(reference.trade(t).unwrap()));
    let want = plain(reference.snapshot(now).unwrap());
    assert_eq!(plain(&state.live), want);
    assert_eq!(plain(&state.durable), want);
    assert_eq!((state.durable_through, state.open_gaps.len(), state.queued, state.overloaded), (Some(3999), 0, 0, false));
    assert!(world.borrow().rows.keys().copied().eq(anchor..4000));
    let seen = world.borrow().seen.clone();
    seen
}

#[test]
fn two_hundred_markets_survive_every_fault() {
    let mut seen: BTreeMap<&str, u32> = BTreeMap::new();
    for seed in 0..200 {
        let one = std::panic::catch_unwind(|| run(seed)).unwrap_or_else(|_| panic!("seed {seed}"));
        one.into_iter().for_each(|(what, n)| *seen.entry(what).or_default() += n);
    }
    println!("{seen:#?}");
    for what in ["crash before commit", "crash after commit", "confirmation lost", "commit refused", "progress unanswered",
        "source unanswered", "store down", "trade not delivered", "trade delayed",
        "refill after newer trades", "overloaded", "crash"] {
        assert!(seen.get(what).is_some_and(|n| *n >= 100), "{what} is hardly tested: {:?}", seen.get(what));
    }
}

#[test]
fn a_later_commit_never_hides_a_gap() {
    let world = world(1, 4);
    world.borrow_mut().faults = false;
    let mut p = start(&world).unwrap();
    let trades = world.borrow().history.clone();
    (world.borrow_mut().happened, world.borrow_mut().now) = (4, trades[3].time_ms);
    world.borrow_mut().source_down = true;
    for i in [0, 2, 3] {
        p.receive(&trades[i]).unwrap(); // id 1001 is missing
    }
    assert_eq!(p.state(world.borrow().now).unwrap().durable.computed_through, None); // nothing is stored yet
    flush(&mut p, &world);
    let state = p.state(world.borrow().now).unwrap();
    assert_eq!((state.durable_through, state.open_gaps), (Some(1000), vec![(1001, 1001)]));
    assert_eq!((state.durable.computed_through, state.durable.counts.missing_ids), (Some(1003), 1));
    world.borrow_mut().source_down = false;
    let now = world.borrow().now;
    p.heal(now).unwrap();
    let state = p.state(now).unwrap();
    assert_eq!((state.durable_through, state.open_gaps, state.durable.counts.missing_ids), (Some(1003), vec![], 0));
}

/// Another writer stored trades this process never saw. The store is complete, both states are not. (Review of the store, round 2)
#[test]
fn what_another_writer_stored_reaches_both_states() {
    let world = world(5, 4);
    (world.borrow_mut().faults, world.borrow_mut().source_down) = (false, true);
    let trades = world.borrow().history.clone();
    let now = trades[3].time_ms + 1000;
    (world.borrow_mut().happened, world.borrow_mut().now) = (4, now);
    let mut p = start(&world).unwrap();
    p.receive(&trades[0]).unwrap();
    flush(&mut p, &world);
    for t in &trades[1..3] {
        world.borrow_mut().rows.insert(t.id, *t);
    }
    p.receive(&trades[3]).unwrap();
    flush(&mut p, &world);
    // Until the rebuild the durable state lacks the two, and nothing may claim otherwise.
    let state = p.state(now).unwrap();
    assert!(state.repair_pending);
    assert_eq!((state.durable_through, state.open_gaps, state.durable.counts.missing_ids), (Some(1000), vec![(1001, 1002)], 2));
    p.heal(now).unwrap();
    let state = p.state(now).unwrap();
    assert!(!state.repair_pending);
    assert_eq!((state.live.counts.missing_ids, state.durable.counts.missing_ids, state.durable_through), (0, 0, Some(1003)));
    assert_eq!(state.open_gaps, vec![]); // the store tells them as stored, and its word counts from its first trade on
}

/// The stream showed trades that were left out because the queue was full, more of them than are kept for the moment
/// the stream takes over. Until they are fetched the overload is not over, even while the exchange's history does not
/// show them yet. (Review of the store, round 3)
#[test]
fn a_trade_seen_while_overloaded_is_still_owed() {
    let world = world(6, 1700);
    world.borrow_mut().faults = false;
    let trades = world.borrow().history.clone();
    let now = trades[1699].time_ms + 1000;
    (world.borrow_mut().happened, world.borrow_mut().now) = (1700, now);
    let mut p = start(&world).unwrap();
    world.borrow_mut().store_down = true;
    for t in &trades {
        p.receive(t).unwrap(); // room for 300 only, and the newest 1000 of the others are kept
    }
    assert!(p.state(now).unwrap().overloaded);
    (world.borrow_mut().store_down, world.borrow_mut().behind) = (false, 1050);
    for _ in 0..5 {
        flush(&mut p, &world);
    }
    let state = p.state(now).unwrap();
    assert_eq!((state.queued, state.overloaded, state.durable_through), (0, true, Some(1649)));
    assert!(!p.refresh().unwrap()); // the exchange has answered, but what the stream showed is owed
    assert!(p.state(now).unwrap().overloaded);
    world.borrow_mut().behind = 0;
    for _ in 0..12 {
        flush(&mut p, &world);
    }
    let state = p.state(now).unwrap();
    assert_eq!((state.queued, state.overloaded, state.durable_through), (0, false, Some(2699)));
    assert!(world.borrow().rows.keys().copied().eq(1000..2700));
}

/// Whether a trade of the stream went into the live state is told by `receive` itself. The queue also grows when only the
/// trade before it was fetched into the last free place. (Review of the store, round 4)
#[test]
fn a_trade_left_out_at_the_last_free_place_is_told_as_such() {
    let world = world(11, 301);
    world.borrow_mut().faults = false;
    let trades = world.borrow().history.clone();
    let now = trades[300].time_ms;
    (world.borrow_mut().happened, world.borrow_mut().now) = (301, now);
    let mut p = start(&world).unwrap();
    world.borrow_mut().store_down = true;
    for t in &trades[..299] {
        assert!(p.receive(t).unwrap());
    }
    assert!(!p.receive(&trades[300]).unwrap()); // 1299 is fetched into the last place, 1300 has to wait
    assert_eq!((p.waiting().count(), p.state(now).unwrap().overloaded), (300, true));
}

/// The store was away and the queue full. Afterwards the exchange's history stays a few trades behind its stream for good,
/// and the stream goes on. The fetched trades still reach the ones the stream brought meanwhile, and the stream takes over
/// again: otherwise every new trade would be left out and fetched late for as long as that lasts. (Review of the store, round 4)
#[test]
fn the_stream_takes_over_again_while_the_exchange_lags() {
    let world = world(9, 2000);
    world.borrow_mut().faults = false;
    let trades = world.borrow().history.clone();
    let happen = |i: usize| {
        let w = &mut *world.borrow_mut();
        (w.happened, w.now) = (i + 1, w.history[i].time_ms);
    };
    let mut p = start(&world).unwrap();
    world.borrow_mut().store_down = true;
    for (i, t) in trades[..1500].iter().enumerate() {
        happen(i);
        p.receive(t).unwrap(); // room for 300 only
    }
    assert!(p.state(trades[1499].time_ms).unwrap().overloaded);
    (world.borrow_mut().store_down, world.borrow_mut().behind) = (false, 5);
    let mut direct = 0;
    for (i, t) in trades.iter().enumerate().skip(1500) {
        happen(i);
        direct += usize::from(p.receive(t).unwrap());
        flush(&mut p, &world);
    }
    assert_eq!(direct, 493); // after seven bundles the stream is back, and every later trade goes in as it comes
    let now = trades[1999].time_ms;
    let state = p.state(now).unwrap();
    assert_eq!((state.overloaded, state.queued, state.durable_through, state.repair_pending), (false, 0, Some(2999), false));
    assert!(world.borrow().rows.keys().copied().eq(1000..3000));
    let all: Vec<&Trade> = trades.iter().collect();
    assert_counted(&state.durable, &all, now);
}

/// The last question fetched everything the stream had shown. Then the overload is over, whatever fails afterwards.
/// (Review of the store, round 4)
#[test]
fn what_the_last_question_fetched_ends_the_overload() {
    let world = world(10, 320);
    world.borrow_mut().faults = false;
    let trades = world.borrow().history.clone();
    let now = trades[319].time_ms;
    (world.borrow_mut().happened, world.borrow_mut().now) = (320, now);
    let mut p = start(&world).unwrap();
    world.borrow_mut().store_down = true;
    for t in &trades {
        p.receive(t).unwrap(); // room for 300 only
    }
    (world.borrow_mut().store_down, world.borrow_mut().source_down) = (false, true);
    flush(&mut p, &world);
    assert!(p.state(now).unwrap().overloaded);
    world.borrow_mut().source_down = false;
    assert!(p.refresh().unwrap());
    let state = p.state(now).unwrap();
    assert_eq!((state.overloaded, state.queued), (false, 120));
}

/// A trade from a moment our clock has not reached yet is stored at once, but neither state shows it before that moment.
/// Until then `durable_through` does not name it either. (Review of the store, round 4)
#[test]
fn durable_through_never_runs_ahead_of_the_durable_state() {
    let world = world(12, 2);
    world.borrow_mut().faults = false;
    let now = world.borrow().history[1].time_ms;
    let trades: Vec<Trade> = world.borrow().history.iter().zip([-1000, 300]).map(|(t, ms)| Trade { time_ms: now + ms, available_ms: now, ..*t }).collect();
    {
        let w = &mut *world.borrow_mut();
        (w.history, w.happened, w.now) = (trades.clone(), 2, now);
    }
    let mut p = start(&world).unwrap();
    for t in &trades {
        p.receive(t).unwrap();
    }
    flush(&mut p, &world);
    let state = p.state(now + 10).unwrap();
    assert_eq!((state.queued, state.durable.computed_through, state.durable_through), (0, Some(1000), Some(1000)));
    let state = p.state(now + 300).unwrap();
    assert_eq!((state.durable.computed_through, state.durable_through), (Some(1001), Some(1001)));
}

/// Another writer stored trades before our first one. Both states get them as well. (Review of the store, round 4)
#[test]
fn what_another_writer_stored_before_our_first_trade_reaches_both_states() {
    let world = world(13, 3);
    (world.borrow_mut().faults, world.borrow_mut().source_down) = (false, true);
    let trades = world.borrow().history.clone();
    let now = trades[2].time_ms + 1000;
    (world.borrow_mut().happened, world.borrow_mut().now) = (3, now);
    let mut p = start(&world).unwrap();
    for t in &trades[..2] {
        world.borrow_mut().rows.insert(t.id, *t);
    }
    p.receive(&trades[2]).unwrap();
    flush(&mut p, &world);
    assert!(p.state(now).unwrap().repair_pending);
    p.heal(now).unwrap();
    let state = p.state(now).unwrap();
    let all: Vec<&Trade> = trades.iter().collect();
    assert_counted(&state.live, &all, now);
    assert_counted(&state.durable, &all, now);
    assert_eq!((state.repair_pending, state.durable_through), (false, Some(1002)));
}

/// A store that reaches back further than its progress tells. A repeat of one of those old trades opens no gap between
/// it and the anchor: about trades before the anchor only the store knows. (Review of the store, round 4)
#[test]
fn an_old_repeat_opens_no_gap_before_the_anchor() {
    let world = world(14, 10);
    world.borrow_mut().faults = false;
    let trades = world.borrow().history.clone();
    let now = trades[9].time_ms + 1000;
    {
        let w = &mut *world.borrow_mut();
        (w.happened, w.now, w.anchor) = (10, now, Some(1005));
        w.rows = trades.iter().map(|t| (t.id, *t)).collect();
    }
    let mut p = start(&world).unwrap();
    p.receive(&trades[0]).unwrap();
    flush(&mut p, &world);
    assert_eq!(p.state(now).unwrap().open_gaps, vec![(1000, 1000)]); // only what a state may lack, not 1001 to 1004
    p.heal(now).unwrap();
    let state = p.state(now).unwrap();
    assert_eq!((state.open_gaps.len(), state.repair_pending, state.durable_through), (0, false, Some(1009)));
    // The store has confirmed it, so the repair did not ask the exchange for it. (Round 6: it did, and stored it again)
    assert!(world.borrow().asked.iter().all(|asked| asked.0 > 1009), "{:?}", world.borrow().asked);
}

/// The exchange answers a refill with a trade that no state would take. It is refused before the store gets it: once
/// stored it would be in the way at every later start. (Review of the store, round 4)
#[test]
fn an_impossible_refill_is_never_stored() {
    let world = world(15, 3);
    world.borrow_mut().faults = false;
    world.borrow_mut().history[1].time_ms = -1;
    let trades = world.borrow().history.clone();
    {
        let w = &mut *world.borrow_mut();
        (w.happened, w.now) = (3, trades[2].time_ms);
        w.rows = [trades[0], trades[2]].iter().map(|t| (t.id, *t)).collect();
    }
    assert_eq!(start(&world).err(), Some("time out of range".into()));
    assert!(!world.borrow().rows.contains_key(&1001));
}

/// Without a first trade nothing says from where to ask, so the question at the end has no answer. (Review of the store, round 4)
#[test]
fn without_a_first_trade_the_last_question_has_no_answer() {
    let world = world(11, 20);
    world.borrow_mut().faults = false;
    let trades = world.borrow().history.clone();
    let mut p = start(&world).unwrap(); // nothing is stored, nothing has happened
    assert!(!p.refresh().unwrap());
    (world.borrow_mut().happened, world.borrow_mut().now) = (1, trades[0].time_ms);
    p.receive(&trades[0]).unwrap();
    assert!(p.refresh().unwrap());
}

/// After a restart the exchange did not answer, so the stream's trades were kept for later. Then the connection went quiet
/// while the exchange traded on. The question at the end brings a full page, and the kept trades follow it: about what
/// comes behind them nobody has asked yet, so the end is not known. The next question tells. (Review of the store, round 4,
/// second reading)
#[test]
fn a_full_last_page_with_the_stream_behind_it_does_not_tell_the_end() {
    let world = world(12, 1151);
    world.borrow_mut().faults = false;
    let trades = world.borrow().history.clone();
    let now = trades[1150].time_ms;
    {
        let w = &mut *world.borrow_mut();
        (w.happened, w.now, w.source_down) = (1151, now, true);
        w.rows.insert(trades[0].id, trades[0]);
    }
    let mut p = Pipeline::start(Db(world.clone()), Exchange(world.clone()), LEVEL, 3000, now).unwrap();
    for t in &trades[101..=1100] {
        assert!(!p.receive(t).unwrap()); // 1001 to 1100 are missing before them
    }
    world.borrow_mut().source_down = false;
    assert!(!p.refresh().unwrap()); // 1001 to 2000 fetched, 2001 to 2100 from the stream: what follows 2100?
    let state = p.state(now).unwrap();
    assert_eq!((state.overloaded, state.queued), (false, 1100));
    assert!(p.refresh().unwrap());
    assert_eq!(p.waiting().map(|t| t.id).collect::<Vec<_>>(), (1001..=2150).collect::<Vec<_>>());
}

/// The queue was full and one trade of the stream was left out. Then there is room again, but the exchange's history does
/// not show that trade yet. It follows right behind the last known one, so nothing has to be fetched: it goes in with the
/// next trade of the stream, as of that moment. (Review of the store, round 4, second reading)
#[test]
fn the_stream_goes_on_by_itself_while_the_exchange_shows_nothing() {
    let world = world(13, 302);
    world.borrow_mut().faults = false;
    let trades = world.borrow().history.clone();
    (world.borrow_mut().happened, world.borrow_mut().now) = (301, trades[300].time_ms);
    let mut p = start(&world).unwrap();
    world.borrow_mut().store_down = true;
    for t in &trades[..301] {
        p.receive(t).unwrap(); // room for 300 only
    }
    (world.borrow_mut().store_down, world.borrow_mut().behind) = (false, 5);
    flush(&mut p, &world);
    let state = p.state(trades[300].time_ms).unwrap();
    assert_eq!((state.overloaded, state.queued), (true, 100)); // asked, and the exchange had nothing from 1300 on
    let at = trades[301].time_ms + 7;
    (world.borrow_mut().happened, world.borrow_mut().now) = (302, at);
    assert!(p.receive(&Trade { available_ms: at, ..trades[301] }).unwrap());
    let state = p.state(at).unwrap();
    assert_eq!((state.overloaded, state.queued, state.repair_pending), (false, 102, false));
    // No state before this moment had the trade that was left out.
    assert_eq!(p.waiting().skip(100).map(|t| (t.id, t.available_ms)).collect::<Vec<_>>(), [(1300, at), (1301, at)]);
}

/// The same when no further trade comes, as at the end of a run: `join` lets the kept trade in, and then the exchange can be
/// asked what follows it. It goes in as of the moment `join` is told, not the one the repair before it began. (Review of the
/// store, round 4, second and third reading)
#[test]
fn the_stream_goes_on_by_itself_without_a_further_trade() {
    let world = world(13, 301);
    world.borrow_mut().faults = false;
    let trades = world.borrow().history.clone();
    let now = trades[300].time_ms;
    (world.borrow_mut().happened, world.borrow_mut().now) = (301, now);
    let mut p = start(&world).unwrap();
    world.borrow_mut().store_down = true;
    for t in &trades {
        p.receive(t).unwrap(); // room for 300 only
    }
    (world.borrow_mut().store_down, world.borrow_mut().behind) = (false, 5);
    flush(&mut p, &world);
    assert!(!p.refresh().unwrap()); // the exchange shows nothing from 1300 on, but the stream did: not everything is in
    assert!(p.state(now).unwrap().overloaded);
    p.heal(now + 1).unwrap();
    assert_eq!(p.waiting().last().map(|t| t.id), Some(1299)); // a repair may take long: when the trade goes in is told after it
    assert!(p.join(now + 9).unwrap());
    assert_eq!(p.waiting().last().map(|t| (t.id, t.available_ms)), Some((1300, now + 9)));
    assert!(p.refresh().unwrap());
    let state = p.state(now + 9).unwrap();
    assert_eq!((state.overloaded, state.queued), (false, 101));
}

/// The question at the end brought a full page. Storing it made room, the pipeline asked on by itself, and that answer was
/// the end. It counts like an answer to `refresh`: the last question of a run must not be lost because nobody called it
/// one. A trade that comes in later makes the end unknown again. (Review of the store, round 4, third reading)
#[test]
fn the_end_is_known_from_whatever_answer_came_last() {
    let world = world(12, 1152);
    world.borrow_mut().faults = false;
    let trades = world.borrow().history.clone();
    let now = trades[1150].time_ms;
    {
        let w = &mut *world.borrow_mut();
        (w.happened, w.now, w.source_down) = (1151, now, true);
        w.rows.insert(trades[0].id, trades[0]);
    }
    let mut p = Pipeline::start(Db(world.clone()), Exchange(world.clone()), LEVEL, 3000, now).unwrap();
    world.borrow_mut().source_down = false;
    assert!(!p.refresh().unwrap() && !p.end_known()); // 1001 to 2000, a full page: more may follow
    flush(&mut p, &world); // 200 are stored, and the pipeline asks on: 2001 to 2150, fewer than it asked for
    assert!(p.end_known());
    while p.waiting().next().is_some() {
        flush(&mut p, &world);
    }
    assert!(p.end_known());
    world.borrow_mut().source_down = true;
    assert!(!p.refresh().unwrap() && !p.end_known()); // no answer: what the answer before it said holds no longer
    world.borrow_mut().source_down = false;
    assert!(p.refresh().unwrap() && p.end_known());
    (world.borrow_mut().happened, world.borrow_mut().now) = (1152, trades[1151].time_ms);
    assert!(p.receive(&trades[1151]).unwrap() && !p.end_known()); // nobody has asked what follows this one
    assert!(p.refresh().unwrap() && p.end_known());
}

/// A full row of kept trades follows right behind the last known one, and the exchange's history shows none of them yet.
/// The next trade of the stream must not push the first of them out before they go in: they are all there, nothing has to
/// be fetched. (Review of the store, round 4, third reading)
#[test]
fn a_full_row_of_kept_trades_goes_in_before_the_next_one_pushes_the_first_out() {
    let world = world(14, 1400);
    world.borrow_mut().faults = false;
    let trades = world.borrow().history.clone();
    (world.borrow_mut().happened, world.borrow_mut().now) = (1300, trades[1299].time_ms);
    let mut p = start(&world).unwrap();
    world.borrow_mut().store_down = true;
    for t in &trades[..1300] {
        p.receive(t).unwrap(); // room for 300, the thousand after them are kept
    }
    // The store is back. The history of the exchange stays far behind its stream: it never shows one of the kept trades.
    (world.borrow_mut().store_down, world.borrow_mut().behind) = (false, 1100);
    for (i, t) in trades[1300..].iter().enumerate() {
        flush(&mut p, &world);
        let at = t.time_ms + 7;
        (world.borrow_mut().happened, world.borrow_mut().now) = (1301 + i, at);
        p.receive(&Trade { available_ms: at, ..*t }).unwrap();
    }
    while p.waiting().next().is_some() {
        flush(&mut p, &world);
    }
    let state = p.state(world.borrow().now).unwrap();
    assert_eq!((state.overloaded, state.repair_pending, state.durable_through), (false, false, Some(trades[1399].id)));
    assert_eq!((world.borrow().rows.len(), world.borrow().gaps()), (1400, vec![]));
}

/// The same when the stream itself breaks off: what is kept and follows goes in before the newer trade takes its place.
/// (Review of the store, round 4, third reading)
#[test]
fn kept_trades_go_in_before_a_break_in_the_stream_drops_them() {
    let world = world(14, 361);
    world.borrow_mut().faults = false;
    let trades = world.borrow().history.clone();
    (world.borrow_mut().happened, world.borrow_mut().now) = (350, trades[349].time_ms);
    let mut p = start(&world).unwrap();
    world.borrow_mut().store_down = true;
    for t in &trades[..350] {
        p.receive(t).unwrap(); // room for 300, fifty are kept
    }
    (world.borrow_mut().store_down, world.borrow_mut().behind) = (false, 361);
    flush(&mut p, &world);
    // The stream lost 1350 to 1359.
    let at = trades[360].time_ms + 7;
    (world.borrow_mut().happened, world.borrow_mut().now) = (361, at);
    assert!(!p.receive(&Trade { available_ms: at, ..trades[360] }).unwrap());
    assert_eq!(p.waiting().last().map(|t| (t.id, t.available_ms)), Some((1349, at)));
    assert!(p.state(at).unwrap().overloaded); // the lost ones are owed
    world.borrow_mut().behind = 0;
    while p.waiting().next().is_some() {
        flush(&mut p, &world);
    }
    assert!(!p.state(at).unwrap().overloaded);
    assert_eq!((world.borrow().rows.len(), world.borrow().gaps()), (361, vec![]));
}

/// A repeat of a kept trade changes nothing about what is kept. (Found while fixing the two above)
#[test]
fn a_repeat_does_not_drop_the_kept_trades() {
    let world = world(14, 351);
    world.borrow_mut().faults = false;
    let trades = world.borrow().history.clone();
    (world.borrow_mut().happened, world.borrow_mut().now) = (350, trades[349].time_ms);
    let mut p = start(&world).unwrap();
    world.borrow_mut().store_down = true;
    for t in &trades[..350] {
        p.receive(t).unwrap(); // room for 300, fifty are kept
    }
    assert!(!p.receive(&trades[349]).unwrap()); // the exchange sent its last trade twice
    (world.borrow_mut().store_down, world.borrow_mut().behind) = (false, 351);
    flush(&mut p, &world);
    let at = trades[350].time_ms + 7;
    (world.borrow_mut().happened, world.borrow_mut().now) = (351, at);
    assert!(p.receive(&Trade { available_ms: at, ..trades[350] }).unwrap());
    assert_eq!((p.waiting().last().map(|t| t.id), p.state(at).unwrap().overloaded), (Some(1350), false));
}

/// A trade is left out while overloaded and the one after it is kept. The exchange's history shows neither. Then the stream
/// brings the first one after all: it follows the last known trade, so it goes in, and the kept one behind it. The same
/// while there is no room yet: then both wait. (Review of the store, round 4, fourth reading: the fix for repeats in the
/// reading before had made the pipeline drop such a trade, and the overload lasted until the history caught up)
#[test]
fn a_trade_that_was_missing_before_the_kept_ones_goes_in_when_it_comes_late() {
    for room in [true, false] {
        let world = world(14, 302);
        world.borrow_mut().faults = false;
        let trades = world.borrow().history.clone();
        (world.borrow_mut().happened, world.borrow_mut().now) = (302, trades[301].time_ms);
        let mut p = start(&world).unwrap();
        world.borrow_mut().store_down = true;
        for t in &trades[..300] {
            p.receive(t).unwrap(); // the queue is full
        }
        assert!(!p.receive(&trades[301]).unwrap()); // kept, and the one before it is missing
        world.borrow_mut().behind = 302; // the history stays behind for good
        let late = |world: &Rc<RefCell<World>>| {
            let at = trades[301].time_ms + 7;
            world.borrow_mut().now = at;
            Trade { available_ms: at, ..trades[300] }
        };
        if room {
            world.borrow_mut().store_down = false;
            flush(&mut p, &world);
            assert!(p.receive(&late(&world)).unwrap());
        } else {
            assert!(!p.receive(&late(&world)).unwrap()); // no room: it waits right before the kept one
            world.borrow_mut().store_down = false;
            flush(&mut p, &world);
            assert!(p.join(trades[301].time_ms + 8).unwrap());
        }
        let state = p.state(trades[301].time_ms + 8).unwrap();
        assert_eq!((p.waiting().last().map(|t| t.id), state.overloaded, state.live.computed_through), (Some(trades[301].id), false, Some(trades[301].id)));
    }
}

/// The store holds one trade; the one before it was never stored. After a restart the exchange does not answer, so the
/// pipeline still waits to catch up, and now the stream brings that older trade. It goes in and is stored like at any
/// other time. (Review of the store, round 4, fifth reading: while it caught up or was overloaded the pipeline dropped
/// every trade that was not newer than the last known one. Nothing fetches a trade before the first stored one, so it
/// was gone, and the run could still end as whole)
#[test]
fn a_late_trade_goes_in_while_the_pipeline_catches_up() {
    let world = world(14, 2);
    world.borrow_mut().faults = false;
    let trades = world.borrow().history.clone();
    let now = trades[1].time_ms + 1000;
    {
        let w = &mut *world.borrow_mut();
        (w.happened, w.now, w.source_down) = (2, now, true);
        w.rows.insert(trades[1].id, trades[1]);
    }
    let mut p = start(&world).unwrap();
    assert!(p.state(now).unwrap().overloaded); // nobody could tell what happened meanwhile
    assert!(p.receive(&trades[0]).unwrap());
    world.borrow_mut().source_down = false;
    flush(&mut p, &world);
    p.heal(now).unwrap();
    let state = p.state(now).unwrap();
    assert_eq!((state.overloaded, state.repair_pending, state.open_gaps.len(), state.queued), (false, false, 0, 0));
    assert!(world.borrow().rows.keys().copied().eq(1000..1002));
    assert!(p.end_known() && p.stored(1000) && p.left_out().is_none());
}

/// The same without room: the queue is full, and a late trade cannot wait anywhere. Then it is told as left out, and it
/// stays that until it is stored. One that lies in a gap is fetched with the gap. One before the first stored trade is
/// fetched by nobody, so the run that read it must not be called whole. (Review of the store, round 4, fifth reading)
#[test]
fn a_late_trade_without_room_is_told_as_left_out() {
    let world = world(14, 302);
    (world.borrow_mut().faults, world.borrow_mut().source_down) = (false, true);
    let trades = world.borrow().history.clone();
    let now = trades[301].time_ms + 1000;
    (world.borrow_mut().happened, world.borrow_mut().now) = (302, now);
    let mut p = start(&world).unwrap();
    world.borrow_mut().store_down = true;
    for t in trades[1..].iter().filter(|t| t.id != 1150) {
        assert!(p.receive(t).unwrap()); // 300 trades: the queue is full
    }
    assert!(p.left_out().is_none());
    assert!(!p.receive(&trades[150]).unwrap() && !p.receive(&trades[0]).unwrap());
    assert_eq!(p.left_out(), Some((1000, 1150)));
    (world.borrow_mut().source_down, world.borrow_mut().store_down) = (false, false);
    flush(&mut p, &world);
    flush(&mut p, &world);
    p.heal(now).unwrap();
    let state = p.state(now).unwrap();
    assert_eq!((state.overloaded, state.repair_pending, state.open_gaps.len(), state.queued), (false, false, 0, 0));
    assert!(world.borrow().rows.keys().copied().eq(1001..1302));
    assert!(p.stored(1150) && !p.stored(1000));
    assert_eq!(p.left_out(), Some((1000, 1150)));
}

/// Two trades of the stream are kept because the queue was full, and they follow right behind the last known one. Then
/// there is room, the exchange's history shows nothing new, and the stream repeats its last trade. The repeat goes in, and
/// the kept ones behind it, like behind any other trade. (Review of the store, round 5: the late trade went in and nothing
/// else happened, so the kept ones waited for the next repair although nothing was in their way)
#[test]
fn the_kept_trades_follow_a_late_one() {
    let world = world(13, 302);
    world.borrow_mut().faults = false;
    let trades = world.borrow().history.clone();
    let now = trades[301].time_ms;
    (world.borrow_mut().happened, world.borrow_mut().now) = (302, now);
    let mut p = start(&world).unwrap();
    world.borrow_mut().store_down = true;
    for t in &trades {
        p.receive(t).unwrap(); // room for 300 only: 1300 and 1301 are kept
    }
    (world.borrow_mut().store_down, world.borrow_mut().behind) = (false, 5);
    flush(&mut p, &world);
    let state = p.state(now).unwrap();
    assert_eq!((state.overloaded, state.queued), (true, 100)); // asked, and the exchange had nothing from 1300 on
    let at = now + 7;
    world.borrow_mut().now = at;
    assert!(p.receive(&Trade { available_ms: at, ..trades[299] }).unwrap());
    let state = p.state(at).unwrap();
    assert_eq!((state.overloaded, state.queued, state.repair_pending), (false, 103, false));
    assert_eq!(p.waiting().skip(100).map(|t| (t.id, t.available_ms)).collect::<Vec<_>>(), [(1299, at), (1300, at), (1301, at)]);
}

/// The store told a gap, and later its progress begins behind it: it reaches a certain time back from its newest trade,
/// and that one has moved on. Meanwhile a repair had fetched the missing trade, but the store did not take it. The gap is
/// not closed by the store no longer telling it. It stays open until the trade is confirmed as stored, and it is asked
/// for again until then. (Review of the store, round 5: the rebuild took the store's word for all there is to know, the
/// gap was gone, and the run ended as whole without a trade the exchange had already delivered)
#[test]
fn a_gap_the_store_no_longer_tells_stays_open_until_its_trade_is_stored() {
    let world = world(14, 5);
    world.borrow_mut().faults = false;
    let trades = world.borrow().history.clone();
    let now = trades[4].time_ms + 1000;
    {
        let w = &mut *world.borrow_mut();
        (w.happened, w.now, w.source_down) = (4, now, true);
        w.rows = trades[..4].iter().filter(|t| t.id != 1001).map(|t| (t.id, *t)).collect();
    }
    let mut p = start(&world).unwrap(); // the first repair gets no answer
    assert_eq!(p.state(now).unwrap().open_gaps, vec![(1001, 1001)]);
    world.borrow_mut().happened = 5;
    assert!(p.receive(&trades[4]).unwrap());
    flush(&mut p, &world);
    // The exchange delivers the missing trade, and the store does not take it.
    (world.borrow_mut().source_down, world.borrow_mut().store_down) = (false, true);
    p.heal(now).unwrap();
    assert!(p.state(now).unwrap().repair_pending && !world.borrow().rows.contains_key(&1001));
    // The store is back and begins at 1003 now. The exchange does not answer.
    {
        let w = &mut *world.borrow_mut();
        (w.source_down, w.store_down, w.anchor) = (true, false, Some(1003));
    }
    p.heal(now).unwrap();
    let state = p.state(now).unwrap();
    assert_eq!((state.open_gaps, state.repair_pending, state.durable_through), (vec![(1001, 1001)], false, Some(1000)));
    // Once the trade is stored the gap is closed, although the store says nothing about it.
    world.borrow_mut().source_down = false;
    p.heal(now).unwrap();
    let state = p.state(now).unwrap();
    assert_eq!((state.open_gaps, state.repair_pending, state.durable_through), (vec![], false, Some(1004)));
    assert_eq!(world.borrow().gaps(), vec![]);
}

/// A trade from before the store's first one comes again, and the store confirms it. Until the states are rebuilt it
/// counts as a gap of theirs. It is none of the store: when the repair gets no answer from the exchange, nothing stays
/// open. (Found while fixing the one above: what stays open there must not keep what the store has confirmed)
#[test]
fn what_the_store_confirmed_does_not_stay_open_before_its_first_trade() {
    let world = world(14, 10);
    world.borrow_mut().faults = false;
    let trades = world.borrow().history.clone();
    let now = trades[9].time_ms + 1000;
    {
        let w = &mut *world.borrow_mut();
        (w.happened, w.now, w.anchor) = (10, now, Some(1005));
        w.rows = trades.iter().map(|t| (t.id, *t)).collect();
    }
    let mut p = start(&world).unwrap();
    p.receive(&trades[0]).unwrap();
    flush(&mut p, &world);
    assert_eq!(p.state(now).unwrap().open_gaps, vec![(1000, 1000)]);
    world.borrow_mut().source_down = true;
    p.heal(now).unwrap();
    let state = p.state(now).unwrap();
    assert_eq!((state.open_gaps, state.repair_pending, state.durable_through), (vec![], false, Some(1009)));
}

/// A gap of 1500 trades lies before the store's first trade by now, so only what the store confirms closes it. The repair
/// fetches a page of it and stores that in bundles. The store goes down in the middle of the page, and when it is back it
/// does not hand out its trades for a while, so the states cannot be rebuilt. What the store has confirmed is not asked
/// for again meanwhile, and not stored again: each repair goes on behind it, also past the first page, and when all is
/// confirmed it asks for nothing. The gap stays one of the states until they are rebuilt. (Review of the store, round 6:
/// while the rebuild failed, every repair began the gap at its first trade again, stored the same trades again and noted
/// them as confirmed again, without an end)
#[test]
fn what_a_repair_stored_is_not_fetched_again_while_the_rebuild_fails() {
    let world = world(15, 1506);
    world.borrow_mut().faults = false;
    let trades = world.borrow().history.clone();
    let now = trades[1505].time_ms + 1000;
    {
        let w = &mut *world.borrow_mut();
        (w.happened, w.now, w.source_down) = (1505, now, true);
        w.rows = trades[..1505].iter().filter(|t| !(1001..=2500).contains(&t.id)).map(|t| (t.id, *t)).collect();
    }
    let mut p = start(&world).unwrap(); // the first repair gets no answer
    // A newer trade is stored, and from now on the store's progress begins at 2501.
    (world.borrow_mut().happened, world.borrow_mut().anchor) = (1506, Some(2501));
    assert!(p.receive(&trades[1505]).unwrap());
    flush(&mut p, &world);
    assert_eq!(p.state(now).unwrap().open_gaps, vec![(1001, 2500)]);
    // The exchange answers. The store goes down with the third bundle, and afterwards it does not hand out its trades.
    {
        let w = &mut *world.borrow_mut();
        (w.source_down, w.load_down, w.down_at) = (false, true, Some(1401));
        w.taken.clear();
    }
    p.heal(now).unwrap();
    (world.borrow_mut().store_down, world.borrow_mut().down_at) = (false, None);
    for _ in 0..3 {
        p.heal(now).unwrap(); // the rest of the first page with the second one, then the last 100, then nothing
    }
    assert_eq!(world.borrow().asked, [(1001, 1000), (1401, 1000), (2401, 100)]);
    assert!(world.borrow().taken.iter().copied().eq(1001..=2500), "not each trade once: {:?}", world.borrow().taken);
    let state = p.state(now).unwrap();
    assert_eq!((state.open_gaps, state.repair_pending, state.durable_through), (vec![(1001, 2500)], true, Some(1000)));
    // The store hands out its trades again: both states are rebuilt, and nothing is open.
    world.borrow_mut().load_down = false;
    p.heal(now).unwrap();
    let state = p.state(now).unwrap();
    assert_eq!((state.open_gaps, state.repair_pending, state.durable_through), (vec![], false, Some(2505)));
    assert_eq!(world.borrow().asked.len(), 3);
}

/// A repair stored the missing trade, and the store said so. Then it did not tell how far it reaches. Its word about the
/// trade counts all the same: the gap is closed with the next rebuild, also when the store's progress begins behind it by
/// then and the exchange never delivers the trade again. (Review of the store, round 6: a repair took a commit as
/// confirmed only together with the progress it asked for afterwards. Without that answer the trade stayed owed for good
/// although it was stored, and the run could not end as whole)
#[test]
fn a_repair_the_store_confirmed_counts_without_its_progress() {
    let world = world(14, 5);
    world.borrow_mut().faults = false;
    let trades = world.borrow().history.clone();
    let now = trades[4].time_ms + 1000;
    {
        let w = &mut *world.borrow_mut();
        (w.happened, w.now, w.source_down) = (4, now, true);
        w.rows = trades[..4].iter().filter(|t| t.id != 1001).map(|t| (t.id, *t)).collect();
    }
    let mut p = start(&world).unwrap(); // the first repair gets no answer
    assert_eq!(p.state(now).unwrap().open_gaps, vec![(1001, 1001)]);
    // The exchange delivers the missing trade and the store takes it, but does not tell its progress.
    (world.borrow_mut().source_down, world.borrow_mut().progress_down) = (false, true);
    p.heal(now).unwrap();
    let state = p.state(now).unwrap();
    assert_eq!((state.open_gaps, state.repair_pending), (vec![(1001, 1001)], true)); // the states are not rebuilt yet
    assert_eq!(world.borrow().taken, [1001]);
    // The store tells its progress again, and it begins at 1003 now. The exchange does not answer any more.
    {
        let w = &mut *world.borrow_mut();
        (w.source_down, w.progress_down, w.anchor) = (true, false, Some(1003));
    }
    p.heal(now).unwrap();
    let state = p.state(now).unwrap();
    assert_eq!((state.open_gaps, state.repair_pending, state.durable_through), (vec![], false, Some(1003)));
}

/// Three trades of a gap come late over the stream, at its two ends and in the middle, and the store confirms them. They
/// are cut out of what stays open before the store's first trade. Then one more comes late, in the middle of what is
/// left: the repair fetches around it and does not store it again. And when the rest is confirmed while the rebuild
/// fails, the next repair asks for nothing. (Review of the store, round 6: such a case had no test, and the repair asked
/// again for all it had stored)
#[test]
fn what_the_stream_filled_of_a_gap_is_cut_out_at_its_ends_and_inside() {
    let world = world(16, 12);
    world.borrow_mut().faults = false;
    let trades = world.borrow().history.clone();
    let now = trades[11].time_ms + 1000;
    {
        let w = &mut *world.borrow_mut();
        (w.happened, w.now, w.source_down) = (12, now, true);
        w.rows = [trades[0], trades[11]].iter().map(|t| (t.id, *t)).collect();
    }
    let mut p = start(&world).unwrap(); // the first repair gets no answer
    for late in [1, 5, 10] {
        assert!(p.receive(&trades[late]).unwrap());
    }
    world.borrow_mut().anchor = Some(1011); // from now on the store's progress begins behind the gap
    flush(&mut p, &world);
    assert_eq!(p.state(now).unwrap().open_gaps, vec![(1001, 1010)]); // until the rebuild the states lack all ten
    p.heal(now).unwrap();
    let state = p.state(now).unwrap();
    assert_eq!((state.open_gaps, state.repair_pending, state.durable_through), (vec![(1002, 1004), (1006, 1009)], false, Some(1001)));
    // One more comes late. Then the exchange answers, and the store takes what it is given but does not hand out its trades.
    assert!(p.receive(&trades[3]).unwrap());
    flush(&mut p, &world);
    {
        let w = &mut *world.borrow_mut();
        (w.source_down, w.load_down) = (false, true);
        w.taken.clear();
    }
    p.heal(now).unwrap();
    p.heal(now).unwrap(); // nothing is left to ask for
    assert_eq!(world.borrow().asked, [(1002, 3), (1006, 4)]);
    assert_eq!(world.borrow().taken, [1002, 1004, 1006, 1007, 1008, 1009]);
    assert!(p.state(now).unwrap().repair_pending);
    world.borrow_mut().load_down = false;
    p.heal(now).unwrap();
    let state = p.state(now).unwrap();
    assert_eq!((state.open_gaps, state.repair_pending, state.durable_through), (vec![], false, Some(1011)));
}

/// With a full queue there is no room to ask for anything.
#[test]
fn a_full_queue_asks_for_nothing_at_the_end() {
    let world = world(7, 400);
    world.borrow_mut().faults = false;
    let trades = world.borrow().history.clone();
    (world.borrow_mut().happened, world.borrow_mut().now) = (400, trades[399].time_ms);
    let mut p = start(&world).unwrap();
    world.borrow_mut().store_down = true;
    for t in &trades[..300] {
        p.receive(t).unwrap();
    }
    assert!(!p.refresh().unwrap());
}

/// A rule of the store refuses a trade. Trying again changes nothing, so the process stops and says why, instead of
/// filling its queue behind that trade. (Review of the store, round 3)
#[test]
fn a_store_that_cannot_go_on_stops_the_process() {
    let world = world(8, 3);
    world.borrow_mut().faults = false;
    let trades = world.borrow().history.clone();
    (world.borrow_mut().happened, world.borrow_mut().now) = (3, trades[2].time_ms);
    let mut p = start(&world).unwrap();
    world.borrow_mut().refuse = Some("a rule of the table (23514)".into());
    p.receive(&trades[0]).unwrap();
    assert_eq!(p.flush(), Err("the store cannot go on: a rule of the table (23514)".into()));
}

/// The same when the store cannot even be read: neither a start nor a rebuild waits for a store that will never answer
/// otherwise. (Review of the store, round 4, second reading)
#[test]
fn a_store_that_cannot_be_read_for_good_is_not_waited_for() {
    let world = world(8, 3);
    world.borrow_mut().faults = false;
    let trades = world.borrow().history.clone();
    (world.borrow_mut().happened, world.borrow_mut().now, world.borrow_mut().source_down) = (3, trades[2].time_ms, true);
    let mut p = start(&world).unwrap();
    p.receive(&trades[0]).unwrap();
    p.receive(&trades[2]).unwrap();
    p.receive(&trades[1]).unwrap(); // after a newer one: both states are to be rebuilt
    let why = Err("the store cannot go on: no right to read the table (42501)".to_string());
    world.borrow_mut().refuse = Some("no right to read the table (42501)".into());
    assert_eq!(p.heal(trades[2].time_ms), why);
    assert_eq!(start(&world).err(), why.clone().err());
    // The same when it tells where it stands and only the trades cannot be read.
    (world.borrow_mut().refuse, world.borrow_mut().unreadable) = (None, Some("no right to read the table (42501)".into()));
    assert_eq!(p.heal(trades[2].time_ms), why);
    assert_eq!(start(&world).err(), why.err());
}

#[test]
fn a_contradiction_in_the_store_stops_the_process() {
    let world = world(2, 2);
    world.borrow_mut().faults = false;
    let mut p = start(&world).unwrap();
    let t = world.borrow().history[0];
    p.receive(&t).unwrap();
    world.borrow_mut().rows.insert(t.id, Trade { qty: t.qty + 1, ..t });
    assert!(p.flush().unwrap_err().contains("different content"));
}

/// A trade that arrives after newer ones: into the same commit, into a later one, before the first stored trade, with a
/// lost confirmation and across a restart. The store has it, so both states must get it too. (Review round 2, P1)
#[test]
fn a_refill_from_the_stream_reaches_both_states() {
    let orders = [[0, 1, 2], [0, 2, 1], [1, 0, 2], [1, 2, 0], [2, 0, 1], [2, 1, 0]];
    let bits = |n: usize| [n & 1 > 0, n & 2 > 0, n & 4 > 0];
    for (order, flush_after, [lost, restart, heal_first]) in
        (0..144).map(|n| (orders[n / 24], n / 8 % 3 + 1, bits(n))) {
        let world = world(3, 3);
        (world.borrow_mut().faults, world.borrow_mut().source_down) = (false, true);
        let trades = world.borrow().history.clone();
        let now = trades[2].time_ms + 1000;
        (world.borrow_mut().happened, world.borrow_mut().now) = (3, now);
        let mut p = start(&world).unwrap();
        for (i, at) in order.into_iter().enumerate() {
            p.receive(&trades[at]).unwrap();
            check(&mut p, &world);
            if i + 1 == flush_after {
                world.borrow_mut().lose_answer = lost;
                flush(&mut p, &world);
                check(&mut p, &world);
            }
        }
        if heal_first {
            p.heal(now).unwrap(); // the source is silent, but the live state can already take what is waiting
            check(&mut p, &world);
        }
        flush(&mut p, &world);
        // Until the states are rebuilt, what they lack is an open gap.
        check(&mut p, &world);
        p.heal(now).unwrap();
        if restart {
            p = start(&world).unwrap();
        }
        check(&mut p, &world);
        let state = p.state(now).unwrap();
        assert_eq!((state.durable_through, state.open_gaps), (Some(1002), vec![]));
        for snapshot in [state.live, state.durable] {
            let got = serde_json::to_value(&snapshot).unwrap();
            assert_eq!(got["windows"]["15m"]["trades"], 3, "{order:?} {flush_after} {lost} {restart}");
            assert_eq!((snapshot.counts.missing_ids, snapshot.counts.late), (0, 0));
        }
    }
}

/// The refill waits in the queue while `heal` asks the exchange for the same id: the first arrival counts, also after a
/// restart. (Review round 3, R2)
#[test]
fn a_refetched_trade_keeps_its_first_arrival() {
    let world = world(4, 3);
    world.borrow_mut().faults = false;
    let trades = world.borrow().history.clone();
    let arrived = trades[2].time_ms + 1000;
    (world.borrow_mut().happened, world.borrow_mut().now, world.borrow_mut().source_down) = (3, arrived, true);
    let mut p = start(&world).unwrap();
    p.receive(&trades[0]).unwrap();
    p.receive(&trades[2]).unwrap();
    flush(&mut p, &world);
    p.receive(&Trade { available_ms: arrived, ..trades[1] }).unwrap();
    (world.borrow_mut().now, world.borrow_mut().source_down) = (arrived + 60_000, false);
    p.heal(arrived + 60_000).unwrap();
    flush(&mut p, &world);
    check(&mut p, &world);
    assert_eq!(world.borrow().rows[&1001].available_ms, arrived);
    world.borrow_mut().now = arrived;
    let early = start(&world).unwrap().state(arrived).unwrap().durable; // the past, calculated again from the store
    assert_eq!((early.computed_through, early.counts.missing_ids), (Some(1002), 0));
}

/// A refetched trade the store refused was in no state yet, so only the later fetch that got through counts. Dated back to
/// the first fetch, the past calculated again would know a trade that no state showed then. (Review round 4, R2)
#[test]
fn a_refused_refill_is_not_dated_back() {
    let world = world(4, 3);
    world.borrow_mut().faults = false;
    let trades = world.borrow().history.clone();
    let (first, second) = (trades[2].time_ms + 1000, trades[2].time_ms + 61_000);
    (world.borrow_mut().happened, world.borrow_mut().now, world.borrow_mut().source_down) = (3, first, true);
    let mut p = start(&world).unwrap();
    p.receive(&trades[0]).unwrap();
    p.receive(&trades[2]).unwrap();
    flush(&mut p, &world);
    (world.borrow_mut().source_down, world.borrow_mut().store_down) = (false, true);
    p.heal(first).unwrap();
    let shown = p.state(first).unwrap();
    assert!(shown.repair_pending && shown.open_gaps == vec![(1001, 1001)]);
    assert_eq!((shown.live.counts.missing_ids, shown.durable.counts.missing_ids), (1, 1));
    (world.borrow_mut().now, world.borrow_mut().store_down) = (second, false);
    p.heal(second).unwrap();
    check(&mut p, &world);
    assert_eq!(world.borrow().rows[&1001].available_ms, second);
    let state = p.state(second).unwrap();
    assert_eq!((state.durable_through, state.repair_pending), (Some(1002), false));
    // Calculated again from the store, the past does not contain the refill either.
    let again = start(&world).unwrap().state(first).unwrap().durable;
    assert!(again.computed_through < Some(1001), "{:?}", again.computed_through);
}

/// Where another writer fills the gaps of the store, as TIM's gap filler does, none is fetched here: neither one the
/// store tells at the start nor one that opens later. They stay known and open until the store tells them as filled.
/// What follows the last known trade is fetched as ever. (Production use)
#[test]
fn gaps_of_the_store_are_left_to_another_writer_when_told_so() {
    let world = world(9, 8);
    world.borrow_mut().faults = false;
    let trades = world.borrow().history.clone();
    let now = trades[7].time_ms + 1000;
    (world.borrow_mut().happened, world.borrow_mut().now) = (5, now);
    for i in [0, 2, 3] {
        world.borrow_mut().rows.insert(trades[i].id, trades[i]); // id 1001 is missing
    }
    let mut p = Pipeline::begin(Db(world.clone()), Exchange(world.clone()), LEVEL, CAPACITY, now, false).unwrap();
    flush(&mut p, &world);
    // A gap that opens while the exchange does not answer.
    (world.borrow_mut().happened, world.borrow_mut().source_down) = (8, true);
    p.receive(&trades[6]).unwrap();
    flush(&mut p, &world);
    world.borrow_mut().source_down = false;
    p.heal(now).unwrap();
    assert_eq!(p.state(now).unwrap().open_gaps, vec![(1001, 1001), (1005, 1005)]);
    // Only what followed the last stored trade was asked for, at the start.
    assert_eq!(world.borrow().asked, vec![(1004, CAPACITY)]);
    for i in [1, 5] {
        world.borrow_mut().rows.insert(trades[i].id, trades[i]);
    }
    p.receive(&trades[7]).unwrap();
    flush(&mut p, &world);
    p.heal(now).unwrap();
    let state = p.state(now).unwrap();
    assert_eq!((state.open_gaps, state.repair_pending, state.durable_through), (vec![], false, Some(1007)));
    assert_eq!((state.live.counts.missing_ids, state.durable.counts.missing_ids), (0, 0));
    assert_eq!(world.borrow().asked, vec![(1004, CAPACITY)]);
}
