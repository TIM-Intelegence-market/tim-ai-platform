//! Crashes, lost confirmations, an unreachable store or source and a full queue, all simulated and reproducible by seed.
use std::cell::RefCell;
use std::collections::{BTreeMap, BTreeSet};
use std::rc::Rc;
use tim_engine::core::{Engine, Side, Trade, SCALE};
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
        if fault < 8 {
            w.crash |= fault < 6;
            w.note(if fault < 6 { "crash after commit" } else { "confirmation lost" });
            return Err(StoreError::Unavailable);
        }
        w.answered = batch.iter().map(|t| t.id).collect();
        Ok(())
    }
    fn progress(&self) -> Result<Progress, StoreError> {
        let w = &mut *self.0.borrow_mut();
        if w.store_down {
            return Err(StoreError::Unavailable);
        }
        if w.faults && w.rng.chance(20) {
            w.note("progress unanswered");
            return Err(StoreError::Unavailable);
        }
        Ok(Progress { last_id: w.rows.keys().last().copied(), gaps: w.gaps() })
    }
    fn load(&self, since_ms: i64) -> Result<Vec<Trade>, StoreError> {
        let w = &mut *self.0.borrow_mut();
        if w.store_down {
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
        let now = w.now;
        Ok(w.history[..w.happened].iter().filter(|t| t.id >= first).take(limit).map(|t| Trade { available_ms: now, ..*t }).collect())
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

fn check(p: &mut Pipeline<Db, Exchange>, world: &Rc<RefCell<World>>) {
    let now = world.borrow().now;
    let state = p.state(now).unwrap();
    if state.overloaded {
        world.borrow_mut().note("overloaded");
    }
    let w = world.borrow();
    assert!(state.queued <= CAPACITY);
    // The durable state is exactly the confirmed trades: count, volume and delta of 15 minutes by brute force.
    let inside: Vec<&Trade> = w.confirmed.iter().map(|id| &w.rows[id]).filter(|t| t.time_ms >= now - 900_000).collect();
    let durable = serde_json::to_value(&state.durable).unwrap();
    let signed = |t: &&Trade| match t.side { Side::Buy => t.qty, Side::Sell => -t.qty, Side::Unknown => 0 };
    assert_eq!(durable["windows"]["15m"]["trades"], inside.len());
    assert_eq!(durable["windows"]["15m"]["volume"], inside.iter().map(|t| t.qty).sum::<i64>() as f64 / 1e8);
    assert_eq!(durable["windows"]["15m"]["delta"], inside.iter().map(signed).sum::<i64>() as f64 / 1e8);
    assert_eq!(state.durable.computed_through, w.confirmed.last().copied());
    // Nothing is missing up to `durable_through`, and what is missing after it is listed.
    if let Some(through) = state.durable_through {
        assert!((1000..=through).all(|id| w.rows.contains_key(&id)));
        let last = *w.confirmed.last().unwrap();
        assert!((1000..last).filter(|id| !w.rows.contains_key(id)).all(|id| state.open_gaps.iter().any(|g| g.0 <= id && id <= g.1)));
    }
    // Neither state is OK while trades of its last 23 minutes are missing.
    for (snapshot, known) in [(&state.live, None), (&state.durable, Some(&w.confirmed))] {
        if snapshot.status == "OK" {
            let through = snapshot.computed_through.unwrap();
            assert!(w.history.iter().filter(|t| t.id <= through && t.time_ms >= now - 23 * 60_000)
                .all(|t| known.is_none_or(|k| k.contains(&t.id))));
            assert_eq!(snapshot.counts.missing_ids, 0);
        }
    }
}

fn world(seed: u64, count: usize) -> Rc<RefCell<World>> {
    Rc::new(RefCell::new(World {
        history: history(&mut Rng(seed), count), happened: 0, now: START, rows: BTreeMap::new(), confirmed: BTreeSet::new(),
        answered: vec![], rng: Rng(seed ^ 0x5eed), store_down: false, source_down: false, faults: true, crash: false, seen: BTreeMap::new(),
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
    // The first stored trade is the anchor: what happened before it is not claimed.
    (world.borrow_mut().happened, world.borrow_mut().now) = (1, history[0].time_ms);
    world.borrow_mut().rows.insert(history[0].id, history[0]);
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
        if rng.chance(990) {
            p.receive(t).unwrap();
        } else {
            world.borrow_mut().note("trade not delivered");
        }
        if rng.chance(100) {
            flush(p, &world);
        }
        if rng.chance(10) {
            p.heal(t.time_ms).unwrap();
        }
        if std::mem::take(&mut world.borrow_mut().crash) || rng.chance(1) {
            world.borrow_mut().note("crash");
            process = None;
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
    }
    check(&mut p, &world);
    let state = p.state(now).unwrap();
    let mut reference = Engine::new(LEVEL).unwrap();
    history.iter().for_each(|t| drop(reference.trade(t).unwrap()));
    let want = plain(reference.snapshot(now).unwrap());
    assert_eq!(plain(&state.live), want);
    assert_eq!(plain(&state.durable), want);
    assert_eq!((state.durable_through, state.open_gaps.len(), state.queued, state.overloaded), (Some(3999), 0, 0, false));
    assert!(world.borrow().rows.keys().copied().eq(1000..4000));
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
        "source unanswered", "store down", "trade not delivered", "overloaded", "crash"] {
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
